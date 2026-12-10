"""SQLite schema evolution, diagnostics and verified online snapshots."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time

from cryptography.fernet import Fernet, InvalidToken


SCHEMA_VERSION = 17
DB_FILENAME = "jinyan.sqlite3"
KEY_FILENAME = "configuration.key"
MANIFEST = "database-backup.json"


def apply_schema(db, schema):
    for statement in schema.split(";"):
        if statement.strip():
            db.execute(statement)


def upgrade_followup(db):
    db.execute("ALTER TABLE model_point_rates ADD COLUMN pricing TEXT NOT NULL DEFAULT '{}'")
    db.execute("ALTER TABLE job_point_records ADD COLUMN quote_snapshot TEXT")
    apply_schema(db, """
        CREATE TABLE video_previews (
            job_id TEXT PRIMARY KEY REFERENCES jobs(id), state TEXT NOT NULL,
            updated_at REAL NOT NULL, error TEXT
        );
        CREATE TABLE worker_status (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), instance TEXT NOT NULL,
            revision TEXT NOT NULL, updated_at REAL NOT NULL, capabilities TEXT NOT NULL
        );
        CREATE TABLE hold_assignments (
            job_id TEXT PRIMARY KEY REFERENCES jobs(id), reviewer TEXT REFERENCES users(id),
            updated_at REAL NOT NULL
        );
        CREATE TABLE reference_checks (
            owner_id TEXT NOT NULL, url_hash TEXT NOT NULL, metadata TEXT NOT NULL,
            expires_at REAL NOT NULL, PRIMARY KEY(owner_id,url_hash)
        );
        CREATE INDEX image_history_order ON image_jobs(owner_id,created_at DESC,id DESC);
    """)


def upgrade_capacity(db):
    db.execute("ALTER TABLE video_previews ADD COLUMN accessed_at REAL")
    apply_schema(db, """
        CREATE TABLE reference_preflights (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, url_hash TEXT NOT NULL,
            model TEXT NOT NULL, provider TEXT NOT NULL, input_ciphertext BLOB,
            state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed')),
            created_at REAL NOT NULL, updated_at REAL NOT NULL, expires_at REAL NOT NULL,
            metadata TEXT, error TEXT
        );
        CREATE INDEX reference_preflights_queue ON reference_preflights(state,created_at);
        CREATE INDEX reference_preflights_owner ON reference_preflights(owner,url_hash,model,provider);
        CREATE INDEX jobs_provider_archive ON jobs(provider,updated_at DESC) WHERE state='succeeded';
        CREATE TABLE provider_rate_limits (
            provider TEXT NOT NULL, minute INTEGER NOT NULL, count INTEGER NOT NULL,
            PRIMARY KEY(provider,minute)
        );
    """)


def upgrade_queue_fairness(db):
    db.execute("ALTER TABLE video_previews ADD COLUMN queued_at REAL")
    db.execute("UPDATE video_previews SET queued_at=updated_at WHERE state IN ('queued','running')")
    apply_schema(db, """
        CREATE INDEX video_previews_queue ON video_previews(state,queued_at);
        CREATE TABLE provider_incidents (
            provider TEXT NOT NULL, minute INTEGER NOT NULL, job_id TEXT NOT NULL REFERENCES jobs(id),
            phase TEXT NOT NULL CHECK(phase IN ('submission','generation','archive')),
            kind TEXT NOT NULL CHECK(kind IN ('failure','timeout')),
            PRIMARY KEY(provider,minute,job_id,phase,kind)
        );
        CREATE INDEX provider_incidents_age ON provider_incidents(minute);
        CREATE TABLE capacity_tracking (id INTEGER PRIMARY KEY CHECK(id=1), started_at REAL NOT NULL);
    """)
    db.execute("INSERT INTO capacity_tracking VALUES (1,?)", (time.time(),))


def upgrade_observability(db):
    spec = "CASE WHEN json_valid(spec) THEN spec ELSE '{}' END"
    model = f"json_extract({spec},'$.model')"
    resolution = f"json_extract({spec},'$.resolution')"
    db.execute(f"""ALTER TABLE jobs ADD COLUMN capacity_model TEXT GENERATED ALWAYS AS (
                    CASE WHEN {model} IN ('seedance-2.0','seedance-2.5','runninghub-video-white-model')
                    THEN {model} ELSE 'unknown' END) VIRTUAL""")
    db.execute(f"""ALTER TABLE jobs ADD COLUMN capacity_resolution TEXT GENERATED ALWAYS AS (
                    CASE WHEN capacity_model='runninghub-video-white-model' THEN 'source'
                         WHEN capacity_model='unknown' THEN 'unknown'
                         WHEN {resolution} IS NULL THEN '720p'
                         WHEN {resolution} IN ('480p','720p','1080p','4k') THEN {resolution}
                         ELSE 'unknown' END) VIRTUAL""")
    db.execute("ALTER TABLE video_previews ADD COLUMN source_sha256 TEXT")
    db.execute("ALTER TABLE video_previews ADD COLUMN source_stamp TEXT")
    db.execute("ALTER TABLE video_previews ADD COLUMN encoding_version TEXT")
    db.execute("ALTER TABLE video_previews ADD COLUMN artifact_stamp TEXT")
    apply_schema(db, """
        CREATE INDEX jobs_capacity_group ON jobs(provider,capacity_model,capacity_resolution,updated_at DESC)
            WHERE state='succeeded';
        CREATE TABLE background_queue_history (
            queue TEXT NOT NULL CHECK(queue IN ('preflight','preview')), bucket INTEGER NOT NULL,
            queued INTEGER NOT NULL DEFAULT 0, started INTEGER NOT NULL DEFAULT 0,
            succeeded INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, timed_out INTEGER NOT NULL DEFAULT 0,
            wait_ms INTEGER NOT NULL DEFAULT 0, run_ms INTEGER NOT NULL DEFAULT 0,
            run_samples INTEGER NOT NULL DEFAULT 0, peak_queued INTEGER NOT NULL DEFAULT 0,
            peak_running INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(queue,bucket)
        );
        CREATE INDEX background_queue_history_age ON background_queue_history(bucket);
    """)


def upgrade_media_scheduling(db):
    db.execute("ALTER TABLE video_previews ADD COLUMN play_count INTEGER NOT NULL DEFAULT 0")
    db.execute("ALTER TABLE video_previews ADD COLUMN last_played_at REAL")
    db.execute("ALTER TABLE video_previews ADD COLUMN warm INTEGER NOT NULL DEFAULT 0")
    apply_schema(db, """
        CREATE TABLE queue_stage_histogram (
            bucket INTEGER NOT NULL, queue TEXT NOT NULL, stage TEXT NOT NULL,
            upper_ms INTEGER NOT NULL, samples INTEGER NOT NULL,
            PRIMARY KEY(bucket,queue,stage,upper_ms)
        );
        CREATE TABLE preview_warm_runs (
            started_at REAL PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id)
        );
        CREATE INDEX preview_warm_by_job ON preview_warm_runs(job_id,started_at);
        CREATE INDEX video_previews_played ON video_previews(last_played_at DESC) WHERE play_count>0;
        CREATE INDEX jobs_active_spec ON jobs(provider,capacity_model,capacity_resolution)
            WHERE state IN ('preparing','submitting','provider_queued','running');
    """)


def upgrade_wallet(db, schema):
    columns = {column[1] for column in db.execute("PRAGMA table_info(users)")}
    if "account_type" not in columns:
        db.execute("""ALTER TABLE users ADD COLUMN account_type TEXT NOT NULL DEFAULT 'internal'
                      CHECK(account_type IN ('internal','external'))""")
    if "is_super_admin" not in columns:
        db.execute("ALTER TABLE users ADD COLUMN is_super_admin INTEGER NOT NULL DEFAULT 0 CHECK(is_super_admin IN (0,1))")
        db.execute("""UPDATE users SET is_super_admin=1 WHERE id=(
                          SELECT id FROM users WHERE role='admin' ORDER BY enabled DESC,created_at,id LIMIT 1)""")
    apply_schema(db, schema)
    db.execute("""INSERT OR IGNORE INTO provider_cost_revisions(job_id,revision,amount_fen,evidence,actor_id,updated_at)
                  SELECT job_id,revision,amount_fen,evidence,actor_id,updated_at FROM job_provider_costs""")
    db.execute("PRAGMA user_version=2")


def upgrade_routing(db):
    columns = {column[1] for column in db.execute("PRAGMA table_info(jobs)")}
    if "provider" not in columns:
        db.execute("ALTER TABLE jobs ADD COLUMN provider TEXT NOT NULL DEFAULT 'ark'")
    db.execute("UPDATE jobs SET provider='runninghub' WHERE json_extract(spec, '$.model')='runninghub-video-white-model'")
    db.execute("DROP INDEX IF EXISTS jobs_task_receipt")
    db.execute("CREATE UNIQUE INDEX jobs_task_receipt ON jobs(provider, task_id) WHERE task_id IS NOT NULL")
    db.execute("CREATE INDEX IF NOT EXISTS jobs_owner_state ON jobs(owner_id, state, next_at)")
    db.execute("""CREATE TABLE IF NOT EXISTS provider_asset_grants (
        owner_id TEXT NOT NULL REFERENCES users(id),
        provider TEXT NOT NULL CHECK(provider IN ('ark','toapis')),
        reference TEXT NOT NULL,
        PRIMARY KEY(owner_id, provider, reference)
    )""")


def upgrade_scenes(db):
    apply_schema(db, """
        CREATE TABLE IF NOT EXISTS scene_folders (
            id TEXT PRIMARY KEY,
            parent_id TEXT REFERENCES scene_folders(id),
            name TEXT NOT NULL,
            owner_id TEXT REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS scene_details (
            asset_id TEXT PRIMARY KEY REFERENCES scenes(asset_id),
            folder_id TEXT REFERENCES scene_folders(id),
            name TEXT,
            description TEXT NOT NULL DEFAULT '',
            revision INTEGER NOT NULL DEFAULT 0
        );
    """)
    if "owner_id" not in {column[1] for column in db.execute("PRAGMA table_info(scene_folders)")}:
        db.execute("ALTER TABLE scene_folders ADD COLUMN owner_id TEXT REFERENCES users(id)")
    db.execute("DROP INDEX IF EXISTS scene_folder_names")
    db.execute("""UPDATE scene_folders SET owner_id=(SELECT id FROM users WHERE is_super_admin=1 ORDER BY created_at,id LIMIT 1)
                  WHERE owner_id IS NULL""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS scene_folder_names_by_owner
                  ON scene_folders(COALESCE(owner_id,''), COALESCE(parent_id,''), name COLLATE NOCASE)""")


def upgrade_account_directory(db):
    db.execute("ALTER TABLE users ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
    db.execute("ALTER TABLE users ADD COLUMN last_login_at REAL")
    db.execute("""UPDATE users SET last_login_at=(SELECT max(created_at) FROM operations WHERE action='login' AND actor=users.id)
                  WHERE id IN (SELECT actor FROM operations WHERE action='login')""")
    db.execute("CREATE INDEX IF NOT EXISTS sessions_user_expiry ON sessions(user_id, expires_at)")
    db.execute("CREATE INDEX IF NOT EXISTS operations_account ON operations(target,id DESC)")


def upgrade_scene_directory(db):
    db.execute("ALTER TABLE scene_folders ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
    db.execute("ALTER TABLE scene_folders ADD COLUMN archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1))")
    db.execute("DROP INDEX scene_folder_names_by_owner")
    db.execute("""CREATE UNIQUE INDEX scene_folder_names_by_owner
                  ON scene_folders(COALESCE(owner_id,''), COALESCE(parent_id,''), name COLLATE NOCASE) WHERE archived=0""")
    db.execute("CREATE INDEX scene_details_folder ON scene_details(folder_id)")


def upgrade_pipeline(db):
    db.execute("ALTER TABLE assets ADD COLUMN sha256 TEXT")
    db.execute("""CREATE INDEX assets_owner_digest
                  ON assets(owner_id, kind, name, sha256) WHERE sha256 IS NOT NULL""")
    db.execute("ALTER TABLE jobs ADD COLUMN stage_started_at REAL")
    db.execute("ALTER TABLE jobs ADD COLUMN provider_completed_at REAL")
    db.execute("ALTER TABLE jobs ADD COLUMN last_checked_at REAL")
    db.execute("ALTER TABLE jobs ADD COLUMN provider_progress INTEGER")
    db.execute("ALTER TABLE jobs ADD COLUMN failure_code TEXT")
    db.execute("ALTER TABLE jobs ADD COLUMN query_resumed_at REAL")
    db.execute("ALTER TABLE jobs ADD COLUMN first_preparing_at REAL")
    db.execute("ALTER TABLE jobs ADD COLUMN submitted_at REAL")
    db.execute("""CREATE TABLE provider_submit_gates (
                   provider TEXT PRIMARY KEY, next_at REAL NOT NULL)""")
    db.execute("CREATE INDEX jobs_provider_schedule ON jobs(provider, state, next_at)")


def upgrade_integrated_release(db):
    # The output and worker branches both used version 7 with distinct schemas.
    templates = {column[1] for column in db.execute("PRAGMA table_info(templates)")}
    for field in ("resolution", "ratio"):
        if field not in templates:
            db.execute(f"ALTER TABLE templates ADD COLUMN {field} TEXT")
    if "stage_started_at" not in {column[1] for column in db.execute("PRAGMA table_info(jobs)")}:
        upgrade_pipeline(db)
    if "archived" not in {column[1] for column in db.execute("PRAGMA table_info(scene_folders)")}:
        upgrade_scene_directory(db)


def open_readonly(path):
    if not path.is_file():
        raise ValueError("找不到金颜数据库。")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def upgrade_image_jobs(db):
    db.execute("""CREATE TABLE image_jobs (
        id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, owner_id TEXT REFERENCES users(id),
        operation TEXT NOT NULL, spec TEXT NOT NULL, state TEXT NOT NULL, error TEXT, created_at REAL NOT NULL
    )""")
    db.execute("CREATE INDEX image_jobs_queue ON image_jobs(state,created_at)")
    db.execute("CREATE INDEX image_jobs_owner ON image_jobs(owner_id,created_at DESC)")


def upgrade_order_review(db):
    db.execute("ALTER TABLE point_orders ADD COLUMN reversed_at REAL")
    db.execute("ALTER TABLE point_orders ADD COLUMN reverse_evidence TEXT")
    db.execute("ALTER TABLE point_orders ADD COLUMN reversed_by TEXT REFERENCES users(id)")


def check_database(path):
    with closing(open_readonly(path)) as db:
        db.execute("BEGIN")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        result = db.execute("PRAGMA quick_check").fetchone()[0]
        violation = db.execute("PRAGMA foreign_key_check").fetchone()
        if result != "ok" or violation:
            raise ValueError("数据库完整性或外键检查未通过。")
        if version > SCHEMA_VERSION:
            raise ValueError("数据库版本高于此程序。")
        secret_table = db.execute("SELECT 1 FROM sqlite_schema WHERE name='service_secrets' AND type='table'").fetchone()
        encrypted = bool(secret_table and db.execute("SELECT 1 FROM service_secrets LIMIT 1").fetchone())
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "reference_preflights" in tables:
            encrypted |= bool(db.execute("SELECT 1 FROM reference_preflights WHERE input_ciphertext IS NOT NULL LIMIT 1").fetchone())
        if version == SCHEMA_VERSION and not {
            "users", "sessions", "jobs", "assets", "service_secrets", "operations", "points_ledger",
            "job_provider_costs", "provider_cost_revisions", "model_point_rates", "job_point_records",
            "point_packages", "point_orders", "job_review_closures", "provider_asset_grants", "scene_folders", "scene_details",
            "provider_submit_gates", "image_jobs", "video_previews", "worker_status", "hold_assignments", "reference_checks",
            "reference_preflights", "provider_rate_limits", "provider_incidents", "capacity_tracking", "background_queue_history",
            "queue_stage_histogram", "preview_warm_runs",
        } <= tables:
            raise ValueError("当前版本的数据库缺少必要的数据表。")
        if version == SCHEMA_VERSION and not {"revision", "last_login_at"} <= {
            column[1] for column in db.execute("PRAGMA table_info(users)")
        }:
            raise ValueError("当前版本的数据库缺少账号管理字段。")
        if version == SCHEMA_VERSION and not {"example_url", "resolution", "ratio"} <= {
            column[1] for column in db.execute("PRAGMA table_info(templates)")
        }:
            raise ValueError("当前版本的数据库缺少模板示例或成片参数字段。")
        if version == SCHEMA_VERSION and not {
            "stage_started_at", "archive_urls", "background_poll_until", "result_metadata", "state_revision", "submission_details",
        } <= {
            column[1] for column in db.execute("PRAGMA table_info(jobs)")
        }:
            raise ValueError("当前版本的数据库缺少任务阶段字段。")
        if version == SCHEMA_VERSION and not {"archived", "revision"} <= {
            column[1] for column in db.execute("PRAGMA table_info(scene_folders)")
        }:
            raise ValueError("当前版本的数据库缺少场景目录管理字段。")
        if version == SCHEMA_VERSION and not {"reversed_at", "reversed_by", "reverse_evidence"} <= {
            column[1] for column in db.execute("PRAGMA table_info(point_orders)")
        }:
            raise ValueError("当前版本的数据库缺少积分订单冲正字段。")
        if version == SCHEMA_VERSION and not {
            "queued_at", "accessed_at", "source_sha256", "source_stamp", "encoding_version", "artifact_stamp",
            "play_count", "last_played_at", "warm",
        } <= {
            column[1] for column in db.execute("PRAGMA table_info(video_previews)")
        }:
            raise ValueError("当前版本的数据库缺少兼容预览队列字段。")
        if version == SCHEMA_VERSION and not {"capacity_model", "capacity_resolution"} <= {
            column[1] for column in db.execute("PRAGMA table_xinfo(jobs)")
        }:
            raise ValueError("当前版本的数据库缺少容量样本字段。")
        counts = {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in
                  ("users", "jobs", "assets", "points_ledger", "job_point_records", "point_orders") if name in tables}
        return {"schema_version": version, "expected_version": SCHEMA_VERSION, "encrypted_credentials": encrypted,
                "status": "ok" if version == SCHEMA_VERSION else "upgrade_available", "counts": counts}


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reserve_directory(destination, size):
    disk = shutil.disk_usage(destination.parent)
    if disk.free < max(5 * 2**30, disk.total // 10) + size:
        raise ValueError("磁盘剩余空间不足，未创建备份或恢复目录。")
    destination.mkdir(mode=0o700, exist_ok=False)


def copy_private(source, destination):
    with source.open("rb") as incoming, os.fdopen(
        os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb",
    ) as outgoing:
        shutil.copyfileobj(incoming, outgoing)


def workspace_media(database):
    with closing(open_readonly(database)) as db:
        uploads = [("uploads", filename) for filename, in db.execute("SELECT filename FROM assets")]
        results = [("results", ident + ".mp4") for ident, in db.execute("SELECT id FROM jobs WHERE state='succeeded'")]
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='image_jobs'").fetchone():
            results.extend(("image-results", ident + ".jpg") for ident, in
                           db.execute("SELECT id FROM image_jobs WHERE state='succeeded'"))
    paths = []
    for folder, name in uploads + results:
        if not name or Path(name).name != name or "/" in name or "\\" in name or name in (".", ".."):
            raise ValueError("数据库包含无效的素材文件名。")
        paths.append(Path(folder, name))
    return sorted(set(paths))


def checked_media(root, paths):
    files = []
    for relative in paths:
        path = root / relative
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"缺少可恢复的素材或成片：{relative.as_posix()}")
        files.append(path)
    return files


def backup_database(source, destination, *, with_media=False):
    source, destination = source.resolve(), destination.resolve()
    db_path = source / DB_FILENAME
    if not db_path.is_file() or not destination.parent.is_dir():
        raise ValueError("数据库或备份目标的上级目录不存在。")
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("备份目录须独立于运行数据目录。")
    wal = source / (DB_FILENAME + "-wal")
    media_estimate = sum(path.stat().st_size for path in checked_media(source, workspace_media(db_path))) if with_media else 0
    reserve_directory(destination, db_path.stat().st_size + (wal.stat().st_size if wal.exists() else 0) + media_estimate)
    db_copy = destination / DB_FILENAME
    with closing(open_readonly(db_path)) as origin, closing(sqlite3.connect(db_copy)) as copy:
        origin.backup(copy)
    report = check_database(db_copy)
    key = source / KEY_FILENAME
    if report["encrypted_credentials"]:
        if not key.is_file():
            raise ValueError("数据库包含加密凭据，但未找到配置密钥。备份未完成。")
        copy_private(key, destination / KEY_FILENAME)
        check_configuration_key(db_copy, destination / KEY_FILENAME)
    files = {name: checksum(destination / name) for name in (DB_FILENAME, KEY_FILENAME) if (destination / name).is_file()}
    manifest = {"format": 1, "files": files, "database": report}
    if with_media:
        checked = checked_media(source, workspace_media(db_copy))
        disk = shutil.disk_usage(destination)
        if disk.free < max(5 * 2**30, disk.total // 10) + sum(path.stat().st_size for path in checked):
            raise ValueError("快照内新增了素材，剩余空间不足。")
        media = {}
        for path in checked:
            relative = path.relative_to(source)
            target = destination / relative
            target.parent.mkdir(mode=0o700, exist_ok=True)
            copy_private(path, target)
            digest = checksum(target)
            if digest != checksum(path):
                raise ValueError("备份时素材发生变化，请重新建立快照。")
            media[relative.as_posix()] = digest
        manifest["media"] = media
        report["media_files"] = len(media)
    pending_manifest = (destination / MANIFEST).with_suffix(".pending")
    pending_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    pending_manifest.replace(destination / MANIFEST)
    return report


def check_configuration_key(database, key_path):
    try:
        vault = Fernet(key_path.read_bytes())
        with closing(open_readonly(database)) as db:
            for ciphertext, in db.execute("SELECT ciphertext FROM service_secrets"):
                json.loads(vault.decrypt(ciphertext))
            if db.execute("SELECT 1 FROM sqlite_schema WHERE name='reference_preflights' AND type='table'").fetchone():
                for ciphertext, in db.execute("SELECT input_ciphertext FROM reference_preflights WHERE input_ciphertext IS NOT NULL"):
                    json.loads(vault.decrypt(ciphertext))
    except (InvalidToken, ValueError, TypeError) as error:
        raise ValueError("配置密钥无法解密快照中的凭据。") from error


def verify_backup(backup, *, with_media=False):
    backup = backup.resolve()
    manifest = json.loads((backup / MANIFEST).read_text(encoding="utf-8"))
    files = manifest.get("files", {})
    if manifest.get("format") != 1 or set(files) not in ({DB_FILENAME}, {DB_FILENAME, KEY_FILENAME}):
        raise ValueError("数据库备份清单无效。")
    for path in checked_media(backup, map(Path, files)):
        if checksum(path) != files[path.name]:
            raise ValueError("文件校验不符，未开始恢复。")
    report = check_database(backup / DB_FILENAME)
    if report["encrypted_credentials"] and KEY_FILENAME not in files:
        raise ValueError("备份缺少加密配置的密钥文件。")
    if report["encrypted_credentials"]:
        check_configuration_key(backup / DB_FILENAME, backup / KEY_FILENAME)
    if with_media:
        media = manifest.get("media")
        paths = workspace_media(backup / DB_FILENAME)
        if not isinstance(media, dict) or set(media) != {path.as_posix() for path in paths}:
            raise ValueError("备份缺少完整的素材和成片清单。")
        for path in checked_media(backup, paths):
            if checksum(path) != media[path.relative_to(backup).as_posix()]:
                raise ValueError("素材哈希校验失败，未开始恢复。")
        files = {**files, **media}
        report["media_files"] = len(media)
    return report, files


def restore_database(backup, destination, *, with_media=False):
    backup, destination = backup.resolve(), destination.resolve()
    report, files = verify_backup(backup, with_media=with_media)
    reserve_directory(destination, sum((backup / name).stat().st_size for name in files))
    for name in files:
        target = destination / name
        target.parent.mkdir(mode=0o700, exist_ok=True)
        copy_private(backup / name, target)
        if checksum(target) != files[name]:
            raise ValueError("恢复时备份文件发生变化，目标目录不可投入使用。")
    check_database(destination / DB_FILENAME)
    return report
