"""Cross-process worker readiness and credential synchronization."""
import json
import logging
import sqlite3
import time
from threading import Lock
from uuid import uuid4

from .console import restore_connections


LOG = logging.getLogger(__name__)


class ConnectionRefresh:
    def __init__(self, worker):
        self.worker = worker
        self.saved = None
        self.check_at = 0
        self.lock = Lock()

    def __call__(self):
        with self.lock:
            if time.monotonic() < self.check_at:
                return
            with self.worker.store.connection() as db:
                saved = tuple(map(tuple, db.execute("SELECT service,ciphertext FROM service_secrets ORDER BY service")))
            if saved != self.saved:
                restore_connections(self.worker)
                self.saved = saved
            self.check_at = time.monotonic() + 2


class WorkerStatus:
    def __init__(self, worker, revision):
        self.worker = worker
        self.revision = revision
        self.instance = uuid4().hex

    def current(self):
        with self.worker.store.connection() as db:
            row = db.execute("SELECT * FROM worker_status WHERE singleton=1").fetchone()
        if not row or row["revision"] != self.revision or time.time() - row["updated_at"] > 12:
            return None
        return {"updated_at": row["updated_at"], **json.loads(row["capabilities"])}

    def run(self, stop, threads, refresh):
        online = False
        while not stop.is_set():
            try:
                refresh()
                healthy = all(thread.is_alive() for thread in threads) and not self.worker.stalled_workers()
                capabilities = {"generation_ready": self.worker.generation.ready,
                                "local_video_ready": self.worker.local_video_ready,
                                "white_model_ready": self.worker.runninghub.ready}
                if healthy:
                    with self.worker.store.connection() as db:
                        db.execute("INSERT OR REPLACE INTO worker_status VALUES (1,?,?,?,?)",
                                   (self.instance, self.revision, time.time(), json.dumps(capabilities)))
                if healthy != online:
                    LOG.info("Worker health changed revision=%s healthy=%s", self.revision or "development", healthy)
                    online = healthy
            except (sqlite3.Error, ValueError, OSError) as error:
                if online:
                    LOG.warning("Worker status unavailable error=%s", type(error).__name__)
                    online = False
            stop.wait(2)
        with self.worker.store.connection() as db:
            db.execute("DELETE FROM worker_status WHERE instance=?", (self.instance,))
