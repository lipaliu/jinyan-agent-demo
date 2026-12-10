"""Persistent users, runtime settings and operational records for JinYan."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet
from werkzeug.security import check_password_hash, generate_password_hash

from .database import apply_schema
from .seedance import MODELS


DEFAULTS = {
    "models": list(MODELS), "default_model": "seedance-2.5", "default_duration": 10,
    "default_audio": False, "prompt": "", "poll_seconds": 5, "retry_limit": 8,
    "provider_wait_minutes": 0, "max_active": 4, "max_active_per_user": 2,
    "max_queued_per_user": 12, "tos_expires": 86400, "paused": False, "links_enabled": False,
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE UNIQUE, password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'user')), enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS login_limits (
    username TEXT PRIMARY KEY, window_start REAL NOT NULL, attempts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS runtime_settings (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS service_secrets (
    service TEXT PRIMARY KEY, ciphertext BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, brief TEXT NOT NULL, model TEXT NOT NULL,
    duration INTEGER NOT NULL, audio INTEGER NOT NULL, enabled INTEGER NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS notices (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, published INTEGER NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, message TEXT NOT NULL, job_id TEXT, request_id TEXT,
    reply TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'open', updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS portraits (
    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, label TEXT NOT NULL, asset_id TEXT NOT NULL,
    UNIQUE(owner_id, asset_id)
);
CREATE TABLE IF NOT EXISTS operations (
    id INTEGER PRIMARY KEY, created_at REAL NOT NULL, actor TEXT, action TEXT NOT NULL, target TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS operations_lookup ON operations(action, target);
"""


class SettingsConflict(ValueError):
    pass


def migrate(db):
    apply_schema(db, SCHEMA)
    for table, name, field_type in (
        ("jobs", "owner_id", "TEXT"), ("jobs", "config", "TEXT"),
        ("jobs", "provider_usage", "TEXT"), ("jobs", "provider_started_at", "REAL"),
        ("assets", "owner_id", "TEXT"), ("scenes", "shared", "INTEGER NOT NULL DEFAULT 0"),
    ):
        columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        if name not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {field_type}")
    db.execute("CREATE INDEX IF NOT EXISTS jobs_owner_history ON jobs(owner_id, created_at DESC, id DESC)")
    db.execute("INSERT OR IGNORE INTO runtime_settings VALUES (1, 1, '{}')")


def record_operation(db, actor, action, target, detail):
    db.execute("INSERT INTO operations(created_at,actor,action,target,detail) VALUES (?,?,?,?,?)",
               (time.time(), actor, action, target, detail))


def safe_user(row):
    return {key: row[key] for key in ("id", "username", "role", "enabled", "created_at", "account_type", "is_super_admin")}


def check_username(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", value):
        raise ValueError("账号名须为 3–32 位字母、数字、点、下划线或连字符。")
    return value


def password_hash(value):
    if not isinstance(value, str) or not 10 <= len(value) <= 128:
        raise ValueError("密码长度须为 10–128 个字符。")
    return generate_password_hash(value)


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Control:
    def __init__(self, store):
        self.store = store

    def bootstrap(self, username, password):
        user = (uuid4().hex, check_username(username), password_hash(password), time.time())
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise ValueError("已有管理员，请登录管理端新增账号。")
            db.execute("INSERT INTO users(id,username,password_hash,role,created_at,is_super_admin) VALUES (?,?,?,'admin',?,1)", user)
            db.execute("UPDATE jobs SET owner_id=? WHERE owner_id IS NULL", (user[0],))
            db.execute("UPDATE assets SET owner_id=? WHERE owner_id IS NULL", (user[0],))
            db.execute("UPDATE scene_folders SET owner_id=? WHERE owner_id IS NULL", (user[0],))

    def recover_admin(self, username, password):
        encoded = password_hash(password)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM users WHERE username=? AND role='admin'", (check_username(username),)).fetchone()
            if not row:
                raise ValueError("找不到该管理员账号。")
            db.execute("UPDATE users SET password_hash=?, enabled=1 WHERE id=?", (encoded, row["id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))

    def create_user(self, username, password, role, *, account_type="internal"):
        if role not in ("super_admin", "admin", "user") or account_type not in ("internal", "external"):
            raise ValueError("请选择有效的账号角色。")
        ident = uuid4().hex
        try:
            with self.store.connection() as db:
                db.execute(
                    """INSERT INTO users(id,username,password_hash,role,enabled,created_at,account_type,is_super_admin)
                       VALUES (?,?,?,?,1,?,?,?)""",
                    (ident, check_username(username), password_hash(password),
                     "admin" if role == "super_admin" else role, time.time(), account_type, role == "super_admin"),
                )
                return safe_user(db.execute("SELECT * FROM users WHERE id=?", (ident,)).fetchone())
        except sqlite3.IntegrityError:
            raise SettingsConflict("该账号名已存在。") from None

    def set_user(self, ident, *, role, enabled, password=None, account_type=None, privileged=True):
        if role not in ("super_admin", "admin", "user") or type(enabled) is not bool:
            raise ValueError("角色或启用状态无效。")
        if account_type is not None and account_type not in ("internal", "external"):
            raise ValueError("账号计费类型无效。")
        encoded = password_hash(password) if password is not None else None
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM users WHERE id=?", (ident,)).fetchone()
            if not row:
                return None
            if not privileged and (role != "user" or row["role"] != "user" or account_type not in (None, row["account_type"])):
                raise PermissionError("仅超级管理员可修改管理员或账号计费类型。")
            super_admin = role == "super_admin"
            role = "admin" if super_admin else role
            if row["is_super_admin"] and row["enabled"] and (not super_admin or not enabled):
                count = db.execute("SELECT count(*) FROM users WHERE is_super_admin=1 AND enabled=1").fetchone()[0]
                if count == 1:
                    raise SettingsConflict("至少保留一个已启用的超级管理员。")
            db.execute("""UPDATE users SET role=?,enabled=?,password_hash=COALESCE(?,password_hash),
                          account_type=COALESCE(?,account_type),is_super_admin=? WHERE id=?""",
                       (role, enabled, encoded, account_type, super_admin, ident))
            if encoded is not None or not enabled or row["role"] != role or row["is_super_admin"] != super_admin:
                db.execute("DELETE FROM sessions WHERE user_id=?", (ident,))
            return safe_user(db.execute("SELECT * FROM users WHERE id=?", (ident,)).fetchone())

    def login(self, name, password):
        name = check_username(name)
        if not isinstance(password, str) or not 1 <= len(password) <= 128:
            return None
        now = time.time()
        token = secrets.token_urlsafe(32)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_limits WHERE window_start<?", (now - 600,))
            db.execute("INSERT INTO login_limits VALUES (?,?,1) ON CONFLICT(username) DO UPDATE SET attempts=attempts+1",
                       (name.lower(), now))
            entry = db.execute("SELECT attempts FROM login_limits WHERE username=?", (name.lower(),)).fetchone()
            if entry["attempts"] > 8:
                return False
            row = db.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
        if not row or not row["enabled"] or not check_password_hash(row["password_hash"], password):
            return None
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
            if not current or not current["enabled"] or current["password_hash"] != row["password_hash"]:
                return None
            db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
            db.execute("DELETE FROM login_limits WHERE username=?", (name.lower(),))
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (token_hash(token), row["id"], now + 43200))
            return safe_user(current), token

    def session(self, token):
        if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            return None
        with self.store.connection() as db:
            row = db.execute(
                "SELECT users.* FROM sessions JOIN users ON users.id=sessions.user_id "
                "WHERE token_hash=? AND expires_at>? AND enabled=1", (token_hash(token), time.time()),
            ).fetchone()
        return safe_user(row) if row else None

    def logout(self, token):
        if token:
            with self.store.connection() as db:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))

    def change_password(self, ident, token, previous, replacement):
        if not isinstance(previous, str) or not 1 <= len(previous) <= 128:
            raise ValueError("请输入当前密码。")
        with self.store.connection() as db:
            row = db.execute("SELECT password_hash FROM users WHERE id=? AND enabled=1", (ident,)).fetchone()
        if not row or not check_password_hash(row["password_hash"], previous):
            raise ValueError("当前密码不正确。")
        encoded = password_hash(replacement)
        with self.store.connection() as db:
            result = db.execute("UPDATE users SET password_hash=? WHERE id=? AND enabled=1 AND password_hash=?",
                                (encoded, ident, row["password_hash"]))
            if not result.rowcount:
                raise SettingsConflict("密码已变化，请重新登录。")
            db.execute("DELETE FROM sessions WHERE user_id=? AND token_hash!=?", (ident, token_hash(token)))

    def settings(self):
        with self.store.connection() as db:
            row = db.execute("SELECT revision,value FROM runtime_settings WHERE id=1").fetchone()
        return {**DEFAULTS, **json.loads(row["value"]), "revision": row["revision"]}

    def save_settings(self, body):
        current = self.settings()
        revision = body.get("revision")
        if type(revision) is not int or current["revision"] != revision:
            raise SettingsConflict("配置已变化，请刷新后再保存。")
        values = {key: body.get(key, current[key]) for key in DEFAULTS}
        models = values["models"]
        if (not isinstance(models, list) or not models or any(not isinstance(m, str) or m not in MODELS for m in models)
                or len(models) != len(set(models)) or values["default_model"] not in models):
            raise ValueError("模型目录或默认模型无效。")
        for key in ("default_audio", "paused", "links_enabled"):
            if type(values[key]) is not bool:
                raise ValueError("开关配置无效。")
        for key, low, high in (
            ("poll_seconds", 3, 120), ("retry_limit", 1, 12), ("provider_wait_minutes", 0, 1440),
            ("max_active", 1, 40), ("max_active_per_user", 1, 40), ("max_queued_per_user", 1, 200),
            ("tos_expires", 3600, 604800),
        ):
            value = values[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} 超出允许范围 {low}–{high}。")
        if values["max_active_per_user"] > values["max_active"]:
            raise ValueError("单账号并发不能超过全站并发。")
        if type(values["default_duration"]) is not int or values["default_duration"] not in (5, 10, 15):
            raise ValueError("默认时长请选择 5、10、15 秒。")
        if not isinstance(values["prompt"], str) or len(values["prompt"]) > 3000:
            raise ValueError("默认提示词最多 3000 字。")
        with self.store.connection() as db:
            updated = db.execute(
                "UPDATE runtime_settings SET value=?, revision=revision+1 WHERE id=1 AND revision=?",
                (json.dumps(values, ensure_ascii=False), revision),
            ).rowcount
        if not updated:
            raise SettingsConflict("配置已变化，请刷新后再保存。")
        return {**values, "revision": revision + 1}

    def vault(self):
        path = self.store.root / "configuration.key"
        # Never regenerate a missing key for a database containing encrypted credentials.
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            with self.store.connection() as db:
                if db.execute("SELECT 1 FROM service_secrets LIMIT 1").fetchone():
                    raise ValueError("配置加密密钥文件缺失，请恢复备份。") from None
            try:
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as key:
                    key.write(Fernet.generate_key())
            except FileExistsError:
                pass
            raw = path.read_bytes()
        return Fernet(raw)

    def secret(self, service):
        with self.store.connection() as db:
            row = db.execute("SELECT ciphertext FROM service_secrets WHERE service=?", (service,)).fetchone()
        return json.loads(self.vault().decrypt(row["ciphertext"])) if row else None

    def has_secret(self, service):
        with self.store.connection() as db:
            return db.execute("SELECT 1 FROM service_secrets WHERE service=?", (service,)).fetchone() is not None

    def save_secret(self, service, value):
        ciphertext = self.vault().encrypt(json.dumps(value).encode("utf-8"))
        with self.store.connection() as db:
            db.execute("INSERT INTO service_secrets VALUES (?,?) ON CONFLICT(service) DO UPDATE SET ciphertext=excluded.ciphertext",
                       (service, ciphertext))

    def log(self, actor, action, target="", detail=""):
        with self.store.connection() as db:
            record_operation(db, actor, action, target, detail)
            db.execute("DELETE FROM operations WHERE id <= (SELECT max(id)-10000 FROM operations)")
