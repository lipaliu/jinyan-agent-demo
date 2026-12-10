"""Versioned video tariffs, task reservations and manually verified orders."""
import json
import time
from uuid import uuid4

from .control import SettingsConflict, record_operation
from .seedance import MODELS


SCHEMA = """
CREATE TABLE IF NOT EXISTS model_point_rates (
    model TEXT PRIMARY KEY,
    points_per_second INTEGER NOT NULL CHECK(points_per_second BETWEEN 0 AND 100000),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    revision INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS job_point_records (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    owner_id TEXT NOT NULL REFERENCES users(id),
    account_type TEXT NOT NULL CHECK(account_type IN ('internal','external')),
    points INTEGER NOT NULL CHECK(points>=0),
    rate_revision INTEGER NOT NULL,
    points_per_second INTEGER NOT NULL,
    duration INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','settled','released')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS job_points_owner ON job_point_records(owner_id, state, account_type);
CREATE TABLE IF NOT EXISTS point_packages (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, points INTEGER NOT NULL CHECK(points>0),
    amount_fen INTEGER NOT NULL CHECK(amount_fen>0), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    revision INTEGER NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS point_orders (
    id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, owner_id TEXT NOT NULL REFERENCES users(id),
    package_id TEXT NOT NULL REFERENCES point_packages(id), package_title TEXT NOT NULL,
    points INTEGER NOT NULL CHECK(points>0), amount_fen INTEGER NOT NULL CHECK(amount_fen>0),
    state TEXT NOT NULL CHECK(state IN ('pending','paid','cancelled')),
    receipt TEXT UNIQUE, verified_by TEXT REFERENCES users(id), created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS point_orders_owner ON point_orders(owner_id, created_at DESC);
CREATE TABLE IF NOT EXISTS job_review_closures (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id), previous_state TEXT NOT NULL,
    evidence TEXT NOT NULL CHECK(length(evidence)>0), actor_id TEXT NOT NULL REFERENCES users(id),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_cost_revisions (
    job_id TEXT NOT NULL REFERENCES jobs(id), revision INTEGER NOT NULL,
    amount_fen INTEGER NOT NULL CHECK(amount_fen>=0), evidence TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES users(id), updated_at REAL NOT NULL,
    PRIMARY KEY (job_id, revision)
);
"""


class InsufficientPoints(ValueError):
    pass


def audit_event(db, actor, action, target, values):
    record_operation(db, actor, action, target, json.dumps(values, ensure_ascii=False))


def account_points(db, owner):
    balance, held = db.execute(
        """SELECT
            (SELECT COALESCE(sum(delta),0) FROM points_ledger WHERE owner_id=?),
            (SELECT COALESCE(sum(points),0) FROM job_point_records
             WHERE owner_id=? AND account_type='external' AND state='pending')""",
        (owner, owner),
    ).fetchone()
    return {"balance": balance, "held": held, "available": balance - held}


def current_rate(db, model):
    row = db.execute("SELECT * FROM model_point_rates WHERE model=?", (model,)).fetchone()
    return dict(row) if row else {"model": model, "points_per_second": 0, "enabled": 0, "revision": 0}


def save_rate(store, model, points, enabled, revision, actor):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = current_rate(db, model)
        if revision != current["revision"]:
            raise SettingsConflict("模型积分规则已更新，请刷新后再保存。")
        db.execute(
            """INSERT INTO model_point_rates VALUES (?,?,?,?,?)
               ON CONFLICT(model) DO UPDATE SET points_per_second=excluded.points_per_second,
               enabled=excluded.enabled,revision=excluded.revision,updated_at=excluded.updated_at""",
            (model, points, enabled, revision + 1, time.time()),
        )
        audit_event(db, actor, "model_point_rate", model, {"enabled": enabled, "points_per_second": points, "revision": revision + 1})
        return current_rate(db, model)


def rates(store):
    with store.connection() as db:
        return [current_rate(db, model) for model in MODELS]


def quote(db, owner, model, duration):
    rate = current_rate(db, model)
    user = db.execute("SELECT account_type FROM users WHERE id=?", (owner,)).fetchone()
    if not user:
        raise ValueError("账号不存在。")
    account_type = user["account_type"]
    points = duration * rate["points_per_second"] if rate["enabled"] else 0
    balance = account_points(db, owner)
    blocked_reason = ""
    if account_type == "external":
        if not rate["enabled"] or not points:
            blocked_reason = "管理员尚未为此模型启用外部用户计费。"
        elif balance["available"] < points:
            blocked_reason = "可用积分不足，请查看账户余额或联系管理员。"
    return {**balance, "enabled": bool(rate["enabled"]), "rate_revision": rate["revision"],
            "points_per_second": rate["points_per_second"], "points": points, "account_type": account_type,
            "allowed": not blocked_reason, "blocked_reason": blocked_reason}


def admit(db, job_id, owner, spec, expected=None, *, expected_points=None):
    charge = quote(db, owner, spec["model"], spec["duration"])
    if expected is not None and expected != charge["rate_revision"]:
        raise SettingsConflict("模型积分规则已变化，请重新查看积分预估。")
    if expected_points is not None and expected_points != charge["points"]:
        raise SettingsConflict("当前积分预估已变化，请重新确认再提交。")
    if not charge["allowed"]:
        raise InsufficientPoints(charge["blocked_reason"])
    if charge["account_type"] == "external" and charge["points"] and expected is None:
        raise SettingsConflict("请先确认当前模型的积分报价。")
    if charge["enabled"]:
        now = time.time()
        db.execute("INSERT INTO job_point_records VALUES (?,?,?,?,?,?,?,'pending',?,?)",
                   (job_id, owner, charge["account_type"], charge["points"], charge["rate_revision"],
                    charge["points_per_second"], spec["duration"], now, now))


def finish(db, job_id, job_state):
    if job_state not in ("succeeded", "cancelled", "failed", "expired"):
        return
    charge = db.execute("SELECT * FROM job_point_records WHERE job_id=? AND state='pending'", (job_id,)).fetchone()
    if not charge:
        return
    state = "settled" if job_state == "succeeded" else "released"
    now = time.time()
    if state == "settled" and charge["account_type"] == "external" and charge["points"]:
        db.execute("INSERT INTO points_ledger VALUES (?,?,?,?,?,?)",
                   ("job:" + job_id, charge["owner_id"], -charge["points"], "任务成片交付", charge["owner_id"], now))
    db.execute("UPDATE job_point_records SET state=?, updated_at=? WHERE job_id=?", (state, now, job_id))


def write_package(store, ident, title, points, amount, enabled, revision, actor):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT revision FROM point_packages WHERE id=?", (ident,)).fetchone()
        if revision != (old[0] if old else 0):
            raise SettingsConflict("积分套餐已更新，请刷新后再保存。")
        db.execute(
            """INSERT INTO point_packages VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET title=excluded.title,points=excluded.points,
               amount_fen=excluded.amount_fen,enabled=excluded.enabled,revision=excluded.revision,
               updated_at=excluded.updated_at""",
            (ident, title, points, amount, enabled, revision + 1, time.time()),
        )
        audit_event(db, actor, "point_package", ident, {"revision": revision + 1, "enabled": enabled})
        return ident


def packages(store, *, published=False):
    with store.connection() as db:
        return [dict(row) for row in db.execute(
            "SELECT * FROM point_packages WHERE (?=0 OR enabled=1) ORDER BY updated_at DESC LIMIT 100",
            (published,),
        )]


def order_view(row):
    keys = ("id", "owner_id", "package_title", "points", "amount_fen", "state", "created_at", "updated_at", "reversed_at")
    expires = row["created_at"] + 7 * 86400
    return {**{key: row[key] for key in keys}, "expires_at": expires,
            "overdue": row["state"] == "pending" and expires < time.time()}


def orders(store, *, owner=None, offset=0):
    with store.connection() as db:
        rows = db.execute("""SELECT o.*,u.username FROM point_orders AS o JOIN users AS u ON u.id=o.owner_id
                              WHERE (? IS NULL OR o.owner_id=?) ORDER BY o.created_at DESC,o.id DESC LIMIT 51 OFFSET ?""",
                          (owner, owner, offset)).fetchall()
        result = [({**order_view(row), "username": row["username"], "receipt": row["receipt"],
                    "reverse_evidence": row["reverse_evidence"]}
                   if owner is None else order_view(row)) for row in rows[:50]]
        return {"items": result, "next_offset": offset + 50 if len(rows) > 50 else None}


def make_order(store, owner, key, package, revision):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT * FROM point_orders WHERE request_id=?", (key,)).fetchone()
        if existing:
            if existing["owner_id"] != owner or existing["package_id"] != package:
                raise SettingsConflict("这个订单请求编号已用于其他操作。")
            return order_view(existing)
        source = db.execute("SELECT * FROM point_packages WHERE id=? AND enabled=1", (package,)).fetchone()
        if not source:
            raise ValueError("积分套餐已下架。")
        if source["revision"] != revision:
            raise SettingsConflict("积分套餐已更新，请核对价格和积分后再下单。")
        count = db.execute("SELECT count(*) FROM point_orders WHERE owner_id=? AND state='pending'", (owner,)).fetchone()
        if count[0] >= 10:
            raise SettingsConflict("请先处理已有的待核款订单。")
        ident, now = uuid4().hex, time.time()
        db.execute("""INSERT INTO point_orders(id,request_id,owner_id,package_id,package_title,points,amount_fen,state,
                       created_at,updated_at) VALUES (?,?,?,?,?,?,?,'pending',?,?)""",
                   (ident, key, owner, package, source["title"], source["points"], source["amount_fen"], now, now))
        return order_view(db.execute("SELECT * FROM point_orders WHERE id=?", (ident,)).fetchone())


def cancel_order(store, owner, ident):
    with store.connection() as db:
        return bool(db.execute("""UPDATE point_orders SET state='cancelled',updated_at=?
                           WHERE owner_id=? AND id=? AND state IN ('pending','cancelled')""",
                               (time.time(), owner, ident)).rowcount)


def accept_order(store, ident, receipt, amount_fen, actor, *, late_review=""):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        order = db.execute("SELECT * FROM point_orders WHERE id=?", (ident,)).fetchone()
        if not order:
            return None
        if order["amount_fen"] != amount_fen:
            raise SettingsConflict("实收金额与订单金额不一致。")
        if order["state"] == "paid" and order["receipt"] == receipt:
            return order_view(order)
        if order["state"] != "pending":
            raise SettingsConflict("该订单已处理或已取消。")
        if order_view(order)["overdue"] and len(late_review) < 8:
            raise SettingsConflict("订单已过付款期限，请注明迟到付款的核实依据。")
        if db.execute("SELECT 1 FROM point_orders WHERE receipt=?", (receipt,)).fetchone():
            raise SettingsConflict("这条收款凭证已用于其他订单。")
        now = time.time()
        db.execute("UPDATE point_orders SET state='paid',receipt=?,verified_by=?,updated_at=? WHERE id=?",
                   (receipt, actor, now, ident))
        db.execute("INSERT INTO points_ledger VALUES (?,?,?,?,?,?)",
                   ("order:" + ident, order["owner_id"], order["points"], "套餐到账 · " + order["package_title"], actor, now))
        audit_event(db, actor, "point_order_paid", ident, {
            "amount_fen": amount_fen, "points": order["points"], "late_review": late_review,
        })
        return order_view(db.execute("SELECT * FROM point_orders WHERE id=?", (ident,)).fetchone())


def reverse_order(store, ident, evidence, actor):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        order = db.execute("SELECT * FROM point_orders WHERE id=?", (ident,)).fetchone()
        if not order:
            return None
        if order["reversed_at"] and order["reverse_evidence"] == evidence:
            return order_view(order)
        if order["state"] != "paid" or order["reversed_at"]:
            raise SettingsConflict("仅可冲正尚未处理的已核款订单。")
        if account_points(db, order["owner_id"])["available"] < order["points"]:
            raise SettingsConflict("账户可用积分不足，需先核对已使用或预留的积分。")
        now = time.time()
        db.execute("UPDATE point_orders SET reversed_at=?,reverse_evidence=?,reversed_by=?,updated_at=? WHERE id=?",
                   (now, evidence, actor, now, ident))
        db.execute("INSERT INTO points_ledger VALUES (?,?,?,?,?,?)",
                   ("order-reversal:" + ident, order["owner_id"], -order["points"], "已核款订单冲正", actor, now))
        audit_event(db, actor, "point_order_reversed", ident, {"points": order["points"], "evidence": evidence})
        return order_view(db.execute("SELECT * FROM point_orders WHERE id=?", (ident,)).fetchone())
