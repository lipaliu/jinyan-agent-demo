"""SQLite job journal and private media directories."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4


WAITING = ("queued", "provider_queued", "running", "downloading")
JOB_GROUPS = {
    "active": ("queued", "preparing", "submitting", "provider_queued", "running", "downloading"),
    "success": ("succeeded",),
    "attention": ("failed", "submit_unknown", "query_failed", "archive_failed", "expired"),
    "cancelled": ("cancelled",),
}
SUBMISSION_UNKNOWN = "上游是否受理待核对。请按原任务记录核对，避免重复提交。"


class RequestConflict(Exception):
    pass


class Store:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.uploads = self.root / "uploads"
        self.results = self.root / "results"
        self.uploads.mkdir(parents=True, exist_ok=True)
        self.results.mkdir(exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS assets (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    mime TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    metadata TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scenes (
                    asset_id TEXT PRIMARY KEY REFERENCES assets(id),
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    request_id TEXT UNIQUE NOT NULL,
                    spec TEXT NOT NULL,
                    state TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT 'ark',
                    task_id TEXT,
                    error TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    next_at REAL NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS jobs_task_receipt ON jobs(task_id) WHERE task_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS jobs_schedule ON jobs(state, next_at);
                CREATE INDEX IF NOT EXISTS jobs_history ON jobs(created_at DESC);
            """)
            if "provider" not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:
                db.execute("ALTER TABLE jobs ADD COLUMN provider TEXT NOT NULL DEFAULT 'ark'")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.root / "jinyan.sqlite3", timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, request_id, spec):
        encoded = json.dumps(spec, ensure_ascii=False, sort_keys=True)
        key = uuid4().hex
        now = time.time()
        with self.connection() as db:
            db.execute(
                """INSERT INTO jobs (id, request_id, spec, state, created_at, updated_at, next_at)
                   VALUES (?, ?, ?, 'queued', ?, ?, ?) ON CONFLICT(request_id) DO NOTHING""",
                (key, request_id, encoded, now, now, now),
            )
            row = db.execute("SELECT * FROM jobs WHERE request_id = ?", (request_id,)).fetchone()
            if row["spec"] != encoded:
                raise RequestConflict
            return dict(row)

    def request_receipt(self, request_id, spec):
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE request_id = ?", (request_id,)).fetchone()
        if row is None:
            return None
        if json.loads(row["spec"]) != spec:
            raise RequestConflict
        return dict(row)

    def get(self, key):
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (key,)).fetchone()
            return dict(row) if row else None

    def history(self, limit, offset, *, states=(), search="", before=None):
        filters = []
        values = []
        if states:
            filters.append("state IN (" + ",".join("?" for _ in states) + ")")
            values.extend(states)
        if search:
            filters.append("""(instr(lower(json_extract(spec, '$.title')), lower(?)) > 0
                OR instr(lower(id), lower(?)) > 0 OR instr(lower(COALESCE(task_id, '')), lower(?)) > 0)""")
            values.extend((search, search, search))
        if before:
            filters.append("(created_at, id) < (?, ?)")
            values.extend(before)
        where = " WHERE " + " AND ".join(filters) if filters else ""
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM jobs" + where + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (*values, limit, offset)
            )]

    def next_job(self, *, accept_new=True, providers=("ark", "toapis")):
        with self.connection() as db:
            row = db.execute(
                """SELECT * FROM jobs WHERE state IN (?, ?, ?, ?) AND next_at <= ?
                   AND ((state = 'queued' AND ?) OR (state <> 'queued' AND provider IN (?, ?)))
                   ORDER BY next_at, created_at LIMIT 1""",
                (*WAITING, time.time(), accept_new, "ark" if "ark" in providers else "",
                 "toapis" if "toapis" in providers else "")
            ).fetchone()
            return dict(row) if row else None

    def update(self, key, state, *, task_id=None, error=None, delay=0, attempts=0):
        now = time.time()
        with self.connection() as db:
            db.execute(
                """UPDATE jobs SET state = ?, task_id = COALESCE(?, task_id), error = ?,
                   updated_at = ?, next_at = ?, attempts = ? WHERE id = ?""",
                (state, task_id, error, now, now + delay, attempts, key)
            )

    def transition(self, key, previous, state, *, task_id=None, error=None, delay=0, provider=None):
        now = time.time()
        try:
            with self.connection() as db:
                changed = db.execute(
                    """UPDATE jobs SET state = ?, task_id = COALESCE(?, task_id), error = ?,
                       provider = COALESCE(?, provider),
                       updated_at = ?, next_at = ?, attempts = 0 WHERE id = ? AND state = ?""",
                    (state, task_id, error, provider, now, now + delay, key, previous),
                ).rowcount
        except sqlite3.IntegrityError as exc:
            raise RequestConflict from exc
        return bool(changed)

    def recover(self):
        now = time.time()
        with self.connection() as db:
            db.execute(
                "UPDATE jobs SET state = 'queued', updated_at = ?, next_at = ? WHERE state = 'preparing'",
                (now, now)
            )
            db.execute(
                "UPDATE jobs SET state = 'submit_unknown', error = ?, updated_at = ? WHERE state = 'submitting'",
                (SUBMISSION_UNKNOWN, now)
            )

    def add_asset(self, asset, *, scene=False):
        values = (
            asset["id"], asset["kind"], asset["name"], asset["filename"], asset["mime"],
            asset["size"], json.dumps(asset["metadata"]),
        )
        with self.connection() as db:
            db.execute("INSERT INTO assets VALUES (?, ?, ?, ?, ?, ?, ?)", values)
            if scene:
                db.execute("INSERT INTO scenes (asset_id, created_at) VALUES (?, ?)", (asset["id"], time.time()))

    def scene_assets(self, key=None):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT assets.id, assets.name, assets.filename, assets.mime
                   FROM scenes JOIN assets ON scenes.asset_id = assets.id
                   WHERE (? IS NULL OR assets.id = ?)
                   ORDER BY scenes.created_at DESC, assets.id DESC""", (key, key)
            )]

    def asset(self, key):
        with self.connection() as db:
            row = db.execute("SELECT * FROM assets WHERE id = ?", (key,)).fetchone()
            if row is None:
                return None
            asset = dict(row)
            asset["metadata"] = json.loads(asset["metadata"])
            return asset

    def output(self, key):
        return self.results / (key + ".mp4")
