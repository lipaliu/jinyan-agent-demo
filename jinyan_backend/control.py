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
from .capacity import validate_limits, validate_spec_limits
from .background import DEFAULT_QUEUE_ALERTS
from .seedance import MODELS
from .video_options import DEFAULT_RATIO, DEFAULT_RESOLUTION, read_output_options


DEFAULTS = {
    "models": list(MODELS), "default_model": "seedance-2.5", "default_duration": 10,
    "default_resolution": DEFAULT_RESOLUTION, "default_ratio": DEFAULT_RATIO,
    "default_audio": False, "prompt": "", "poll_seconds": 5, "retry_limit": 8,
    "provider_wait_minutes": 0, "max_active": 4, "max_active_per_user": 2,
    "max_white_active": 1, "submit_interval_seconds": 1, "toapis_unlimited_inflight": False,
    "max_queued_per_user": 12, "tos_expires": 86400, "paused": False, "links_enabled": False,
    "preview_cache_mib": 1024, "preview_owner_soft_mib": 256, "provider_limits": {}, "spec_slot_limits": {},
    "preview_warm_enabled": False, "preview_warm_hour_utc": 18, "preview_warm_window_hours": 3,
    **DEFAULT_QUEUE_ALERTS,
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
    db.execute("DELETE FROM operations WHERE id <= (SELECT max(id)-10000 FROM operations)")


def safe_user(row):
    return {key: row[key] for key in ("id", "username", "role", "enabled", "created_at", "account_type", "is_super_admin")}


def account_entry(row):
    return {**safe_user(row), "revision": row["revision"], "last_login_at": row["last_login_at"]}


def active_operator(db, actor):
    row = db.execute("SELECT role,enabled,is_super_admin FROM users WHERE id=?", (actor,)).fetchone()
    if not row or not row["enabled"] or row["role"] != "admin":
        raise PermissionError("当前账号的管理权限已变更。")
    return bool(row["is_super_admin"])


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
            db.execute("UPDATE users SET password_hash=?, enabled=1, revision=revision+1 WHERE id=?", (encoded, row["id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))

    def browse_users(self, *, query, role, account_type, enabled, offset, limit):
        clauses = []
        params = []
        if query:
            clauses.append("(instr(lower(username),lower(?))>0 OR id=?)")
            params.extend((query, query))
        if role:
            clauses.append({
                "user": "role='user'", "admin": "role='admin' AND is_super_admin=0",
                "super_admin": "is_super_admin=1",
            }[role])
        if account_type:
            clauses.append("account_type=?")
            params.append(account_type)
        if enabled is not None:
            clauses.append("enabled=?")
            params.append(enabled)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.store.connection() as db:
            db.execute("BEGIN")
            summary = dict(db.execute("""SELECT count(*) AS total, COALESCE(sum(enabled),0) AS enabled,
                         count(*) FILTER (WHERE role='admin') AS admins,
                         count(*) FILTER (WHERE account_type='external') AS external FROM users""").fetchone())
            total = db.execute("SELECT count(*) FROM users" + where, params).fetchone()[0] if clauses else summary["total"]
            members = db.execute("SELECT * FROM users" + where + " ORDER BY username,id LIMIT ? OFFSET ?",
                                 (*params, limit, offset))
            return {"items": [account_entry(row) for row in members], "total": total, "summary": summary}

    def account_details(self, ident):
        with self.store.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM users WHERE id=?", (ident,)).fetchone()
            if not row:
                return None
            usage = db.execute("""SELECT count(*) AS tasks, count(*) FILTER (WHERE state='succeeded') AS completed
                                  FROM jobs WHERE owner_id=?""", (ident,)).fetchone()
            sessions = db.execute("SELECT count(*) FROM sessions WHERE user_id=? AND expires_at>?", (ident, time.time())).fetchone()[0]
            return {**account_entry(row), "usage": dict(usage), "sessions": sessions}

    def revoke_user_sessions(self, ident, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            privileged = active_operator(db, actor)
            target = db.execute("SELECT role FROM users WHERE id=?", (ident,)).fetchone()
            if target is None:
                return None
            if ident == actor or target["role"] == "admin" and not privileged:
                raise PermissionError("不可在此撤销当前账号或上级管理员的会话。")
            changed = db.execute("DELETE FROM sessions WHERE user_id=? AND expires_at>?", (ident, time.time())).rowcount
            record_operation(db, actor, "user_sessions_revoke", ident, json.dumps({"sessions": changed}))
            return changed

    def create_user(self, username, password, role, *, account_type="internal", actor=None):
        if role not in ("super_admin", "admin", "user") or account_type not in ("internal", "external"):
            raise ValueError("请选择有效的账号角色。")
        ident = uuid4().hex
        username = check_username(username)
        encoded = password_hash(password)
        try:
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if actor and not active_operator(db, actor) and (role != "user" or account_type != "internal"):
                    raise PermissionError("需要超级管理员权限。")
                db.execute(
                    """INSERT INTO users(id,username,password_hash,role,enabled,created_at,account_type,is_super_admin)
                       VALUES (?,?,?,?,1,?,?,?)""",
                    (ident, username, encoded,
                     "admin" if role == "super_admin" else role, time.time(), account_type, role == "super_admin"),
                )
                if actor:
                    record_operation(db, actor, "user_create", ident,
                                     json.dumps({"role": role, "account_type": account_type}))
                return account_entry(db.execute("SELECT * FROM users WHERE id=?", (ident,)).fetchone())
        except sqlite3.IntegrityError:
            raise SettingsConflict("该账号名已存在。") from None

    def set_user(self, ident, *, role, enabled, password=None, account_type=None, privileged=True, revision=None, actor=None):
        if role not in ("super_admin", "admin", "user") or type(enabled) is not bool:
            raise ValueError("角色或启用状态无效。")
        if account_type is not None and account_type not in ("internal", "external"):
            raise ValueError("账号计费类型无效。")
        encoded = password_hash(password) if password is not None else None
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if actor:
                privileged = active_operator(db, actor)
            row = db.execute("SELECT * FROM users WHERE id=?", (ident,)).fetchone()
            if not row:
                return None
            if not privileged and (role != "user" or row["role"] != "user" or account_type not in (None, row["account_type"])):
                raise PermissionError("仅超级管理员可修改管理员或账号计费类型。")
            if revision is not None and revision != row["revision"]:
                raise SettingsConflict("账号刚被其他管理员修改，请重新打开后再保存。")
            super_admin = role == "super_admin"
            role = "admin" if super_admin else role
            if row["is_super_admin"] and row["enabled"] and (not super_admin or not enabled):
                count = db.execute("SELECT count(*) FROM users WHERE is_super_admin=1 AND enabled=1").fetchone()[0]
                if count == 1:
                    raise SettingsConflict("至少保留一个已启用的超级管理员。")
            if actor == ident:
                raise PermissionError("当前账号请在「账户与安全」修改密码。")
            account_type = account_type or row["account_type"]
            changes = {key: value for key, value in {"role": role, "enabled": enabled, "account_type": account_type,
                       "is_super_admin": super_admin}.items() if row[key] != value}
            if not changes and encoded is None:
                return account_entry(row)
            db.execute("""UPDATE users SET role=?,enabled=?,password_hash=COALESCE(?,password_hash),
                          account_type=?,is_super_admin=?,revision=revision+1 WHERE id=?""",
                       (role, enabled, encoded, account_type, super_admin, ident))
            if encoded is not None or changes.keys() & {"enabled", "role", "is_super_admin"}:
                db.execute("DELETE FROM sessions WHERE user_id=?", (ident,))
            if encoded is not None:
                db.execute("DELETE FROM login_limits WHERE username=?", (row["username"].lower(),))
                changes["password_reset"] = True
            if actor:
                record_operation(db, actor, "user_update", ident, json.dumps(changes))
            return account_entry(db.execute("SELECT * FROM users WHERE id=?", (ident,)).fetchone())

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
            db.execute("UPDATE users SET last_login_at=max(COALESCE(last_login_at,0),?) WHERE id=?", (now, row["id"]))
            record_operation(db, row["id"], "login", "", "")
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
            result = db.execute("UPDATE users SET password_hash=?, revision=revision+1 WHERE id=? AND enabled=1 AND password_hash=?",
                                (encoded, ident, row["password_hash"]))
            if not result.rowcount:
                raise SettingsConflict("密码已变化，请重新登录。")
            db.execute("DELETE FROM sessions WHERE user_id=? AND token_hash!=?", (ident, token_hash(token)))

    def settings(self):
        with self.store.connection() as db:
            row = db.execute("SELECT revision,value FROM runtime_settings WHERE id=1").fetchone()
        return {**DEFAULTS, **json.loads(row["value"]), "revision": row["revision"]}

    def save_settings(self, body, *, audit=None, recheck=None):
        current = self.settings()
        revision = body.get("revision")
        if type(revision) is not int or current["revision"] != revision:
            raise SettingsConflict("配置已变化，请刷新后再保存。")
        values = {key: body.get(key, current[key]) for key in DEFAULTS}
        models = values["models"]
        if (not isinstance(models, list) or not models or any(not isinstance(m, str) or m not in MODELS for m in models)
                or len(models) != len(set(models)) or values["default_model"] not in models):
            raise ValueError("模型目录或默认模型无效。")
        for key in ("default_audio", "paused", "links_enabled", "preview_warm_enabled", "toapis_unlimited_inflight"):
            if type(values[key]) is not bool:
                raise ValueError("开关配置无效。")
        for key, low, high in (
            ("poll_seconds", 3, 120), ("retry_limit", 1, 12), ("provider_wait_minutes", 0, 1440),
            ("max_active", 1, 40), ("max_active_per_user", 1, 40), ("max_white_active", 1, 12),
            ("submit_interval_seconds", 1, 60), ("max_queued_per_user", 1, 200),
            ("tos_expires", 3600, 604800), ("preview_cache_mib", 40, 32768),
            ("preview_owner_soft_mib", 1, 32768),
            ("preview_warm_hour_utc", 0, 23), ("preview_warm_window_hours", 1, 6),
            ("preflight_queue_count", 1, 32), ("preview_queue_count", 1, 24),
            ("preflight_queue_seconds", 5, 3600), ("preview_queue_seconds", 5, 3600),
            ("preflight_running_seconds", 5, 3600), ("preview_running_seconds", 5, 3600),
        ):
            value = values[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} 超出允许范围 {low}–{high}。")
        if values["max_active_per_user"] > values["max_active"]:
            raise ValueError("单账号并发不能超过全站并发。")
        validate_limits(values["provider_limits"])
        validate_spec_limits(values["spec_slot_limits"])
        read_output_options({name: values["default_" + name] for name in ("model", "duration", "resolution", "ratio")})
        if not isinstance(values["prompt"], str) or len(values["prompt"]) > 3000:
            raise ValueError("默认提示词最多 3000 字。")
        with self.store.connection() as db:
            if recheck:
                db.execute("BEGIN IMMEDIATE")
                recheck(db)
            updated = db.execute(
                "UPDATE runtime_settings SET value=?, revision=revision+1 WHERE id=1 AND revision=?",
                (json.dumps(values, ensure_ascii=False), revision),
            ).rowcount
            if updated and audit:
                record_operation(db, *audit)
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
                if (db.execute("SELECT 1 FROM service_secrets LIMIT 1").fetchone()
                        or db.execute("SELECT 1 FROM reference_preflights WHERE input_ciphertext IS NOT NULL LIMIT 1").fetchone()):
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
