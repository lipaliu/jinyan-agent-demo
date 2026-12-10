"""Admin and account HTTP endpoints for the managed workbench."""
import json
import os
import re
import shutil
import time
from uuid import uuid4

from flask import Blueprint, abort, g, jsonify, request

from . import links, wallet
from .toapis import ToApis
from .billing import Billing
from .control import SettingsConflict, record_operation, safe_user
from .database import DB_FILENAME, SCHEMA_VERSION, check_database
from .media import DEFAULT_TOS_REGION, TosStorage
from .seedance import MODELS, Ark, ArkError, create_payload, public_https
from .store import JOB_GROUPS
from .video_options import capabilities, read_output_options
from .worker import view_job_for


COOKIE = "jinyan_session"
IDENTIFIER = re.compile(r"[a-f0-9]{32}")
ASSET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,123}")
KEY_FORMAT = re.compile(r"[A-Za-z0-9_.-]{12,256}")
SERVICE_TOKEN = re.compile(r"[A-Za-z0-9+/=_.-]{8,256}")
BUCKET = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")


def data():
    request.max_content_length = 32768
    body = request.get_json()
    if not isinstance(body, dict):
        abort(400, "请提交有效的配置数据。")
    return body


def field(body, key, limit, *, required=True):
    value = body.get(key, "")
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise ValueError(f"{key} 格式不正确或超出允许长度。")
    return value.strip()


def flag(body, key):
    value = body.get(key)
    if type(value) is not bool:
        raise ValueError(f"{key} 配置无效。")
    return value


def tos_candidate(body):
    bucket = field(body, "bucket", 63)
    region = field(body, "region", 32, required=False) or DEFAULT_TOS_REGION
    access = field(body, "access", 256)
    secret = field(body, "secret", 256)
    token = field(body, "token", 8192, required=False) or None
    if not BUCKET.fullmatch(bucket) or not SERVICE_TOKEN.fullmatch(access) or not SERVICE_TOKEN.fullmatch(secret):
        raise ValueError("TOS 桶名或访问凭据格式不正确。")
    return dict(bucket=bucket, region=region, access=access, secret=secret, token=token)


def restore_connections(worker):
    control = worker.store.control
    if saved := control.secret("ark"):
        worker.ark = Ark(saved["key"])
    if saved := control.secret("tos"):
        worker.storage = TosStorage.configure(**saved)
    if saved := control.secret("toapis"):
        worker.relay = ToApis(saved["key"])
    if saved := control.secret("links"):
        worker.share_resolver = links.ShareResolver(saved["key"])


def register_console(app, worker, *, secure_cookie=False, worker_alive=None):
    console = Blueprint("workspace", __name__)
    store = worker.store
    control = store.control
    billing = Billing(store)

    def rows(sql, args=()):
        with store.connection() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def write(sql, args=()):
        with store.connection() as db:
            return db.execute(sql, args).rowcount

    def audit(action, target="", detail=""):
        control.log(g.user["id"], action, target, detail)

    def item_id(body):
        ident = body.get("id") or uuid4().hex
        if not isinstance(ident, str) or not IDENTIFIER.fullmatch(ident):
            raise ValueError("记录编号无效。")
        return ident

    def require_super_admin():
        if not g.user["is_super_admin"]:
            abort(403, "需要超级管理员权限。")

    def revision_of(body):
        revision = body.get("revision")
        if type(revision) is not int or revision < 0:
            abort(400, "配置版本无效。")
        return revision

    def offset_of_request():
        offset = request.args.get("offset", 0, type=int)
        if not 0 <= offset < 2**63:
            abort(400, "分页偏移量无效。")
        return offset

    def bounded_number(name, default, minimum, maximum):
        raw = request.args.get(name)
        if raw is None:
            return default
        if not re.fullmatch(r"[0-9]{1,18}", raw) or not minimum <= int(raw) <= maximum:
            abort(400, "分页参数无效。")
        return int(raw)

    def page_of_request():
        return bounded_number("page", 1, 1, 1000000), bounded_number("page_size", 25, 1, 100)

    def query_filter(limit=120):
        query = request.args.get("q", "").strip()
        if len(query) > limit:
            abort(400, "搜索内容超出允许长度。")
        return query

    def paginated_records(source, fields, ordering, filters, args):
        page, size = page_of_request()
        with store.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT count(*) FROM " + source + filters, args).fetchone()[0]
            items = db.execute("SELECT " + fields + " FROM " + source + filters + " ORDER BY " + ordering + " LIMIT ? OFFSET ?",
                               (*args, size, (page - 1) * size))
            return jsonify(items=[dict(row) for row in items], total=total, page=page, page_size=size)

    @console.get("/api/account/session")
    def account_session():
        return jsonify(enabled=True, user=g.user)

    @console.post("/api/account/login")
    def account_login():
        body = data()
        session = control.login(body.get("username"), body.get("password"))
        if session is False:
            abort(429, "登录尝试过多，请十分钟后再试。")
        if session is None:
            abort(401, "账号或密码有误，或者账号已停用。")
        user, token = session
        control.logout(request.cookies.get(COOKIE))
        response = jsonify(user=user)
        response.set_cookie(COOKIE, token, max_age=43200, httponly=True, secure=secure_cookie or request.is_secure,
                            samesite="Strict", path="/")
        return response

    @console.post("/api/account/logout")
    def account_logout():
        control.logout(request.cookies.get(COOKIE))
        response = jsonify(ok=True)
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="Strict",
                               secure=secure_cookie or request.is_secure)
        return response

    @console.post("/api/account/password")
    def account_password():
        body = data()
        control.change_password(g.user["id"], request.cookies[COOKIE], body.get("previous"), body.get("replacement"))
        audit("password_change")
        return jsonify(ok=True)

    @console.get("/api/admin/overview")
    def overview():
        disk = shutil.disk_usage(store.root)
        saved = {row["service"] for row in rows("SELECT service FROM service_secrets")}
        usage = rows("""SELECT count(task_id) AS receipts, count(provider_usage) AS with_usage
                        FROM jobs WHERE task_id IS NOT NULL""")[0]
        return jsonify(
            video_options=capabilities(),
            services={"ark": worker.ark.ready, "tos": worker.storage is not None, "links": worker.share_resolver.ready,
                      "toapis": bool(worker.relay and worker.relay.ready), "runninghub": worker.runninghub.ready,
                      "worker": worker_alive() if worker_alive is not None else None, "database": True},
            generation_provider=worker.generation_provider, diagnostics=worker.operations(),
            disk={"free": disk.free, "total": disk.total}, settings=control.settings(), schema_version=SCHEMA_VERSION,
            jobs={row["state"]: row["count"] for row in rows("SELECT state,count(*) AS count FROM jobs GROUP BY state")},
            tos={"bucket": worker.storage.bucket, "region": getattr(worker.storage, "region", None)}
            if worker.storage else None, persisted=sorted(saved), usage=usage,
        )

    @console.get("/api/admin/database/check")
    def database_check():
        require_super_admin()
        return jsonify(check_database(store.root / DB_FILENAME))

    @console.get("/api/admin/diagnostics")
    def diagnostics():
        return jsonify(worker.operations())

    @console.put("/api/admin/settings")
    def update_settings():
        require_super_admin()
        result = control.save_settings(data())
        audit("settings", str(result["revision"]))
        return jsonify(result)

    @console.post("/api/admin/settings/preview")
    def preview_prompt():
        body = data()
        output = read_output_options(body)
        payload = create_payload(
            {**output, "audio": flag(body, "audio"), "grain": False, "lock_hair": True,
             "garment": "示例穿搭", "character": "示例虚构人物", "brief": field(body, "brief", 120, required=False)},
            {"video": "https://example.invalid/reference.mp4"},
            prompt=field(body, "prompt", 3000, required=False),
        )
        return jsonify(prompt=payload["content"][0]["text"], model=payload["model"],
                       duration=payload["duration"], ratio=payload["ratio"], resolution=payload["resolution"])

    @console.post("/api/admin/connection/<service>")
    def connection(service):
        require_super_admin()
        body = data()
        save = flag(body, "save")
        try:
            with worker.credentials_lock:
                if service in ("ark", "toapis"):
                    key = field(body, "key", 256)
                    if not KEY_FORMAT.fullmatch(key):
                        raise ValueError("请填写有效的供应商 API Key。")
                    adapter = worker.ark if service == "ark" else worker.relay or ToApis("")
                    adapter.check_key(key)
                    if save:
                        open_jobs = rows("SELECT 1 FROM jobs WHERE state IN ("
                                         "'queued','preparing','submitting','provider_queued','running','downloading',"
                                         "'submit_unknown','query_failed','archive_failed') AND provider=? LIMIT 1", (service,))
                        if adapter.ready and open_jobs:
                            abort(409, "这个渠道还有正在处理或可恢复的任务，请完成核对后再切换凭据。")
                        control.save_secret(service, {"key": key})
                        if service == "ark":
                            worker.ark = Ark(key)
                        else:
                            worker.relay = ToApis(key)
                    detail = "方舟任务查询通过" if service == "ark" else "ToAPIs 模型列表校验通过"
                elif service == "tos":
                    settings = tos_candidate(body)
                    storage = TosStorage.configure(**settings)
                    storage.check_bucket()
                    if save:
                        open_jobs = rows("SELECT 1 FROM jobs WHERE state IN ('queued','preparing','submitting') LIMIT 1")
                        if worker.storage is not None and open_jobs:
                            abort(409, "还有待提交的任务，提交完成后再切换 TOS 桶。")
                        control.save_secret("tos", settings)
                        worker.storage = storage
                    detail = "TOS Bucket 检查通过"
                elif service == "links":
                    if not save:
                        abort(400, "保存后可在复刻页使用一条公开作品链接验证解析能力。")
                    key = field(body, "key", 256)
                    if not KEY_FORMAT.fullmatch(key):
                        raise ValueError("请填写有效的链接解析 Key。")
                    control.save_secret("links", {"key": key})
                    worker.share_resolver = links.ShareResolver(key)
                    detail = "凭据已保存，尚未发起解析调用"
                else:
                    abort(404)
            audit("connection_save" if save else "connection_test", service)
            return jsonify(message=detail)
        except ArkError as error:
            abort(400 if error.status in (400, 401, 403) else 502, str(error))

    @console.get("/api/admin/users")
    def users():
        if not request.args:
            return jsonify(items=[safe_user(row) for row in rows("SELECT * FROM users ORDER BY username")])
        role = request.args.get("role", "")
        account_type = request.args.get("account_type", "")
        status = request.args.get("status", "")
        if role not in ("", "user", "admin", "super_admin") or account_type not in ("", "internal", "external") or status not in ("", "enabled", "disabled"):
            abort(400, "账号筛选条件无效。")
        page, size = page_of_request()
        result = control.browse_users(query=query_filter(), role=role, account_type=account_type,
                                      enabled=None if not status else status == "enabled", offset=(page - 1) * size, limit=size)
        return jsonify(**result, page=page, page_size=size)

    @console.get("/api/admin/users/<ident>")
    def account_details(ident):
        user = control.account_details(ident)
        if user is None:
            abort(404, "账号不存在。")
        return jsonify(user)

    @console.post("/api/admin/users/<ident>/revoke-sessions")
    def revoke_sessions(ident):
        try:
            removed = control.revoke_user_sessions(ident, g.user["id"])
        except PermissionError as error:
            abort(403, str(error))
        if removed is None:
            abort(404, "账号不存在。")
        return jsonify(revoked=removed)

    @console.get("/api/admin/users/<owner>/provider-assets")
    def provider_asset_grants(owner):
        require_super_admin()
        if not rows("SELECT 1 FROM users WHERE id=?", (owner,)):
            abort(404)
        return jsonify(items=rows(
            "SELECT provider,reference FROM provider_asset_grants WHERE owner_id=? ORDER BY provider,reference", (owner,),
        ))

    @console.put("/api/admin/users/<owner>/provider-assets")
    def update_provider_asset_grant(owner):
        require_super_admin()
        body = data()
        provider = body.get("provider")
        reference = field(body, "reference", 124)
        enabled = flag(body, "enabled")
        if provider not in ("ark", "toapis") or not ASSET_ID.fullmatch(reference):
            abort(400, "请输入有效的供应商和授权素材编号。")
        with store.connection() as db:
            if not db.execute("SELECT 1 FROM users WHERE id=?", (owner,)).fetchone():
                abort(404)
            statement = ("INSERT OR IGNORE INTO provider_asset_grants VALUES (?,?,?)" if enabled else
                         "DELETE FROM provider_asset_grants WHERE owner_id=? AND provider=? AND reference=?")
            db.execute(statement, (owner, provider, reference))
            wallet.audit_event(db, g.user["id"], "provider_asset_grant", owner, {
                "provider": provider, "reference": reference, "enabled": enabled,
            })
        return jsonify(ok=True)

    @console.post("/api/admin/users")
    def create_user():
        body = data()
        role = body.get("role")
        account_type = body.get("account_type", "internal")
        if role != "user" or account_type != "internal":
            require_super_admin()
        try:
            user = control.create_user(body.get("username"), body.get("password"), role,
                                       account_type=account_type, actor=g.user["id"])
        except PermissionError as error:
            abort(403, str(error))
        return jsonify(user), 201

    @console.patch("/api/admin/users/<ident>")
    def update_user(ident):
        body = data()
        revision = revision_of(body) if "revision" in body else None
        try:
            user = control.set_user(ident, role=body.get("role"), enabled=body.get("enabled"), password=body.get("password"),
                                    account_type=body.get("account_type"), revision=revision, actor=g.user["id"])
        except PermissionError as error:
            abort(403, str(error))
        if not user:
            abort(404, "账号不存在。")
        return jsonify(user)

    @console.get("/api/admin/jobs")
    def all_jobs():
        status = request.args.get("status", "")
        if status and status not in JOB_GROUPS:
            abort(400, "任务筛选无效。")
        offset = request.args.get("offset", 0, type=int)
        if not 0 <= offset < 2**63:
            abort(400, "任务偏移量无效。")
        jobs = store.history(51, offset, states=JOB_GROUPS.get(status, ()),
                             search=request.args.get("q", "")[:160], owner=request.args.get("owner") or None)
        ids = tuple({job["owner_id"] for job in jobs[:50] if job["owner_id"]})
        owners = {row["id"]: row["username"] for row in rows(
            "SELECT id,username FROM users WHERE id IN (" + ",".join("?" for _ in ids) + ")", ids)}
        return jsonify(items=[{**view_job_for(job, g.user), "owner": owners.get(job["owner_id"], "历史任务")} for job in jobs[:50]],
                       next_offset=offset + 50 if len(jobs) > 50 else None)

    @console.post("/api/admin/jobs/<job_id>/close-unfulfilled")
    def close_unfulfilled(job_id):
        require_super_admin()
        if not store.close_unfulfilled(job_id, field(data(), "evidence", 240), g.user["id"]):
            abort(404, "任务不存在。")
        return jsonify(ok=True)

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
            return jsonify(**wallet.quote(db, g.user["id"], output["model"], output["duration"]), **output)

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
        return jsonify(wallet.save_rate(store, model, points, flag(body, "enabled"), revision_of(body), g.user["id"]))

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

    @console.get("/api/templates")
    def available_templates():
        enabled_models = control.settings()["models"]
        return jsonify(items=[item for item in rows("SELECT * FROM templates WHERE enabled=1 ORDER BY updated_at DESC")
                              if item["model"] in enabled_models])

    @console.get("/api/admin/templates")
    def all_templates():
        return jsonify(items=rows("SELECT * FROM templates ORDER BY updated_at DESC"))

    @console.put("/api/admin/templates")
    def save_template():
        body = data()
        ident = item_id(body)
        output = read_output_options(body)
        example = field(body, "example_url", 2048, required=False) if "example_url" in body else None
        if example and not public_https(example).path.lower().endswith((".mp4", ".webm")):
            abort(400, "示例视频须为公网 HTTPS 的 MP4 或 WebM 直链。")
        values = (ident, field(body, "title", 60), field(body, "brief", 120), output["model"], output["duration"],
                  flag(body, "audio"), flag(body, "enabled"), time.time(), example,
                  body.get("resolution"), body.get("ratio"))
        write("""INSERT INTO templates(id,title,brief,model,duration,audio,enabled,updated_at,example_url,resolution,ratio)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                  title=excluded.title,brief=excluded.brief,model=excluded.model,duration=excluded.duration,
                  audio=excluded.audio,enabled=excluded.enabled,updated_at=excluded.updated_at,
                  example_url=COALESCE(excluded.example_url,templates.example_url),
                  resolution=COALESCE(excluded.resolution,templates.resolution),
                  ratio=COALESCE(excluded.ratio,templates.ratio)""", values)
        audit("template_save", ident)
        return jsonify(id=ident)

    @console.get("/api/notices")
    def notices():
        return jsonify(items=rows("SELECT * FROM notices WHERE published=1 ORDER BY updated_at DESC LIMIT 30"))

    @console.get("/api/admin/notices")
    def all_notices():
        query, status = query_filter(), request.args.get("status", "")
        if status not in ("", "published", "draft"):
            abort(400, "公告状态无效。")
        where = " WHERE (?='' OR instr(lower(title),lower(?))>0 OR instr(lower(body),lower(?))>0)"
        args = [query] * 3
        if status:
            where += " AND published=?"
            args.append(status == "published")
        return paginated_records("notices", "*", "updated_at DESC,id", where, args)

    @console.put("/api/admin/notices")
    def save_notice():
        body = data()
        ident = item_id(body)
        values = (ident, field(body, "title", 80), field(body, "body", 3000), flag(body, "published"), time.time())
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            seen = body.get("updated_at")
            if seen is not None:
                row = db.execute("SELECT updated_at FROM notices WHERE id=?", (ident,)).fetchone()
                if row is None or row[0] != seen:
                    raise SettingsConflict("这条公告刚被修改，请刷新后重新编辑。")
            db.execute("""INSERT INTO notices VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,
                          body=excluded.body,published=excluded.published,updated_at=excluded.updated_at""", values)
            record_operation(db, g.user["id"], "notice_save", ident, json.dumps({"published": values[3]}))
        return jsonify(id=ident)

    @console.get("/api/feedback")
    def my_feedback():
        return jsonify(items=rows("SELECT * FROM feedback WHERE owner_id=? ORDER BY updated_at DESC LIMIT 50", (g.user["id"],)))

    @console.post("/api/feedback")
    def add_feedback():
        body = data()
        job_id = field(body, "job_id", 32, required=False) or None
        request_id = field(body, "request_id", 32, required=False) or None
        if job_id and not rows("SELECT 1 FROM jobs WHERE id=? AND owner_id=?", (job_id, g.user["id"])):
            abort(404, "未找到自己的关联任务。")
        if request_id and not rows("SELECT 1 FROM operations WHERE action='request' AND target=? AND actor=?",
                                   (request_id, g.user["id"])):
            abort(404, "未找到自己的请求编号。")
        ident = uuid4().hex
        write("INSERT INTO feedback(id,owner_id,message,job_id,request_id,updated_at) VALUES (?,?,?,?,?,?)",
              (ident, g.user["id"], field(body, "message", 2000), job_id, request_id, time.time()))
        return jsonify(id=ident), 201

    @console.get("/api/admin/feedback")
    def all_feedback():
        query, status = query_filter(), request.args.get("status", "")
        if status not in ("", "open", "closed"):
            abort(400, "反馈状态无效。")
        where = """ WHERE (?='' OR instr(lower(users.username),lower(?))>0 OR instr(lower(feedback.message),lower(?))>0
                    OR feedback.job_id=? OR feedback.request_id=?)"""
        args = [query] * 5
        if status:
            where += " AND feedback.state=?"
            args.append(status)
        return paginated_records("feedback JOIN users ON users.id=feedback.owner_id", "feedback.*,users.username",
                                 "feedback.updated_at DESC,feedback.id", where, args)

    @console.patch("/api/admin/feedback/<ident>")
    def reply(ident):
        body = data()
        state = "closed" if flag(body, "closed") else "open"
        reply_text = field(body, "reply", 2000, required=False)
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT updated_at FROM feedback WHERE id=?", (ident,)).fetchone()
            if row is None:
                abort(404, "反馈不存在。")
            if "updated_at" in body and body["updated_at"] != row[0]:
                raise SettingsConflict("这条反馈刚被修改，请刷新后重新处理。")
            db.execute("UPDATE feedback SET reply=?,state=?,updated_at=? WHERE id=?", (reply_text, state, time.time(), ident))
            record_operation(db, g.user["id"], "feedback_reply", ident, json.dumps({"state": state}))
        return jsonify(ok=True)

    @console.get("/api/admin/operations")
    def operations():
        target = query_filter()
        kind = request.args.get("kind", "")
        categories = {
            "": (), "requests": ("request",), "accounts": ("login", "user_create", "user_update", "password_change", "user_sessions_revoke", "provider_asset_grant"),
            "settings": ("settings", "connection_save", "connection_test", "scene_visibility", "template_save"),
            "billing": ("points_adjustment", "provider_cost", "model_point_rate", "point_package", "point_order_paid"),
            "tasks": ("admin_job_access", "admin_scene_access", "link_resolved", "job_close_no_delivery"),
            "communications": ("notice_save", "feedback_reply"),
        }
        if kind not in categories:
            abort(400, "未知的日志分类。")
        actions = categories[kind]
        sql_filter = " AND action IN (" + ",".join("?" for _ in actions) + ")" if actions else ""
        offset = offset_of_request()
        before = bounded_number("before", None, 1, 2**63 - 1)
        if before is not None:
            sql_filter += " AND operations.id<?"
        needle = target.lower()
        result = rows(
            "SELECT operations.*,users.username FROM operations LEFT JOIN users ON users.id=actor "
            "WHERE (?='' OR instr(lower(target),?)>0 OR instr(lower(action),?)>0 OR instr(lower(COALESCE(users.username,'')),?)>0 OR operations.actor=?)"
            + sql_filter + " ORDER BY operations.id DESC LIMIT 51 OFFSET ?",
            (needle, needle, needle, needle, needle, *actions, *((before,) if before is not None else ()), offset),
        )
        return jsonify(items=result[:50], next_offset=offset + 50 if len(result) > 50 else None,
                       next_before=result[49]["id"] if len(result) > 50 else None)

    @console.get("/api/admin/assets")
    def assets():
        return jsonify(scenes=store.scene_assets(),
                       portraits=rows("SELECT portraits.*,users.username FROM portraits JOIN users "
                                      "ON users.id=owner_id ORDER BY label LIMIT 300"))

    @console.patch("/api/admin/scenes/<ident>")
    def share_scene(ident):
        if not write("UPDATE scenes SET shared=? WHERE asset_id=?", (flag(data(), "shared"), ident)):
            abort(404)
        audit("scene_visibility", ident)
        return jsonify(ok=True)

    @console.get("/api/portraits")
    def portraits():
        return jsonify(items=rows("SELECT id,label,asset_id FROM portraits WHERE owner_id=? ORDER BY label", (g.user["id"],)))

    @console.post("/api/portraits")
    def add_portrait():
        body = data()
        asset_id = field(body, "asset_id", 130).removeprefix("asset://")
        if not ASSET_ID.fullmatch(asset_id):
            abort(400, "请填写在方舟已授权的人物素材 ID。")
        write("INSERT INTO portraits VALUES (?,?,?,?) ON CONFLICT(owner_id,asset_id) DO UPDATE SET label=excluded.label",
              (uuid4().hex, g.user["id"], field(body, "label", 60), asset_id))
        return jsonify(ok=True)

    @console.delete("/api/portraits/<ident>")
    @console.delete("/api/admin/portraits/<ident>")
    def remove_portrait(ident):
        administrator = request.path.startswith("/api/admin/")
        if not write("DELETE FROM portraits WHERE id=? AND (? OR owner_id=?)", (ident, administrator, g.user["id"])):
            abort(404)
        if administrator:
            audit("portrait_remove", ident)
        return jsonify(ok=True)

    app.register_blueprint(console)
