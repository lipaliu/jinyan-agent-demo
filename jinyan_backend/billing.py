"""JinYan's explicit points ledger and verified provider costs."""
import json
import time

from .control import SettingsConflict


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


def event(db, actor, action, target, values):
    db.execute("INSERT INTO operations(created_at,actor,action,target,detail) VALUES (?,?,?,?,?)",
               (time.time(), actor, action, target, json.dumps(values, ensure_ascii=False)))


class Billing:
    def __init__(self, store):
        self.store = store

    def credits(self, owner):
        with self.store.connection() as db:
            balance = self.balance(db, owner)
            entries = db.execute("SELECT request_id,delta,reason,created_at FROM points_ledger "
                                 "WHERE owner_id=? ORDER BY created_at DESC, rowid DESC LIMIT 50", (owner,))
            return {"balance": balance, "entries": [dict(row) for row in entries]}

    @staticmethod
    def balance(db, owner):
        return db.execute("SELECT COALESCE(sum(delta),0) FROM points_ledger WHERE owner_id=?", (owner,)).fetchone()[0]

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
            before = self.balance(db, owner)
            if before + delta < 0:
                raise SettingsConflict("积分余额不足，无法完成此项调减。")
            db.execute("INSERT INTO points_ledger VALUES (?,?,?,?,?,?)",
                       (request_id, owner, delta, reason, actor, time.time()))
            event(db, actor, "points_adjustment", owner, {"delta": delta, "request_id": request_id})
            return before + delta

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
            db.execute(
                """INSERT INTO job_provider_costs VALUES (?,?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET amount_fen=excluded.amount_fen,evidence=excluded.evidence,
                   actor_id=excluded.actor_id,updated_at=excluded.updated_at,revision=excluded.revision""",
                (job_id, amount, evidence, actor, time.time(), current + 1),
            )
            event(db, actor, "provider_cost", job_id, {
                "before": {"amount_fen": old["amount_fen"], "evidence": old["evidence"]} if old else None,
                "after": {"amount_fen": amount, "evidence": evidence},
            })
            return current + 1

    def report(self, *, owner=None, offset=0):
        with self.store.connection() as db:
            selection = """FROM jobs AS j
                           LEFT JOIN job_provider_costs AS c ON c.job_id=j.id
                           LEFT JOIN users AS u ON u.id=j.owner_id
                           WHERE (? IS NULL OR j.owner_id=?)"""
            params = (owner, owner)
            totals = db.execute(
                """SELECT count(*) AS tasks, count(j.provider_usage) AS with_usage,
                          count(c.job_id) AS confirmed,
                          count(CASE WHEN c.job_id IS NULL
                            AND (j.task_id IS NOT NULL OR j.state='submit_unknown') THEN 1 END) AS pending,
                          sum(c.amount_fen) AS confirmed_fen """ + selection, params,
            ).fetchone()
            rows = db.execute(
                """SELECT j.id,j.request_id,j.task_id,j.state,j.provider_usage,j.created_at,
                          json_extract(j.spec,'$.title') AS title,json_extract(j.spec,'$.model') AS model,
                          u.username AS owner,c.amount_fen,c.evidence,COALESCE(c.revision,0) AS revision """
                + selection + " ORDER BY j.created_at DESC,j.id DESC LIMIT 51 OFFSET ?", (*params, offset),
            ).fetchall()
            return {"totals": dict(totals),
                    "items": [{**row, "provider_usage": json.loads(row["provider_usage"]) if row["provider_usage"] else None}
                              for row in rows[:50]],
                    "next_offset": offset + 50 if len(rows) > 50 else None}
