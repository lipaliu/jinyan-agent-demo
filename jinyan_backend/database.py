"""SQLite schema evolution, diagnostics and verified online snapshots."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3


SCHEMA_VERSION = 2
DB_FILENAME = "jinyan.sqlite3"
KEY_FILENAME = "configuration.key"
MANIFEST = "database-backup.json"


def upgrade_wallet(db, schema):
    db.execute("BEGIN IMMEDIATE")
    if db.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
        return
    columns = {column[1] for column in db.execute("PRAGMA table_info(users)")}
    if "account_type" not in columns:
        db.execute("""ALTER TABLE users ADD COLUMN account_type TEXT NOT NULL DEFAULT 'internal'
                      CHECK(account_type IN ('internal','external'))""")
    if "is_super_admin" not in columns:
        db.execute("ALTER TABLE users ADD COLUMN is_super_admin INTEGER NOT NULL DEFAULT 0 CHECK(is_super_admin IN (0,1))")
        db.execute("""UPDATE users SET is_super_admin=1 WHERE id=(
                          SELECT id FROM users WHERE role='admin' ORDER BY enabled DESC,created_at,id LIMIT 1)""")
    for statement in schema.split(";"):
        if statement.strip():
            db.execute(statement)
    db.execute("""INSERT OR IGNORE INTO provider_cost_revisions(job_id,revision,amount_fen,evidence,actor_id,updated_at)
                  SELECT job_id,revision,amount_fen,evidence,actor_id,updated_at FROM job_provider_costs""")
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def open_readonly(path):
    if not path.is_file():
        raise ValueError("找不到金颜数据库。")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def check_database(path):
    with closing(open_readonly(path)) as db:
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


def backup_database(source, destination):
    db_path = source / DB_FILENAME
    if not db_path.is_file() or not destination.parent.is_dir():
        raise ValueError("数据库或备份目标的上级目录不存在。")
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("备份目录须独立于运行数据目录。")
    wal = source / (DB_FILENAME + "-wal")
    reserve_directory(destination, db_path.stat().st_size + (wal.stat().st_size if wal.exists() else 0))
    db_copy = destination / DB_FILENAME
    with closing(open_readonly(db_path)) as origin, closing(sqlite3.connect(db_copy)) as copy:
        origin.backup(copy)
    report = check_database(db_copy)
    key = source / KEY_FILENAME
    if report["encrypted_credentials"]:
        if not key.is_file():
            raise ValueError("数据库包含加密凭据，但未找到配置密钥。备份未完成。")
        copy_private(key, destination / KEY_FILENAME)
    files = {name: checksum(destination / name) for name in (DB_FILENAME, KEY_FILENAME) if (destination / name).is_file()}
    (destination / MANIFEST).write_text(json.dumps({"format": 1, "files": files, "database": report},
                                                   ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def restore_database(backup, destination):
    manifest = json.loads((backup / MANIFEST).read_text(encoding="utf-8"))
    files = manifest.get("files", {})
    if manifest.get("format") != 1 or set(files) not in ({DB_FILENAME}, {DB_FILENAME, KEY_FILENAME}):
        raise ValueError("数据库备份清单无效。")
    for name, expected in files.items():
        if checksum(backup / name) != expected:
            raise ValueError("文件校验不符，未开始恢复。")
    report = check_database(backup / DB_FILENAME)
    if report["encrypted_credentials"] and KEY_FILENAME not in files:
        raise ValueError("备份缺少加密配置的密钥文件。")
    reserve_directory(destination, sum((backup / name).stat().st_size for name in files))
    for name in files:
        copy_private(backup / name, destination / name)
    return check_database(destination / DB_FILENAME)

