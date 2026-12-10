from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copyfile
import tempfile
from threading import Event, Thread
import time
import unittest
from uuid import uuid4

from jinyan_backend.api import create_app
from jinyan_backend.capacity import record_rate_limit
from jinyan_backend.database import KEY_FILENAME, backup_database, verify_backup
from jinyan_backend.preview import VideoPreviews
from jinyan_backend.store import Store
from jinyan_backend.worker import Worker
from tools.smoke_server import FixtureImageSource, FixtureRelay, OfflineService, create_clip


PASSWORD = "Offline-capacity-fixture-45"


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "workbench")
        self.store.control.bootstrap("capacity-admin", PASSWORD)
        self.creator = self.store.control.create_user("capacity-user", PASSWORD, "user")
        self.worker = Worker(self.store, FixtureImageSource(), None, relay=FixtureRelay(), runninghub=OfflineService())

    def auth(self, app, name):
        client = app.test_client()
        response = client.post("/api/account/login", json={"username": name, "password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        return client

    def job(self, provider, *, ready=False):
        spec = {"model": "seedance-2.5", "duration": 4, "title": "fixture",
                "references": {"video": {"url": "https://media.example.org/ref.mp4"}}}
        row = self.store.create(str(uuid4()), spec, owner=self.creator["id"], provider=provider)
        if ready:
            self.store.update(row["id"], "succeeded")
        return row["id"]

    def test_preview_quota_keeps_recent_and_evicts_only_derivatives(self):
        previews = VideoPreviews(self.store)
        previews.root.mkdir()
        old, served, middle = [self.job("toapis", ready=True) for _ in range(3)]
        now = time.time()
        for ident in (old, served, middle):
            previews.path(ident).write_bytes(b"p" * 12)
            self.store.output(ident).write_bytes(b"original")
        ignored = previews.root / "unrelated.txt"
        ignored.write_bytes(b"x")
        with self.store.connection() as db:
            db.executemany("""INSERT INTO video_previews(job_id,state,updated_at,accessed_at) VALUES (?,'ready',?,?)""",
                           [(old, now, now - 60), (served, now, now - 90), (middle, now, now - 30)])
        app = create_app(self.worker)
        client = self.auth(app, "capacity-user")
        with client.get(f"/api/jobs/{served}/preview/video", headers={"Range": "bytes=0-3"}) as response:
            self.assertEqual(response.status_code, 206)
        self.assertEqual(previews.trim(24), 24)
        self.assertFalse(previews.path(old).exists())
        self.assertTrue(previews.path(served).exists())
        self.assertEqual(previews.request(self.store.get(old), force=True), {"state": "needed"})
        self.assertEqual(previews.request(self.store.get(old), enqueue=True, force=True), {"state": "queued"})
        self.assertEqual(self.store.output(old).read_bytes(), b"original")
        self.assertTrue(ignored.exists())

    def test_preflight_is_private_queued_encrypted_and_leaves_http_responsive(self):
        clip = self.root / "reference.mp4"
        create_clip(clip, 3, 480, 854)
        started, release = Event(), Event()
        calls = []

        def slow_fetch(url, path, *, limit):
            calls.append((url, limit))
            started.set()
            if not release.wait(5):
                raise OSError("fixture never released")
            copyfile(clip, path)

        app = create_app(self.worker, reference_fetcher=slow_fetch)
        admin = self.auth(app, "capacity-admin")
        client = self.auth(app, "capacity-user")
        url = "https://sample.douyinvod.com/asset.mp4?signature=offline-fixture"
        body = {"video": {"url": url}, "model": "seedance-2.5"}
        result = client.post("/api/references/check", json=body)
        self.assertEqual(result.status_code, 202, result.json)
        ident = result.json["id"]
        self.assertEqual(calls, [])
        self.assertEqual(client.post("/api/references/check", json=body).json["id"], ident)
        self.assertEqual(admin.get("/api/references/check/" + ident).status_code, 404)
        snapshot = self.root / "snapshot-with-queued-reference"
        backup_database(self.store.root, snapshot)
        self.assertTrue((snapshot / KEY_FILENAME).is_file())
        self.assertTrue(verify_backup(snapshot)[0]["encrypted_credentials"])
        with self.store.connection() as db:
            encrypted = db.execute("SELECT input_ciphertext FROM reference_preflights WHERE id=?", (ident,)).fetchone()[0]
            self.assertNotIn(b"signature", encrypted)
            db.execute("UPDATE reference_preflights SET state='running' WHERE id=?", (ident,))
        preflight = app.extensions["jinyan_reference_preflights"]
        preflight.recover()
        self.assertEqual(preflight.get(self.creator["id"], ident)["state"], "queued")
        thread = Thread(target=preflight.tick)
        thread.start()
        try:
            self.assertTrue(started.wait(3))
            t0 = time.monotonic()
            self.assertEqual(client.get("/api/health").status_code, 200)
            self.assertEqual(client.get("/api/references/check/" + ident).json["state"], "running")
            self.assertLess(time.monotonic() - t0, 1)
        finally:
            release.set()
            thread.join(timeout=6)
        self.assertFalse(thread.is_alive())
        verified = client.get("/api/references/check/" + ident).json
        self.assertEqual(verified["metadata"]["duration"], 3)
        self.assertTrue(client.post("/api/references/check", json=body).json["verified"])
        self.assertEqual(len(calls), 1)
        with self.store.connection() as db:
            self.assertIsNone(db.execute("SELECT input_ciphertext FROM reference_preflights WHERE id=?", (ident,)).fetchone()[0])

    def test_queue_capacity_and_expired_preflight_never_fetch(self):
        app = create_app(self.worker, reference_fetcher=lambda *_args, **_kwargs: self.fail("expired request fetched"))
        client = self.auth(app, "capacity-user")

        def submit(n):
            return client.post("/api/references/check", json={"model": "seedance-2.5",
                "video": {"url": f"https://sample.douyinvod.com/{n}.mp4"}})

        first = submit(1)
        self.assertEqual(first.status_code, 202)
        self.assertEqual(submit(2).status_code, 202)
        self.assertEqual(submit(3).status_code, 429)
        with self.store.connection() as db:
            db.execute("UPDATE reference_preflights SET expires_at=?", (time.time() - 1,))
        self.assertFalse(app.extensions["jinyan_reference_preflights"].tick())
        self.assertEqual(client.get("/api/references/check/" + first.json["id"]).json["state"], "failed")
        self.assertEqual(submit(3).status_code, 202)

    def test_provider_limit_is_atomic_under_racing_claims(self):
        settings = {**self.store.control.settings(), "provider_limits": {"ark": {"max_active": 1}}}
        jobs = [self.store.get(self.job("ark")) for _ in range(12)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(lambda job: self.store.claim(job, settings), jobs))
        self.assertEqual(sum(claims), 1)
        relay = self.job("toapis")
        self.assertEqual(self.store.next_job(settings)["id"], relay)
        self.assertTrue(self.store.claim(self.store.get(relay), settings))
        self.assertTrue(self.store.claim(self.store.get(self.job("runninghub")), settings))

    def test_measured_policy_requires_evidence_and_drives_alerts(self):
        app = create_app(self.worker)
        admin = self.auth(app, "capacity-admin")
        user = self.auth(app, "capacity-user")
        base = "/api/admin/provider-capacity"
        before = admin.get(base).json
        self.assertIsNone(before["providers"]["toapis"]["recommended"])
        self.assertEqual(admin.put(base + "/toapis", json={"revision": before["revision"], "mode": "measured"}).status_code, 409)
        complete = [self.job("toapis", ready=True) for _ in range(11)]
        now = time.time() - 2000
        with self.store.connection() as db:
            for index, ident in enumerate(complete):
                created = now + (index // 2) * 70 + (index % 2)
                db.execute("""UPDATE jobs SET created_at=?,first_preparing_at=?,submitted_at=?,provider_started_at=?,
                              provider_completed_at=?,updated_at=? WHERE id=?""",
                           (created, created + 4, created + 6, created + 8, created + 40, created + 45, ident))
        analysis = admin.get(base).json
        report = analysis["providers"]["toapis"]
        self.assertEqual(report["observed_peak_active"], 2)
        self.assertEqual(report["p95"]["submit_request"], 2)
        self.assertEqual(report["recommended"]["generation_alert_seconds"], 56)
        request = {"revision": analysis["revision"], "mode": "measured", "samples": report["samples"], "expected": report["recommended"]}
        self.assertEqual(user.put(base + "/toapis", json=request).status_code, 403)
        saved = admin.put(base + "/toapis", json=request)
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual(admin.put(base + "/toapis", json=request).status_code, 409)
        self.assertEqual(self.store.control.settings()["provider_limits"]["toapis"]["max_active"], 2)
        queued = self.job("toapis")
        with self.store.connection() as db:
            db.execute("UPDATE jobs SET created_at=? WHERE id=?", (time.time() - 17, queued))
            self.assertIsNotNone(db.execute("SELECT 1 FROM operations WHERE action='provider_capacity' AND target='toapis'").fetchone())
        for _ in range(3):
            record_rate_limit(self.store, "toapis")
        report = admin.get("/api/admin/diagnostics").json
        self.assertEqual({item["stage"] for item in report["provider_alerts"]}, {"queue", "rate_limit"})
        self.assertIsNone(report["providers"]["toapis"]["recommended"])
        self.assertIn(b'jinyan_provider_active_limit{provider="toapis"} 2', admin.get("/api/admin/metrics").data)
