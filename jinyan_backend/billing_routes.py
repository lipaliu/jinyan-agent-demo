"""Account and operations routes for points, tariffs and supplier costs."""
import csv
from io import StringIO
import re
import time

from flask import Response, abort, g, jsonify, request

from . import wallet
from .billing import Billing
from .console_fields import data, field, flag
from .operations import AGED_HOLD, aged_holds
from .control import SettingsConflict
from .seedance import MODELS
from .video_options import read_output_options


IDENTIFIER = re.compile(r"[a-f0-9]{32}")


def register_billing(console, store, require_super_admin, rows, item_id, revision_of, offset_of_request):
    billing = Billing(store)
    control = store.control

    @console.get("/api/admin/billing/holds")
    def hold_queue():
        offset = offset_of_request()
        with store.connection() as db:
            items = aged_holds(db, time.time(), offset=offset)
            reviewers = [dict(row) for row in db.execute("SELECT id,username FROM users WHERE enabled=1 AND role='admin' ORDER BY username")]
        return jsonify(items=items[:50], reviewers=reviewers, next_offset=offset + 50 if len(items) == 51 else None)

    @console.get("/api/admin/billing/holds.csv")
    def hold_export():
        require_super_admin()
        headings = ("job_id", "username", "provider", "state", "points", "held_since", "reviewer_name")
        with store.connection() as db:
            items = aged_holds(db, time.time(), limit=10001)
        if len(items) > 10000:
            abort(409, "待核对记录超过 10000 条，请使用分页查看。")

        def safe_cell(value):
            return "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value

        output = StringIO()
        writer = csv.writer(output)
        writer.writerow(headings)
        writer.writerows([safe_cell(item[key]) for key in headings] for item in items)
        return Response("\ufeff" + output.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="jinyan-aged-holds.csv"'})

    @console.put("/api/admin/billing/holds/<job_id>")
    def assign_hold(job_id):
        require_super_admin()
        body = data()
        reviewer = body.get("reviewer") or None
        if reviewer is not None and (not isinstance(reviewer, str) or not IDENTIFIER.fullmatch(reviewer)):
            abort(400, "复核人员无效。")
        now = time.time()
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("""SELECT 1 FROM job_point_records p JOIN jobs j ON p.job_id=j.id
                                 WHERE j.id=? AND """ + AGED_HOLD, (job_id, now - 21600)).fetchone():
                abort(404, "任务不在超时预留队列中。")
            if reviewer and not db.execute("SELECT 1 FROM users WHERE id=? AND enabled=1 AND role='admin'", (reviewer,)).fetchone():
                abort(400, "请选择有效管理员。")
            entry = db.execute("SELECT updated_at FROM hold_assignments WHERE job_id=?", (job_id,)).fetchone()
            if (entry[0] if entry else None) != body.get("updated_at"):
                raise SettingsConflict("复核人员已更新，请刷新队列。")
            db.execute("""INSERT INTO hold_assignments VALUES (?,?,?)
                          ON CONFLICT(job_id) DO UPDATE SET reviewer=excluded.reviewer,updated_at=excluded.updated_at""",
                       (job_id, reviewer, now))
            wallet.audit_event(db, g.user["id"], "hold_assign", job_id, {"reviewer": reviewer})
        return jsonify(updated_at=now)

    @console.get("/api/account/credits")
    def account_credits():
        return jsonify(billing.credits(g.user["id"]))

    @console.get("/api/admin/billing")
    def billing_report():
        offset = request.args.get("offset", 0, type=int)
        owner = request.args.get("owner") or None
        state = request.args.get("state", "")
        if not 0 <= offset < 2**63 or owner and not IDENTIFIER.fullmatch(owner):
            abort(400, "计费筛选条件无效。")
        if state not in ("", "pending", "confirmed", "zero", "unsubmitted"):
            abort(400, "未知的核账状态。")
        return jsonify(billing.report(owner=owner, offset=offset, state=state, query=request.args.get("q", "")[:160]))

    @console.get("/api/admin/credits/<owner>")
    def admin_credits(owner):
        if not rows("SELECT 1 FROM users WHERE id=?", (owner,)):
            abort(404, "找不到该账号。")
        return jsonify(billing.credits(owner))

    @console.post("/api/admin/credits/<owner>")
    def adjust_credits(owner):
        require_super_admin()
        body = data()
        request_id = field(body, "request_id", 32)
        delta = body.get("delta")
        if not IDENTIFIER.fullmatch(owner) or not IDENTIFIER.fullmatch(request_id):
            abort(400, "积分调整编号或账号无效。")
        if type(delta) is not int or not delta or abs(delta) > 1_000_000:
            abort(400, "单次调整须为非零整数且不超过 100 万积分。")
        balance = billing.adjust(request_id, owner, delta, field(body, "reason", 160), g.user["id"])
        if balance is None:
            abort(404, "找不到该账号。")
        return jsonify(balance=balance)

    @console.put("/api/admin/billing/<job_id>")
    def confirm_cost(job_id):
        require_super_admin()
        body = data()
        amount, revision = body.get("amount_fen"), body.get("revision")
        if type(amount) is not int or not 0 <= amount <= 1_000_000_000 or type(revision) is not int or revision < 0:
            abort(400, "请填写有效的计费金额。")
        recorded = billing.record_cost(job_id, amount, field(body, "evidence", 240), revision, g.user["id"])
        if recorded is None:
            abort(404, "任务不存在。")
        return jsonify(revision=recorded)

    @console.get("/api/admin/billing/<job_id>/evidence")
    def cost_history(job_id):
        require_super_admin()
        return jsonify(items=rows("""SELECT c.revision,c.amount_fen,c.evidence,c.updated_at,u.username
                                      FROM provider_cost_revisions c LEFT JOIN users u ON u.id=c.actor_id
                                      WHERE c.job_id=? ORDER BY c.revision DESC LIMIT 100""", (job_id,)))

    @console.post("/api/admin/billing/import")
    def import_costs():
        require_super_admin()
        body = data()
        apply = flag(body, "apply")
        report = billing.import_costs(field(body, "csv", 28_000), g.user["id"], apply=apply)
        return jsonify(report), 409 if apply and not report["allowed"] else 200

    @console.get("/api/account/points-quote")
    def points_quote():
        selection = request.args.to_dict()
        selection["duration"] = request.args.get("duration", type=int)
        output = read_output_options(selection)
        if output["model"] not in control.settings()["models"]:
            abort(400, "该模型当前未开放。")
        with store.connection() as db:
            return jsonify(**wallet.quote(db, g.user["id"], output["model"], output["duration"],
                                          resolution=output["resolution"], audio=selection.get("audio") == "true"), **output)

    @console.get("/api/admin/billing/rules")
    def point_rates():
        require_super_admin()
        return jsonify(items=wallet.rates(store))

    @console.put("/api/admin/billing/rules/<model>")
    def set_point_rate(model):
        require_super_admin()
        body = data()
        points = body.get("points_per_second")
        if model not in MODELS or type(points) is not int or not 0 <= points <= 100_000:
            abort(400, "模型或每秒积分设置无效。")
        return jsonify(wallet.save_rate(store, model, points, flag(body, "enabled"), revision_of(body), g.user["id"],
                                       pricing=body.get("pricing")))

    @console.get("/api/admin/point-packages")
    def all_point_packages():
        require_super_admin()
        return jsonify(items=wallet.packages(store))

    @console.put("/api/admin/point-packages")
    def set_point_package():
        require_super_admin()
        body = data()
        points, amount = body.get("points"), body.get("amount_fen")
        if type(points) is not int or not 1 <= points <= 1_000_000 or type(amount) is not int or not 1 <= amount <= 100_000_000:
            abort(400, "请填写有效的套餐积分和金额。")
        return jsonify(id=wallet.write_package(store, item_id(body), field(body, "title", 60),
                                              points, amount, flag(body, "enabled"), revision_of(body), g.user["id"]))

    @console.get("/api/account/point-packages")
    def published_point_packages():
        return jsonify(items=wallet.packages(store, published=True))

    @console.get("/api/account/point-orders")
    def own_point_orders():
        return jsonify(wallet.orders(store, owner=g.user["id"], offset=offset_of_request()))

    @console.post("/api/account/point-orders")
    def create_point_order():
        body = data()
        key, package = field(body, "request_id", 32), field(body, "package_id", 32)
        if not IDENTIFIER.fullmatch(key) or not IDENTIFIER.fullmatch(package):
            abort(400, "订单请求编号或套餐无效。")
        return jsonify(wallet.make_order(store, g.user["id"], key, package, revision_of(body))), 201

    @console.post("/api/account/point-orders/<ident>/cancel")
    def cancel_point_order(ident):
        if not wallet.cancel_order(store, g.user["id"], ident):
            abort(404, "找不到可取消的订单。")
        return jsonify(ok=True)

    @console.get("/api/admin/point-orders")
    def all_point_orders():
        require_super_admin()
        return jsonify(wallet.orders(store, offset=offset_of_request()))

    @console.post("/api/admin/point-orders/<ident>/confirm")
    def confirm_point_order(ident):
        require_super_admin()
        body = data()
        amount = body.get("amount_fen")
        if type(amount) is not int or not 1 <= amount <= 100_000_000:
            abort(400, "请填写有效的实收金额。")
        order = wallet.accept_order(store, ident, field(body, "receipt", 120), amount, g.user["id"],
                                    late_review=field(body, "late_review", 240, required=False))
        if not order:
            abort(404, "订单不存在。")
        return jsonify(order)

    @console.post("/api/admin/point-orders/<ident>/reverse")
    def reverse_point_order(ident):
        require_super_admin()
        evidence = field(data(), "evidence", 240)
        if len(evidence) < 8:
            abort(400, "请填写人工核实的退款或错账凭证。")
        order = wallet.reverse_order(store, ident, evidence, g.user["id"])
        if not order:
            abort(404, "订单不存在。")
        return jsonify(order)
