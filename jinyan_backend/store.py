"""SQLite job journal and private media directories."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .control import Control, SettingsConflict, migrate
from .billing import SCHEMA as BILLING_SCHEMA
from . import wallet
from .database import (
    DB_FILENAME, SCHEMA_VERSION, apply_schema, upgrade_account_directory, upgrade_routing, upgrade_scene_directory,
    upgrade_scenes, upgrade_wallet,
)
from .seedance import MODELS


WAITING = ("queued", "provider_queued", "running", "downloading")
EXECUTING = ("preparing", "submitting", "provider_queued", "running")
JOB_GROUPS = {
    "active": ("queued", "preparing", "submitting", "provider_queued", "running", "downloading"),
    "success": ("succeeded",),
    "attention": ("failed", "submit_unknown", "query_failed", "archive_failed", "expired"),
    "cancelled": ("cancelled",),
}
JOB_VIEW = """SELECT jobs.*,
    (SELECT points FROM job_point_records WHERE job_id=jobs.id) AS customer_points,
    (SELECT state FROM job_point_records WHERE job_id=jobs.id) AS points_state,
    (SELECT account_type FROM job_point_records WHERE job_id=jobs.id) AS points_account_type FROM jobs"""

SUBMISSION_UNKNOWN = "上游是否受理待核对。请核对供应商任务记录，避免重复提交。"


class RequestConflict(Exception):
    pass


class QueueFull(ValueError):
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
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise ValueError("数据库版本高于当前程序，请使用对应的金颜版本。")
            if version == 0:
                apply_schema(db, """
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
                migrate(db)
                apply_schema(db, BILLING_SCHEMA)
            if version < 2:
                upgrade_wallet(db, wallet.SCHEMA)
            if version < 3:
                upgrade_routing(db)
            if version < 4:
                upgrade_scenes(db)
            if version < 5:
                upgrade_account_directory(db)
            if version < 6:
                db.execute("ALTER TABLE templates ADD COLUMN example_url TEXT")
            if version < 7:
                db.execute("ALTER TABLE templates ADD COLUMN resolution TEXT")
                db.execute("ALTER TABLE templates ADD COLUMN ratio TEXT")
            if version < 8:
                upgrade_scene_directory(db)
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.control = Control(self)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.root / DB_FILENAME, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, request_id, spec, *, owner=None, config=None, expected_rate=None, provider="ark"):
        encoded = json.dumps(spec, ensure_ascii=False, sort_keys=True)
        key = uuid4().hex
        now = time.time()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE request_id=?", (request_id,)).fetchone()
            if row:
                if row["owner_id"] != owner or row["spec"] != encoded:
                    raise RequestConflict
                return self._job(db, row["id"])
            if config and owner:
                pending = db.execute("SELECT count(*) FROM jobs WHERE owner_id=? AND state='queued'", (owner,)).fetchone()
                if pending[0] >= config["max_queued_per_user"]:
                    raise QueueFull("等待中的任务已到账号上限。")
            db.execute(
                """INSERT INTO jobs (id, request_id, spec, state, created_at, updated_at, next_at, owner_id, config, provider)
                   VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)""",
                (key, request_id, encoded, now, now, now, owner, json.dumps(config, ensure_ascii=False) if config else None, provider),
            )
            if config and owner and spec["model"] in MODELS:
                wallet.admit(db, key, owner, spec, expected_rate)
            return self._job(db, key)

    def request_receipt(self, request_id, spec, *, owner=None):
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                return None
            if row["owner_id"] != owner or json.loads(row["spec"]) != spec:
                raise RequestConflict
            return self._job(db, row["id"])

    def get(self, key):
        with self.connection() as db:
            return self._job(db, key)

    def find_receipt(self, request_id, owner):
        with self.connection() as db:
            row = db.execute(JOB_VIEW + " WHERE request_id=? AND owner_id IS ?", (request_id, owner)).fetchone()
            return dict(row) if row else None

    def job_statuses(self, keys, owner):
        placeholders = ",".join("?" for _ in keys)
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                JOB_VIEW + f" WHERE id IN ({placeholders}) AND owner_id IS ?", (*keys, owner)
            )]

    @staticmethod
    def _job(db, key):
        row = db.execute(JOB_VIEW + " WHERE id=?", (key,)).fetchone()
        return dict(row) if row else None

    def history(self, limit, offset, *, states=(), search="", before=None, owner=None):
        filters = []
        values = []
        if owner is not None:
            filters.append("owner_id=?")
            values.append(owner)
        if states:
            filters.append("state IN (" + ",".join("?" for _ in states) + ")")
            values.extend(states)
        if search:
            filters.append("""(instr(lower(json_extract(spec, '$.title')), lower(?)) > 0
                OR instr(lower(id), lower(?)) > 0 OR instr(lower(COALESCE(task_id, '')), lower(?)) > 0
                OR instr(lower(request_id), lower(?)) > 0)""")
            values.extend((search,) * 4)
        if before:
            filters.append("(created_at, id) < (?, ?)")
            values.extend(before)
        where = " WHERE " + " AND ".join(filters) if filters else ""
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                JOB_VIEW + where + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (*values, limit, offset)
            )]

    @staticmethod
    def can_start(db, config):
        total = db.execute("SELECT count(*) FROM jobs WHERE state IN (?,?,?,?)", EXECUTING).fetchone()[0]
        return not config["paused"] and total < config["max_active"]

    def next_job(self, config=None, *, providers=("ark", "toapis", "runninghub")):
        if not providers:
            return None
        provider_placeholders = ",".join("?" for _ in providers)
        with self.connection() as db:
            admission = self.can_start(db, config) if config else True
            row = db.execute(
                f"""SELECT * FROM jobs AS j WHERE state IN (?,?,?,?) AND next_at<=?
                   AND provider IN ({provider_placeholders})
                   AND (state!='queued' OR (? AND (
                        SELECT count(*) FROM jobs WHERE owner_id IS j.owner_id AND state IN (?,?,?,?)
                   ) < ?))
                   ORDER BY next_at, created_at, id LIMIT 1""",
                (*WAITING, time.time(), *providers, admission, *EXECUTING, config["max_active_per_user"] if config else 2**31),
            ).fetchone()
            return dict(row) if row else None

    def claim(self, job, config=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if config:
                if not self.can_start(db, config):
                    return False
                count = db.execute("SELECT count(*) FROM jobs WHERE owner_id IS ? AND state IN (?,?,?,?)",
                                   (job["owner_id"], *EXECUTING)).fetchone()[0]
                if count >= config["max_active_per_user"]:
                    return False
            return bool(db.execute(
                "UPDATE jobs SET state='preparing', updated_at=? WHERE id=? AND state='queued'",
                (time.time(), job["id"]),
            ).rowcount)

    def update(self, key, state, *, task_id=None, error=None, delay=0, attempts=0):
        now = time.time()
        with self.connection() as db:
            updated = db.execute(
                """UPDATE jobs SET state = ?, task_id = COALESCE(?, task_id), error = ?,
                   updated_at = ?, next_at = ?, attempts = ?,
                   provider_started_at=COALESCE(provider_started_at, CASE WHEN ? IS NOT NULL THEN ? END)
                   WHERE id = ?""",
                (state, task_id, error, now, now + delay, attempts, task_id, now, key)
            ).rowcount
            if updated:
                wallet.finish(db, key, state)

    def transition(self, key, previous, state, *, task_id=None, error=None, delay=0, provider=None):
        now = time.time()
        try:
            with self.connection() as db:
                changed = db.execute(
                    """UPDATE jobs SET state = ?, task_id = COALESCE(?, task_id), error = ?,
                       provider=COALESCE(?, provider),
                       updated_at = ?, next_at = ?, attempts = 0,
                       provider_started_at=CASE WHEN ? IN ('provider_queued','running') THEN ? ELSE provider_started_at END
                       WHERE id = ? AND state = ?""",
                    (state, task_id, error, provider, now, now + delay, state, now, key, previous),
                ).rowcount
                if changed:
                    wallet.finish(db, key, state)
        except sqlite3.IntegrityError as exc:
            raise RequestConflict from exc
        return bool(changed)

    def close_unfulfilled(self, key, evidence, actor):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT state FROM jobs WHERE id=?", (key,)).fetchone()
            if not job:
                return False
            existing = db.execute("SELECT evidence FROM job_review_closures WHERE job_id=?", (key,)).fetchone()
            if existing and existing["evidence"] == evidence:
                return True
            if job["state"] not in ("submit_unknown", "query_failed", "archive_failed"):
                raise SettingsConflict("只能终止已暂停且确认无法交付的任务。")
            now = time.time()
            db.execute("INSERT INTO job_review_closures VALUES (?,?,?,?,?)", (key, job["state"], evidence, actor, now))
            db.execute("UPDATE jobs SET state='failed', error=?, updated_at=?, next_at=? WHERE id=?",
                       ("管理员已核实任务无法交付，任务已终止。", now, now, key))
            wallet.finish(db, key, "failed")
            wallet.audit_event(db, actor, "job_close_no_delivery", key, {"previous_state": job["state"]})
            return True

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

    def add_asset(self, asset, *, scene=False, owner=None, scene_folder=None):
        values = (
            asset["id"], asset["kind"], asset["name"], asset["filename"], asset["mime"],
            asset["size"], json.dumps(asset["metadata"]), owner,
        )
        with self.connection() as db:
            db.execute("INSERT INTO assets(id,kind,name,filename,mime,size,metadata,owner_id) VALUES (?,?,?,?,?,?,?,?)", values)
            if scene:
                self.check_scene_folder(db, scene_folder, owner)
                db.execute("INSERT INTO scenes (asset_id, created_at) VALUES (?, ?)", (asset["id"], time.time()))
                if scene_folder is not None:
                    db.execute("INSERT INTO scene_details (asset_id, folder_id) VALUES (?, ?)", (asset["id"], scene_folder))

    def scene_assets(self, key=None, *, owner=None):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT assets.id, assets.name, assets.filename, assets.mime, assets.metadata, assets.owner_id, scenes.shared,
                          scenes.created_at, d.name AS display_name, d.folder_id,
                          COALESCE(d.description, '') AS description, COALESCE(d.revision, 0) AS revision
                   FROM scenes JOIN assets ON scenes.asset_id = assets.id
                   LEFT JOIN scene_details AS d ON d.asset_id = assets.id
                   WHERE (? IS NULL OR assets.id = ?)
                   AND (? IS NULL OR assets.owner_id=? OR scenes.shared=1)
                   ORDER BY scenes.created_at DESC, assets.id DESC""", (key, key, owner, owner)
            )]

    def scene_folders(self, owner, *, include_archived=False):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT id,parent_id,name,revision,archived FROM scene_folders
                   WHERE owner_id IS ? AND (? OR archived=0) ORDER BY name,id""", (owner, include_archived),
            )]

    def scene_folder_exists(self, folder_id, owner):
        with self.connection() as db:
            return db.execute("SELECT 1 FROM scene_folders WHERE id=? AND owner_id IS ? AND archived=0", (folder_id, owner)).fetchone() is not None

    def add_scene_folder(self, name, parent_id, owner):
        folder = {"id": uuid4().hex, "parent_id": parent_id, "name": name, "revision": 0, "archived": False}
        try:
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self.check_scene_folder(db, parent_id, owner)
                db.execute("INSERT INTO scene_folders(id,parent_id,name,owner_id) VALUES (?,?,?,?)",
                           (folder["id"], parent_id, name, owner))
        except sqlite3.IntegrityError:
            raise RequestConflict from None
        return folder

    @staticmethod
    def check_scene_folder(db, folder_id, owner):
        if folder_id is not None and not db.execute(
            "SELECT 1 FROM scene_folders WHERE id=? AND owner_id IS ? AND archived=0", (folder_id, owner)
        ).fetchone():
            raise ValueError("目标目录不存在或已归档。")

    def update_scene_details(self, asset_id, *, name, description, folder_id, revision, owner):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT COALESCE(d.revision, 0) FROM scenes
                   JOIN assets ON assets.id=scenes.asset_id LEFT JOIN scene_details AS d USING (asset_id)
                   WHERE scenes.asset_id=? AND assets.owner_id IS ?""", (asset_id, owner),
            ).fetchone()
            if row is None:
                return False
            if row[0] != revision:
                raise RequestConflict
            self.check_scene_folder(db, folder_id, owner)
            db.execute(
                """INSERT INTO scene_details (asset_id, folder_id, name, description, revision)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(asset_id) DO UPDATE SET folder_id=excluded.folder_id, name=excluded.name,
                       description=excluded.description, revision=excluded.revision""",
                (asset_id, folder_id, name, description, revision + 1),
            )
            return True

    def asset(self, key):
        with self.connection() as db:
            row = db.execute("SELECT assets.*, COALESCE(scenes.shared,0) AS shared FROM assets "
                             "LEFT JOIN scenes ON scenes.asset_id=assets.id WHERE assets.id=?", (key,)).fetchone()
            if row is None:
                return None
            asset = dict(row)
            asset["metadata"] = json.loads(asset["metadata"])
            return asset

    def record_usage(self, key, usage):
        if not isinstance(usage, dict):
            return
        numbers = {name: usage[name] for name in ("completion_tokens", "total_tokens", "input_tokens", "output_tokens")
                   if type(usage.get(name)) is int and 0 <= usage[name] < 2**53}
        if numbers:
            with self.connection() as db:
                db.execute("UPDATE jobs SET provider_usage=? WHERE id=?", (json.dumps(numbers), key))

    def output(self, key):
        return self.results / (key + ".mp4")
