"""SQLite job journal and private media directories."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .control import Control, SettingsConflict, migrate
from .capacity import group_limit, policy
from .billing import SCHEMA as BILLING_SCHEMA
from . import wallet
from .database import (
    DB_FILENAME, SCHEMA_VERSION, apply_schema, upgrade_account_directory, upgrade_image_jobs, upgrade_integrated_release, upgrade_routing,
    upgrade_capacity, upgrade_followup, upgrade_media_scheduling, upgrade_observability, upgrade_order_review,
    upgrade_queue_fairness, upgrade_scenes, upgrade_wallet,
)
from .seedance import MODELS


WAITING = ("queued", "provider_queued", "running", "downloading", "query_failed")
EXECUTING = ("preparing", "submitting", "provider_queued", "running")
LOCAL_SUBMISSION = EXECUTING[:2]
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
            if version < 9:
                upgrade_integrated_release(db)
            if version < 10:
                db.execute("ALTER TABLE jobs ADD COLUMN archive_urls TEXT")
                db.execute("ALTER TABLE jobs ADD COLUMN archive_urls_at REAL")
                db.execute("ALTER TABLE jobs ADD COLUMN background_poll_until REAL")
                db.execute("ALTER TABLE jobs ADD COLUMN result_metadata TEXT")
                db.execute("ALTER TABLE jobs ADD COLUMN state_revision INTEGER NOT NULL DEFAULT 0")
                db.execute("ALTER TABLE jobs ADD COLUMN submission_details TEXT")
            if version < 11:
                upgrade_image_jobs(db)
            if version < 12:
                upgrade_order_review(db)
            if version < 13:
                upgrade_followup(db)
            if version < 14:
                upgrade_capacity(db)
            if version < 15:
                upgrade_queue_fairness(db)
            if version < 16:
                upgrade_observability(db)
            if version < 17:
                upgrade_media_scheduling(db)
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

    def create(self, request_id, spec, *, owner=None, config=None, expected_rate=None, expected_points=None, provider="ark"):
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
                """INSERT INTO jobs (id, request_id, spec, state, created_at, updated_at, next_at, owner_id, config, provider, stage_started_at)
                   VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)""",
                (key, request_id, encoded, now, now, now, owner, json.dumps(config, ensure_ascii=False) if config else None, provider, now),
            )
            if config and owner and spec["model"] in MODELS:
                wallet.admit(db, key, owner, spec, expected_rate, expected_points=expected_points)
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
    def active_counts(db):
        rows = db.execute("""SELECT provider,count(*) AS count
                             FROM jobs WHERE state IN (?,?,?,?) GROUP BY provider""", EXECUTING)
        return {row["provider"]: row["count"] for row in rows}

    @staticmethod
    def has_slot(config, provider, counts, relay_local=0):
        if config["paused"]:
            return False
        if config.get("toapis_unlimited_inflight"):
            if provider == "toapis":
                explicit_limit = config.get("provider_limits", {}).get(provider, {}).get("max_active")
                return relay_local < 1 and (explicit_limit is None or counts.get(provider, 0) < explicit_limit)
            counts = {name: count for name, count in counts.items() if name != "toapis"}
        white = provider == "runninghub"
        active = sum(count for name, count in counts.items() if (name == "runninghub") == white)
        return active < group_limit(config, provider) and counts.get(provider, 0) < policy(config, provider)["max_active"]

    @staticmethod
    def relay_submissions(db, config):
        if not config.get("toapis_unlimited_inflight"):
            return 0
        return db.execute("SELECT count(*) FROM jobs WHERE provider='toapis' AND state IN (?,?)", LOCAL_SUBMISSION).fetchone()[0]

    def next_job(self, config=None, *, providers=("ark", "toapis", "runninghub"), states=WAITING,
                 submitting_providers=None):
        if not providers:
            return None
        provider_marks = ",".join("?" for _ in providers)
        state_marks = ",".join("?" for _ in states)
        submitters = providers if submitting_providers is None else submitting_providers
        now = time.time()
        with self.connection() as db:
            if "queued" not in states:
                row = db.execute(
                    f"""SELECT * FROM jobs WHERE state IN ({state_marks}) AND next_at<=?
                        AND (state!='query_failed' OR background_poll_until>?) AND provider IN ({provider_marks})
                        ORDER BY next_at,created_at,id LIMIT 1""",
                    (*states, now, now, *providers),
                ).fetchone()
                return dict(row) if row else None
            if config:
                counts = self.active_counts(db)
                relay_local = self.relay_submissions(db, config)
                submitters = tuple(name for name in submitters if self.has_slot(config, name, counts, relay_local))
            submit_marks = ",".join("?" for _ in submitters) or "NULL"
            preferred = config["max_active_per_user"] if config else 0
            row = db.execute(
                f"""WITH active AS (
                        SELECT owner_id, provider='runninghub' AS white, count(*) AS slots
                        FROM jobs WHERE state IN (?,?,?,?)
                        AND (NOT ? OR provider!='toapis' OR state IN (?,?)) GROUP BY owner_id, white
                    )
                    SELECT j.* FROM jobs AS j LEFT JOIN active AS a
                      ON a.owner_id IS j.owner_id AND a.white=(j.provider='runninghub')
                    WHERE j.state IN ({state_marks}) AND j.next_at<=?
                      AND (j.state!='query_failed' OR j.background_poll_until>?)
                      AND j.provider IN ({provider_marks})
                      AND (j.state!='queued' OR j.provider IN ({submit_marks}))
                      AND (j.state!='queued' OR NOT EXISTS (
                        SELECT 1 FROM json_each(?) limits
                        WHERE limits.key=j.provider||'/'||j.capacity_model||'/'||j.capacity_resolution
                          AND limits.value <= (SELECT count(*) FROM jobs live
                            WHERE live.state IN (?,?,?,?) AND live.provider=j.provider
                              AND live.capacity_model=j.capacity_model AND live.capacity_resolution=j.capacity_resolution)
                      ))
                    ORDER BY
                      CASE WHEN j.state='queued' AND ? > 0 AND COALESCE(a.slots,0) >= ? THEN 1 ELSE 0 END,
                      CASE WHEN j.state='queued' AND ? > 0 THEN COALESCE(a.slots,0) ELSE 0 END,
                      j.next_at, j.created_at, j.id LIMIT 1""",
                (*EXECUTING, bool(config and config.get("toapis_unlimited_inflight")), *LOCAL_SUBMISSION,
                 *states, now, now, *providers, *submitters,
                 json.dumps(config.get("spec_slot_limits", {}) if config else {}), *EXECUTING,
                 preferred, preferred, preferred),
            ).fetchone()
            return dict(row) if row else None

    def open_submit_providers(self, providers):
        with self.connection() as db:
            cooling = {row["provider"] for row in db.execute(
                "SELECT provider FROM provider_submit_gates WHERE next_at>?", (time.time(),))}
        return tuple(name for name in providers if name not in cooling)

    def delay_provider_submission(self, provider, delay):
        with self.connection() as db:
            db.execute("""INSERT INTO provider_submit_gates(provider,next_at) VALUES(?,?)
                         ON CONFLICT(provider) DO UPDATE SET next_at=MAX(next_at, excluded.next_at)""",
                       (provider, time.time() + delay))

    def claim(self, job, config=None):
        now = time.time()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if config:
                current = db.execute("SELECT provider,capacity_model,capacity_resolution FROM jobs WHERE id=? AND state='queued'",
                                     (job["id"],)).fetchone()
                if not current or not self.has_slot(config, current["provider"], self.active_counts(db), self.relay_submissions(db, config)):
                    return False
                key = "/".join(current)
                cap = config.get("spec_slot_limits", {}).get(key)
                if cap and db.execute("""SELECT count(*) FROM jobs WHERE state IN (?,?,?,?)
                                         AND provider=? AND capacity_model=? AND capacity_resolution=?""",
                                      (*EXECUTING, *current)).fetchone()[0] >= cap:
                    return False
            return bool(db.execute(
                """UPDATE jobs SET state='preparing', updated_at=?, stage_started_at=?,
                   first_preparing_at=COALESCE(first_preparing_at,?), error=NULL, failure_code=NULL,
                   state_revision=state_revision+1
                   WHERE id=? AND state='queued'""",
                (now, now, now, job["id"]),
            ).rowcount)

    def defer(self, key, state, delay):
        with self.connection() as db:
            db.execute("UPDATE jobs SET next_at=MAX(next_at,?) WHERE id=? AND state=?",
                       (time.time() + delay, key, state))

    def update(self, key, state, *, task_id=None, error=None, delay=0, attempts=0,
               checked_at=None, progress=None, completed_at=None, failure_code=None, expected=None,
               archive_urls=None, background_until=None, result_metadata=None):
        now = time.time()
        previous, revision = expected if expected is not None else (None, None)
        urls = json.dumps(archive_urls) if archive_urls else None
        with self.connection() as db:
            updated = db.execute(
                """UPDATE jobs SET state = ?, task_id = COALESCE(?, task_id), error = ?,
                   updated_at = ?, next_at = ?, attempts = ?,
                   stage_started_at=CASE WHEN state!=? THEN ? ELSE COALESCE(stage_started_at, updated_at) END,
                   provider_started_at=COALESCE(provider_started_at, CASE WHEN ? IS NOT NULL THEN ? END),
                   last_checked_at=COALESCE(?, last_checked_at), provider_progress=?,
                   provider_completed_at=COALESCE(?, provider_completed_at), failure_code=?,
                   archive_urls=CASE WHEN ?='downloading' THEN COALESCE(?, archive_urls) ELSE NULL END,
                   archive_urls_at=CASE WHEN ? IS NOT NULL THEN ? WHEN ?='downloading' THEN archive_urls_at END,
                   background_poll_until=CASE WHEN ?='query_failed' THEN COALESCE(?, background_poll_until) END,
                   result_metadata=COALESCE(?, result_metadata), state_revision=state_revision+1
                   WHERE id=? AND (? IS NULL OR (state=? AND state_revision=?))""",
                (state, task_id, error, now, now + delay, attempts, state, now, task_id, now,
                 checked_at, progress, completed_at, failure_code, state, urls, urls, now, state, state, background_until,
                 json.dumps(result_metadata) if result_metadata else None, key, previous, previous, revision),
            ).rowcount
            if updated:
                wallet.finish(db, key, state)
            return bool(updated)

    def transition(self, key, previous, state, *, task_id=None, error=None, delay=0, provider=None, review=None,
                   submission_details=None):
        now = time.time()
        try:
            with self.connection() as db:
                changed = db.execute(
                    """UPDATE jobs SET state = ?, task_id = COALESCE(?, task_id), error = ?,
                       provider=COALESCE(?, provider),
                       updated_at = ?, next_at = ?, attempts = 0,
                       stage_started_at=CASE WHEN state!=? THEN ? ELSE COALESCE(stage_started_at, updated_at) END,
                       provider_started_at=COALESCE(provider_started_at, CASE WHEN ? IS NOT NULL THEN ? END),
                       query_resumed_at=CASE WHEN state='query_failed' AND ?='provider_queued' THEN ? ELSE query_resumed_at END,
                       background_poll_until=NULL,
                       submitted_at=CASE WHEN ?='submitting' THEN ? ELSE submitted_at END,
                       state_revision=state_revision+1, submission_details=COALESCE(?, submission_details)
                       WHERE id = ? AND state = ?""",
                    (state, task_id, error, provider, now, now + delay, state, now, task_id, now, state, now,
                     state, now, json.dumps(submission_details, ensure_ascii=False) if submission_details else None,
                     key, previous),
                ).rowcount
                if changed:
                    wallet.finish(db, key, state)
                    if review:
                        actor, evidence = review
                        wallet.audit_event(db, actor, "runninghub_receipt_reconcile", key,
                                           {"receipt": task_id, "evidence": evidence})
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
            db.execute("UPDATE jobs SET state='failed', error=?, updated_at=?, next_at=?, stage_started_at=? WHERE id=?",
                       ("管理员已核实任务无法交付，任务已终止。", now, now, now, key))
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
            asset["size"], json.dumps(asset["metadata"]), owner, asset.get("sha256"),
        )
        with self.connection() as db:
            if not scene and asset.get("sha256"):
                db.execute("BEGIN IMMEDIATE")
                matches = db.execute("""
                    SELECT id, filename FROM assets AS a
                    WHERE a.owner_id IS ? AND a.kind=? AND a.name=? AND a.sha256=?
                    AND NOT EXISTS (SELECT 1 FROM scenes WHERE asset_id=a.id) ORDER BY a.id
                    """, (owner, asset["kind"], asset["name"], asset["sha256"])).fetchall()
                for row in matches:
                    if (self.uploads / row["filename"]).is_file():
                        return row["id"]
            db.execute("INSERT INTO assets(id,kind,name,filename,mime,size,metadata,owner_id,sha256) VALUES (?,?,?,?,?,?,?,?,?)", values)
            if scene:
                self.check_scene_folder(db, scene_folder, owner)
                db.execute("INSERT INTO scenes (asset_id, created_at) VALUES (?, ?)", (asset["id"], time.time()))
                if scene_folder is not None:
                    db.execute("INSERT INTO scene_details (asset_id, folder_id) VALUES (?, ?)", (asset["id"], scene_folder))

        return asset["id"]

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
