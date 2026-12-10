"""Owner-scoped direct-video checks executed outside the HTTP process."""
from hashlib import sha256
import json
import logging
import re
import sqlite3
import time
from uuid import uuid4

from cryptography.fernet import InvalidToken

from .background import elapsed_ms, measure_stage, record_stages, write_history
from .links import MEDIA_HOSTS, under
from .media import MediaError, VIDEO_LIMIT, model_video_constraints, probe_video, reserve_space
from .seedance import ArkError, public_https
from .toapis import VIDEO_UPLOAD_LIMIT, check_local_video
from .wallet import verified_remote


LOG = logging.getLogger(__name__)
TTL = 300
ACTIVE = ("queued", "running")


class PreflightFull(ValueError):
    pass


def supported(url):
    return bool(url and under(public_https(url).hostname.rstrip(".").lower(), MEDIA_HOSTS))


def verify_metadata(metadata, model, provider):
    model_video_constraints(metadata, model)
    if provider == "toapis":
        check_local_video(metadata.get("size", 0), metadata)


class ReferencePreflights:
    def __init__(self, store, fetch_source):
        self.store = store
        self.fetch_source = fetch_source
        self.root = store.root / "reference-preflights"

    @staticmethod
    def view(row):
        report = {"id": row["id"], "state": row["state"], "verified": row["state"] == "succeeded"}
        if row["metadata"]:
            report["metadata"] = json.loads(row["metadata"])
        if row["error"]:
            report["error"] = row["error"]
        return report

    def enqueue(self, owner, url, model, provider):
        if not supported(url):
            raise ValueError("当前来源不支持直链预检。")
        key = owner or ""
        digest = sha256(url.encode()).hexdigest()
        now = time.time()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if metadata := verified_remote(db, key, url):
                verify_metadata(metadata, model, provider)
                return {"verified": True, "state": "succeeded", "metadata": metadata}
            self.expire(db, now)
            row = db.execute("""SELECT * FROM reference_preflights WHERE owner=? AND url_hash=? AND model=? AND provider=?
                                AND state IN ('queued','running')""", (key, digest, model, provider)).fetchone()
            if row:
                return self.view(row)
            total, mine = db.execute("""SELECT count(*),sum(owner=?) FROM reference_preflights
                                         WHERE state IN ('queued','running')""", (key,)).fetchone()
            if total >= 32 or (mine or 0) >= 2:
                raise PreflightFull("预检队列已满，请等待已有检查完成。")
            ident = uuid4().hex
            ciphertext = self.store.control.vault().encrypt(json.dumps(url).encode())
            db.execute("""INSERT INTO reference_preflights(id,owner,url_hash,model,provider,input_ciphertext,state,
                          created_at,updated_at,expires_at) VALUES (?,?,?,?,?,?,'queued',?,?,?)""",
                       (ident, key, digest, model, provider, ciphertext, now, now, now + TTL))
            write_history(db, "preflight", now, queued=1)
            return {"id": ident, "state": "queued", "verified": False}

    def get(self, owner, ident):
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM reference_preflights WHERE id=? AND owner=?", (ident, owner or "")).fetchone()
        if not row:
            return None
        if row["expires_at"] <= time.time():
            return {"id": ident, "verified": False, "state": "failed", "error": "预检结果已过期，请重新检查。"}
        return self.view(row)

    @staticmethod
    def expire(db, now):
        rows = db.execute("""SELECT state,updated_at,expires_at FROM reference_preflights
                             WHERE expires_at<=? AND state IN ('queued','running')""", (now,)).fetchall()
        db.execute("""UPDATE reference_preflights SET state='failed',input_ciphertext=NULL,
                      updated_at=?,error='预检已过期，请重新检查。' WHERE expires_at<=?
                      AND state IN ('queued','running')""", (now, now))
        if rows:
            running = [elapsed_ms(row["updated_at"], row["expires_at"]) for row in rows if row["state"] == "running"]
            write_history(db, "preflight", now, timed_out=len(rows), run_ms=sum(running), run_samples=len(running))
        db.execute("DELETE FROM reference_preflights WHERE expires_at<?", (now - TTL,))
        db.execute("DELETE FROM reference_checks WHERE expires_at<=?", (now,))

    def recover(self):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.expire(db, time.time())
            db.execute("UPDATE reference_preflights SET state='queued' WHERE state='running'")
        if self.root.is_dir() and self.root.resolve() == self.root:
            for path in self.root.iterdir():
                if re.fullmatch(r"[a-f0-9]{32}\.part", path.name) and not path.is_symlink():
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        LOG.warning("Could not remove interrupted reference preflight %s", path.stem)

    def tick(self):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.expire(db, time.time())
            row = db.execute("SELECT * FROM reference_preflights WHERE state='queued' ORDER BY created_at,id LIMIT 1").fetchone()
            if not row:
                return False
            ident = row["id"]
            started = time.time()
            db.execute("UPDATE reference_preflights SET state='running',updated_at=? WHERE id=?", (started, ident))
            write_history(db, "preflight", started, started=1, wait_ms=elapsed_ms(row["created_at"], started))
            record_stages(db, "preflight", started, {"wait": elapsed_ms(row["created_at"], started)})
        path = self.root / (ident + ".part")
        metadata, error = None, "无法完成直链检查，请重新尝试或上传视频。"
        timed_out = False
        timings = {}
        try:
            url = json.loads(self.store.control.vault().decrypt(row["input_ciphertext"]))
            if not supported(url):
                raise MediaError("此直链来源已不受支持。")
            limit = VIDEO_UPLOAD_LIMIT if row["provider"] == "toapis" else VIDEO_LIMIT
            reserve_space(self.store.root, limit)
            self.root.mkdir(exist_ok=True)
            if self.root.resolve() != self.root or path.is_symlink():
                raise OSError("Unexpected preflight directory")
            with measure_stage(timings, "fetch"):
                self.fetch_source(url, path, limit=limit)
            with measure_stage(timings, "probe"):
                checked = probe_video(path)
                checked["size"] = path.stat().st_size
                verify_metadata(checked, row["model"], row["provider"])
            metadata, error = checked, None
        except (MediaError, ArkError) as issue:
            error = str(issue)
            timed_out = isinstance(issue, ArkError) and issue.incident == "timeout"
        except (OSError, InvalidToken, ValueError, TypeError) as issue:
            LOG.warning("Reference preflight failed id=%s error=%s", ident, type(issue).__name__)
        finally:
            if self.root.resolve() == self.root and not path.is_symlink():
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    LOG.warning("Could not remove reference preflight temporary file %s", ident)
        now = time.time()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if now >= row["expires_at"]:
                metadata, error = None, "预检已过期，请重新检查。"
                timed_out = True
            encoded = json.dumps(metadata) if metadata is not None else None
            updated = db.execute("""UPDATE reference_preflights SET state=?,input_ciphertext=NULL,updated_at=?,
                                    expires_at=?,metadata=?,error=? WHERE id=? AND state='running'""",
                                 ("succeeded" if encoded else "failed", now, now + TTL, encoded, error, ident)).rowcount
            record_stages(db, "preflight", now, timings)
            if updated:
                write_history(db, "preflight", now, succeeded=int(encoded is not None),
                              failed=int(encoded is None and not timed_out), timed_out=int(timed_out),
                              run_ms=elapsed_ms(started, min(now, row["expires_at"])), run_samples=1)
            if encoded and updated:
                db.execute("""INSERT INTO reference_checks VALUES (?,?,?,?)
                              ON CONFLICT(owner_id,url_hash) DO UPDATE SET metadata=excluded.metadata,expires_at=excluded.expires_at""",
                           (row["owner"], row["url_hash"], encoded, now + TTL))
        return True

    def run(self, stop):
        while not stop.is_set():
            try:
                if self.tick():
                    continue
            except sqlite3.Error:
                LOG.warning("Direct video preflight queue temporarily unavailable")
            stop.wait(2)
