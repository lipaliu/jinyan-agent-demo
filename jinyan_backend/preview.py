"""Build a browser-friendly derivative of an archived original."""
from collections import Counter
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
import logging
import math
import re
import sqlite3
import stat
import subprocess
import time
from pathlib import Path

from .background import elapsed_ms, write_history
from .media import MIB, MediaError, probe_video, reserve_space


LOG = logging.getLogger(__name__)
LIMIT = 40 * MIB
CACHE_FILE = re.compile(r"([a-f0-9]{32})\.(mp4|part)")
ENCODING_OPTIONS = (
    "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1",
    "-vf", "scale=w='min(iw,1280)':h='min(ih,1280)':force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p",
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-maxrate", "5M", "-bufsize", "10M",
    "-threads", "2", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-f", "mp4",
)
ENCODING_VERSION = "v1-" + sha256("\0".join(ENCODING_OPTIONS).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class CacheFile:
    path: Path
    ident: str
    extension: str
    size: int
    modified_at: float


class VideoPreviews:
    def __init__(self, store):
        self.store = store
        self.root = store.root / "video-previews"

    def path(self, job_id):
        return self.root / (job_id + ".mp4")

    @staticmethod
    def file_stamp(path):
        if path.parent.resolve() != path.parent:
            return None
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        return ":".join(str(value) for value in (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))

    def matching_artifact(self, ident, row):
        return bool(row["encoding_version"] == ENCODING_VERSION and row["source_sha256"] and row["artifact_stamp"]
                    and row["artifact_stamp"] == self.file_stamp(self.path(ident)))

    def current(self, ident, row):
        return bool(self.matching_artifact(ident, row) and row["source_stamp"]
                    and row["source_stamp"] == self.file_stamp(self.store.output(ident)))

    def ready_record(self, ident):
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM video_previews WHERE job_id=? AND state='ready'", (ident,)).fetchone()
        return row if row and self.current(ident, row) else None

    @staticmethod
    def etag(row):
        return sha256(":".join(row[key] for key in ("source_sha256", "encoding_version", "artifact_stamp")).encode()).hexdigest()

    def usage(self):
        settings = self.store.control.settings()
        quota, soft = self.cache_limits(settings)
        files = self.cache_files()
        with self.store.connection() as db:
            entries = self.attributions(db, files)
        usage = self.owner_usage(files, entries)
        return {"used_bytes": sum(item.size for item in files), "files": sum(item.extension == "mp4" for item in files),
                "quota_bytes": quota, "owner_soft_bytes": soft,
                "over_soft_accounts": sum(value > soft for owner, value in usage.items() if owner is not None)}

    @staticmethod
    def cache_limits(settings):
        quota = settings["preview_cache_mib"] * MIB
        return quota, min(quota, settings["preview_owner_soft_mib"] * MIB)

    @staticmethod
    def attributions(db, files):
        if not files:
            return {}
        return {row["job_id"]: row for row in db.execute("""
            SELECT p.job_id,p.accessed_at,j.owner_id FROM video_previews p JOIN jobs j ON j.id=p.job_id
            WHERE p.state IN ('ready','running')
            """)}

    @staticmethod
    def owner_usage(files, entries):
        usage = Counter()
        for item in files:
            if item.ident in entries:
                usage[entries[item.ident]["owner_id"]] += item.size
        return usage

    def cache_files(self):
        if self.root.resolve() != self.root:
            raise MediaError("兼容预览缓存目录不可用。")
        if not self.root.exists():
            return []
        files = []
        for path in self.root.iterdir():
            match = CACHE_FILE.fullmatch(path.name)
            if not match:
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                files.append(CacheFile(path, match[1], match[2], info.st_size, info.st_mtime))
        return files

    def touch(self, ident):
        now = time.time()
        with self.store.connection() as db:
            db.execute("""UPDATE video_previews SET accessed_at=? WHERE job_id=? AND state='ready'
                          AND COALESCE(accessed_at,0)<?""", (now, ident, now - 15))

    def trim(self, quota, *, reserve=0, keep=None, owner=None, soft=None):
        files = self.cache_files()
        used = sum(item.size for item in files)
        if used + reserve <= quota:
            return used
        with self.store.connection() as db:
            entries = self.attributions(db, files)
            usage = self.owner_usage(files, entries)
            usage[owner] += reserve
            reclaimed = set()

            def evict(item):
                nonlocal used
                reclaimed.add(item.path)
                try:
                    item.path.unlink(missing_ok=True)
                except OSError:
                    return
                used -= item.size
                if item.ident in entries:
                    usage[entries[item.ident]["owner_id"]] -= item.size
                if item.extension == "mp4":
                    db.execute("""UPDATE video_previews SET state='evicted',updated_at=?,accessed_at=NULL,error=NULL
                                  WHERE job_id=? AND state='ready'""", (time.time(), item.ident))

            def age(item):
                entry = entries.get(item.ident)
                return (entry["accessed_at"] if entry else None) or item.modified_at, item.path.name

            ordered = sorted((item for item in files if item.path != keep), key=age)
            stale = (item for item in ordered if item.extension == "part" or item.ident not in entries)
            over_soft = (item for item in ordered if soft is not None and item.ident in entries
                         and usage[entries[item.ident]["owner_id"]] > soft)
            for candidates in (stale, over_soft, ordered):
                for item in candidates:
                    if used + reserve <= quota:
                        return used
                    if item.path not in reclaimed:
                        evict(item)
            return used

    def recover(self):
        with self.store.connection() as db:
            db.execute("UPDATE video_previews SET state='queued' WHERE state='running'")
        quota, soft = self.cache_limits(self.store.control.settings())
        self.trim(quota, soft=soft)

    def request(self, job, *, enqueue=False, force=False):
        ident = job["id"]
        media = json.loads(job.get("result_metadata") or "{}")
        if not force and media.get("codec") == "h264" and max(media.get("width", 0), media.get("height", 0)) <= 1280:
            return dict(state="ready", url=f"/api/jobs/{ident}/video")
        with self.store.connection() as db:
            if enqueue:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM video_previews WHERE job_id=?", (ident,)).fetchone()
            if row and row["state"] == "ready" and self.current(ident, row):
                return dict(state="ready", url=f"/api/jobs/{ident}/preview/video")
            if row and row["state"] == "ready":
                row = None
            if enqueue and (not row or row["state"] in ("failed", "evicted")):
                if db.execute("SELECT count(*) FROM video_previews WHERE state IN ('queued','running')").fetchone()[0] >= 24:
                    raise MediaError("预览队列已满，请稍后重试。")
                now = time.time()
                db.execute("""INSERT INTO video_previews(job_id,state,updated_at,queued_at,error) VALUES (?,'queued',?,?,NULL)
                              ON CONFLICT(job_id) DO UPDATE SET state='queued',updated_at=excluded.updated_at,
                              queued_at=excluded.queued_at,error=NULL,accessed_at=NULL""", (ident, now, now))
                write_history(db, "preview", now, queued=1)
                return dict(state="queued")
            if row and row["state"] != "evicted":
                return {key: row[key] for key in ("state", "error")}
            return dict(state="needed")

    def tick(self):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT p.*,j.owner_id FROM video_previews p JOIN jobs j ON j.id=p.job_id
                                WHERE p.state='queued' ORDER BY p.queued_at,p.job_id LIMIT 1""").fetchone()
            if not row:
                return False
            ident = row["job_id"]
            owner = row["owner_id"]
            started = time.time()
            db.execute("UPDATE video_previews SET state='running',updated_at=? WHERE job_id=?", (started, ident))
            write_history(db, "preview", started, started=1, wait_ms=elapsed_ms(row["queued_at"] or row["updated_at"], started))
        output = self.path(ident)
        temporary = output.with_suffix(".part")
        original = self.store.output(ident)
        state, error = "failed", "兼容预览暂时无法生成。可下载原视频。"
        timed_out = False
        binding = (None, None, None, None)
        try:
            source_stamp = self.file_stamp(original)
            if source_stamp is None:
                raise MediaError("归档原片暂时不可用。")
            with original.open("rb") as stream:
                fingerprint = file_digest(stream, "sha256").hexdigest()
            if source_stamp != self.file_stamp(original):
                raise MediaError("归档原片正在更新，请重新生成兼容预览。")
            if fingerprint == row["source_sha256"] and self.matching_artifact(ident, row):
                binding = (fingerprint, source_stamp, ENCODING_VERSION, row["artifact_stamp"])
                state, error = "ready", None
                return True
            expected = probe_video(original)
            # Allow the video rate limit, audio and muxing overhead for this duration.
            budget = min(LIMIT, math.ceil(min(60, expected["duration"]) * 687_500) + 3 * MIB)
            reserve_space(self.store.root, budget)
            quota, soft = self.cache_limits(self.store.control.settings())
            if self.trim(quota, reserve=budget, owner=owner, soft=soft) + budget > quota:
                raise MediaError("预览缓存空间暂时不足，请稍后重试或下载原片。")
            self.root.mkdir(exist_ok=True)
            if temporary.is_symlink() or output.is_symlink():
                raise MediaError("兼容预览缓存目录不可用。")
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(original), *ENCODING_OPTIONS,
                "-fs", str(budget - MIB), str(temporary),
            ], timeout=90, check=True, capture_output=True)
            actual = probe_video(temporary)
            if (temporary.stat().st_size > budget or actual["codec"] != "h264"
                    or abs(actual["video_duration"] - expected["video_duration"]) > 0.5):
                raise MediaError(error)
            current_quota, current_soft = self.cache_limits(self.store.control.settings())
            if current_quota < quota and self.trim(current_quota, keep=temporary, soft=current_soft) > current_quota:
                raise MediaError("预览缓存空间暂时不足，请稍后重试或下载原片。")
            if source_stamp != self.file_stamp(original):
                raise MediaError("归档原片正在更新，请重新生成兼容预览。")
            temporary.replace(output)
            binding = (fingerprint, source_stamp, ENCODING_VERSION, self.file_stamp(output))
            state, error = "ready", None
        except (OSError, MediaError, subprocess.SubprocessError) as issue:
            LOG.warning("Video preview failed job=%s error=%s", ident, type(issue).__name__)
            timed_out = isinstance(issue, subprocess.TimeoutExpired)
            if isinstance(issue, MediaError):
                error = str(issue)
        finally:
            if self.root.resolve() == self.root and not temporary.is_symlink():
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    LOG.warning("Could not remove temporary video preview job=%s", ident)
            with self.store.connection() as db:
                now = time.time()
                db.execute("""UPDATE video_previews SET state=?,updated_at=?,error=?,accessed_at=?,
                              source_sha256=COALESCE(?,source_sha256),source_stamp=COALESCE(?,source_stamp),
                              encoding_version=COALESCE(?,encoding_version),artifact_stamp=COALESCE(?,artifact_stamp)
                              WHERE job_id=?""", (state, now, error, now if state == "ready" else None, *binding, ident))
                write_history(db, "preview", now, succeeded=int(state == "ready"),
                              failed=int(state == "failed" and not timed_out), timed_out=int(timed_out),
                              run_ms=elapsed_ms(started, now), run_samples=1)
        return True

    def run(self, stop):
        next_trim = 0
        while not stop.is_set():
            try:
                if time.monotonic() >= next_trim:
                    next_trim = time.monotonic() + 15
                    quota, soft = self.cache_limits(self.store.control.settings())
                    self.trim(quota, soft=soft)
                if self.tick():
                    continue
            except (sqlite3.Error, OSError, MediaError):
                LOG.warning("Video preview queue temporarily unavailable")
            stop.wait(2)
