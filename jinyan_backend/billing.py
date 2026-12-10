"""JinYan's explicit points ledger and verified provider costs."""
import csv
from io import StringIO
import json
import time

from .control import SettingsConflict
from .video_options import DEFAULT_RATIO, DEFAULT_RESOLUTION, DURATION_LIMITS
from .wallet import account_points, audit_event


SCHEMA = """
CREATE TABLE IF NOT EXISTS points_ledger (
    request_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES users(id),
    delta INTEGER NOT NULL CHECK(delta<>0),
    reason TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES users(id),
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS points_owner ON points_ledger(owner_id, created_at DESC);
CREATE TABLE IF NOT EXISTS job_provider_costs (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    amount_fen INTEGER NOT NULL CHECK(amount_fen>=0),
    evidence TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES users(id),
    updated_at REAL NOT NULL,
    revision INTEGER NOT NULL
);
"""


class Billing:
    def __init__(self, store):
        self.store = store

    def credits(self, owner):
        with self.store.connection() as db:
            db.execute("BEGIN")
            balances = account_points(db, owner)
            entries = db.execute("SELECT request_id,delta,reason,created_at FROM points_ledger "
                                 "WHERE owner_id=? ORDER BY created_at DESC, rowid DESC LIMIT 50", (owner,))
            return {**balances, "entries": [dict(row) for row in entries]}

    @staticmethod
    def balance(db, owner):
        return account_points(db, owner)["balance"]

    def adjust(self, request_id, owner, delta, reason, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            entry = db.execute("SELECT * FROM points_ledger WHERE request_id=?", (request_id,)).fetchone()
            if entry:
                if (entry["owner_id"], entry["delta"], entry["reason"], entry["actor_id"]) != (owner, delta, reason, actor):
                    raise SettingsConflict("这条积分操作编号已用于其他调整。")
                return self.balance(db, owner)
            if not db.execute("SELECT 1 FROM users WHERE id=?", (owner,)).fetchone():
                return None
            totals = account_points(db, owner)
            if totals["available"] + delta < 0:
                raise SettingsConflict("可用积分不足，无法减去在途任务已占用的积分。")
            db.execute("INSERT INTO points_ledger VALUES (?,?,?,?,?,?)",
                       (request_id, owner, delta, reason, actor, time.time()))
            audit_event(db, actor, "points_adjustment", owner, {"delta": delta, "request_id": request_id})
            return totals["balance"] + delta

    def record_cost(self, job_id, amount, evidence, revision, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT task_id,state FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not job:
                return None
            if not job["task_id"] and (amount or job["state"] in ("queued", "preparing", "submitting", "submit_unknown")):
                raise SettingsConflict("这笔任务尚无可对应的方舟单号或明确终态。")
            old = db.execute("SELECT * FROM job_provider_costs WHERE job_id=?", (job_id,)).fetchone()
            if old and old["amount_fen"] == amount and old["evidence"] == evidence:
                return old["revision"]
            current = old["revision"] if old else 0
            if revision != current:
                raise SettingsConflict("该费用凭证已变更，请刷新后再编辑。")
            self.save_cost(db, job_id, amount, evidence, actor, old, current + 1)
            return current + 1

    @staticmethod
    def save_cost(db, job_id, amount, evidence, actor, old, revision):
        now = time.time()
        db.execute("""INSERT INTO job_provider_costs VALUES (?,?,?,?,?,?)
                      ON CONFLICT(job_id) DO UPDATE SET amount_fen=excluded.amount_fen,evidence=excluded.evidence,
                      actor_id=excluded.actor_id,updated_at=excluded.updated_at,revision=excluded.revision""",
                   (job_id, amount, evidence, actor, now, revision))
        db.execute("INSERT INTO provider_cost_revisions VALUES (?,?,?,?,?,?)",
                   (job_id, revision, amount, evidence, actor, now))
        audit_event(db, actor, "provider_cost", job_id, {
            "before": {"amount_fen": old["amount_fen"], "evidence": old["evidence"]} if old else None,
            "after": {"amount_fen": amount, "evidence": evidence},
        })

    def import_costs(self, csv_text, actor, *, apply=False):
        source = csv.DictReader(StringIO(csv_text.removeprefix("\ufeff")))
        if source.fieldnames != ["provider", "task_id", "amount_fen", "evidence"]:
            raise ValueError("账单表头须为 provider,task_id,amount_fen,evidence。")
        entries = []
        for line, raw in enumerate(source, 2):
            if line > 101 or None in raw or any(value is None for value in raw.values()):
                raise ValueError("每行须填写四列，每批最多导入 100 条。")
            provider, task, amount, evidence = (value.strip() for value in raw.values())
            if (provider not in ("ark", "toapis", "runninghub") or not 1 <= len(task) <= 128
                    or not amount.isascii() or not amount.isdecimal() or len(amount) > 10
                    or int(amount) > 1_000_000_000 or not 1 <= len(evidence) <= 240):
                raise ValueError(f"第 {line} 行的渠道、单号、金额或凭证无效。")
            entries.append({"line": line, "provider": provider, "task_id": task, "amount_fen": int(amount), "evidence": evidence})
        if not entries:
            raise ValueError("请至少填写一条账单明细。")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
            plan = []
            seen = set()
            for entry in entries:
                key = (entry["provider"], entry["task_id"])
                row = db.execute("""SELECT j.id, c.revision, c.amount_fen, c.evidence
                                    FROM jobs j LEFT JOIN job_provider_costs c ON c.job_id=j.id
                                    WHERE j.provider=? AND j.task_id=?""", key).fetchone()
                if key in seen:
                    status = "duplicate"
                elif not row:
                    status = "unmatched"
                elif not row["revision"]:
                    status = "new"
                elif row["amount_fen"] == entry["amount_fen"] and row["evidence"] == entry["evidence"]:
                    status = "unchanged"
                else:
                    status = "conflict"
                seen.add(key)
                plan.append({**entry, "status": status, "job_id": row["id"] if row else None,
                             "current_amount_fen": row["amount_fen"] if row else None})
            allowed = all(item["status"] in ("new", "unchanged") for item in plan)
            written = 0
            if apply and allowed:
                for item in plan:
                    if item["status"] == "new":
                        self.save_cost(db, item["job_id"], item["amount_fen"], item["evidence"], actor, None, 1)
                        written += 1
            return {"items": plan, "allowed": allowed, "written": written}

    def report(self, *, owner=None, offset=0, query="", state=""):
        with self.store.connection() as db:
            db.execute("BEGIN")
            pending = """c.job_id IS NULL AND (j.task_id IS NOT NULL
                         OR j.state='submit_unknown' OR closure.job_id IS NOT NULL)"""
            selection = """FROM jobs AS j
                           LEFT JOIN job_provider_costs AS c ON c.job_id=j.id
                           LEFT JOIN job_point_records AS p ON p.job_id=j.id
                           LEFT JOIN users AS u ON u.id=j.owner_id
                           LEFT JOIN job_review_closures AS closure ON closure.job_id=j.id
                           WHERE (? IS NULL OR j.owner_id=?)
                             AND (?='' OR instr(j.id,?)>0 OR instr(j.request_id,?)>0
                                OR instr(COALESCE(j.task_id,''),?)>0 OR instr(COALESCE(c.evidence,''),?)>0
                                OR instr(lower(COALESCE(json_extract(j.spec,'$.title'),'')),lower(?))>0)"""
            params = (owner, owner, *((query,) * 6))
            states = {
                "pending": pending,
                "confirmed": "c.job_id IS NOT NULL",
                "zero": "c.amount_fen=0",
                "unsubmitted": f"c.job_id IS NULL AND NOT ({pending})",
            }
            if state:
                selection += " AND (" + states[state] + ")"
            totals = db.execute(
                f"""SELECT count(*) AS tasks, count(j.provider_usage) AS with_usage,
                           count(c.job_id) AS confirmed, count(CASE WHEN {pending} THEN 1 END) AS pending,
                          sum(c.amount_fen) AS confirmed_fen,
                          COALESCE(sum(CASE WHEN p.state='settled' AND p.account_type='external' THEN p.points ELSE 0 END),0) AS charged_points,
                          COALESCE(sum(CASE WHEN p.state='settled' AND p.account_type='internal' THEN p.points ELSE 0 END),0) AS internal_points """
                + selection, params,
            ).fetchone()
            rows = db.execute(
                f"""SELECT j.id,j.request_id,j.task_id,j.state,j.provider_usage,j.created_at,
                           ({pending}) AS provider_cost_pending, closure.evidence AS closure_evidence,
                          json_extract(j.spec,'$.title') AS title,json_extract(j.spec,'$.model') AS model,
                          json_extract(j.spec,'$.duration') AS duration,json_extract(j.spec,'$.ratio') AS ratio,
                          json_extract(j.spec,'$.resolution') AS resolution,
                          u.username AS owner,c.amount_fen,c.evidence,COALESCE(c.revision,0) AS revision,
                          p.points,p.state AS points_state,p.account_type AS points_account_type """
                + selection + " ORDER BY j.created_at DESC,j.id DESC LIMIT 51 OFFSET ?", (*params, offset),
            ).fetchall()
            items = []
            for row in rows[:50]:
                item = dict(row)
                if item["provider_usage"]:
                    item["provider_usage"] = json.loads(item["provider_usage"])
                if item["model"] in DURATION_LIMITS:
                    item["ratio"] = item["ratio"] or DEFAULT_RATIO
                    item["resolution"] = item["resolution"] or DEFAULT_RESOLUTION
                items.append(item)
            return {"totals": dict(totals), "items": items,
                    "next_offset": offset + 50 if len(rows) > 50 else None}
