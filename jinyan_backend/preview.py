"""Build a browser-friendly derivative of an archived original."""
import json
import logging
import sqlite3
import subprocess
import time

from .media import MIB, MediaError, probe_video, reserve_space


LOG = logging.getLogger(__name__)
LIMIT = 40 * MIB


class VideoPreviews:
    def __init__(self, store):
        self.store = store
        self.root = store.root / "video-previews"

    def path(self, job_id):
        return self.root / (job_id + ".mp4")

    def recover(self):
        with self.store.connection() as db:
            db.execute("UPDATE video_previews SET state='queued' WHERE state='running'")

    def request(self, job, *, enqueue=False, force=False):
        ident = job["id"]
        media = json.loads(job.get("result_metadata") or "{}")
        if not force and media.get("codec") == "h264" and max(media.get("width", 0), media.get("height", 0)) <= 1280:
            return dict(state="ready", url=f"/api/jobs/{ident}/video")
        with self.store.connection() as db:
            if enqueue:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state,error FROM video_previews WHERE job_id=?", (ident,)).fetchone()
            if row and row["state"] == "ready" and self.path(ident).is_file():
                return dict(state="ready", url=f"/api/jobs/{ident}/preview/video")
            if row and row["state"] == "ready":
                row = None
            if enqueue and (not row or row["state"] == "failed"):
                if db.execute("SELECT count(*) FROM video_previews WHERE state IN ('queued','running')").fetchone()[0] >= 24:
                    raise MediaError("预览队列已满，请稍后重试。")
                db.execute("""INSERT INTO video_previews VALUES (?,'queued',?,NULL)
                              ON CONFLICT(job_id) DO UPDATE SET state='queued',updated_at=excluded.updated_at,error=NULL""",
                           (ident, time.time()))
                return dict(state="queued")
            return dict(row) if row else dict(state="needed")

    def tick(self):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT job_id FROM video_previews WHERE state='queued' ORDER BY updated_at LIMIT 1").fetchone()
            if not row:
                return False
            ident = row["job_id"]
            db.execute("UPDATE video_previews SET state='running',updated_at=? WHERE job_id=?", (time.time(), ident))
        output = self.path(ident)
        temporary = output.with_suffix(".part")
        original = self.store.output(ident)
        state, error = "failed", "兼容预览暂时无法生成。可下载原视频。"
        try:
            reserve_space(self.store.root, LIMIT)
            self.root.mkdir(exist_ok=True)
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(original),
                "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1",
                "-vf", "scale=w='min(iw,1280)':h='min(ih,1280)':force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-maxrate", "5M", "-bufsize", "10M",
                "-threads", "2", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                "-fs", str(LIMIT), "-f", "mp4", str(temporary),
            ], timeout=90, check=True, capture_output=True)
            actual = probe_video(temporary)
            expected = probe_video(original)
            if actual["codec"] != "h264" or abs(actual["video_duration"] - expected["video_duration"]) > 0.5:
                raise MediaError(error)
            temporary.replace(output)
            state, error = "ready", None
        except (OSError, MediaError, subprocess.SubprocessError) as issue:
            LOG.warning("Video preview failed job=%s error=%s", ident, type(issue).__name__)
        finally:
            temporary.unlink(missing_ok=True)
            with self.store.connection() as db:
                db.execute("UPDATE video_previews SET state=?,updated_at=?,error=? WHERE job_id=?",
                           (state, time.time(), error, ident))
        return True

    def run(self, stop):
        while not stop.is_set():
            try:
                if self.tick():
                    continue
            except sqlite3.Error:
                LOG.warning("Video preview queue temporarily unavailable")
            stop.wait(2)
