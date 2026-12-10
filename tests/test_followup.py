from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from jinyan_backend.api import create_app
from jinyan_backend.database import DB_FILENAME, SCHEMA_VERSION, backup_database, check_database
from jinyan_backend.media import TosStorage, probe_video
from jinyan_backend.operations import maintenance_plan, quarantine_previews
from jinyan_backend.runtime import WorkerStatus
from jinyan_backend.store import Store
from jinyan_backend.worker import Worker
from tools.smoke_server import FixtureImageSource, FixtureRelay, OfflineService


class FollowupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))
        self.worker = Worker(self.store, FixtureImageSource(), None, relay=FixtureRelay(), runninghub=OfflineService())
        self.app = create_app(self.worker)
        self.store.control.bootstrap("acceptance-admin", "Acceptance-fixture-password-2")
        for name in ("acceptance-one", "acceptance-two"):
            self.store.control.create_user(name, "Acceptance-fixture-password-2", "user")
        self.admin = self.login("acceptance-admin")
        self.one = self.login("acceptance-one")
        self.two = self.login("acceptance-two")
        with self.store.connection() as db:
            self.owner = db.execute("SELECT id FROM users WHERE username='acceptance-one'").fetchone()[0]

    def login(self, name):
        client = self.app.test_client()
        reply = client.post("/api/account/login", json={"username": name, "password": "Acceptance-fixture-password-2"})
        self.assertEqual(reply.status_code, 200)
        return client

    def payload(self, **overrides):
        return dict({"model": "seedance-2.5", "duration": 4, "title": "离线验收", "garment": "服装",
                     "character": "虚构人物", "request_id": str(uuid4()),
                     "references": {"video": {"url": "https://media.example.org/reference.mp4"}}}, **overrides)

    def test_advanced_points_quote_admission_snapshot_and_revision(self):
        with self.store.connection() as db:
            db.execute("UPDATE users SET account_type='external' WHERE id=?", (self.owner,))
            db.execute("INSERT INTO points_ledger VALUES (?,?,?,?,?,?)", (uuid4().hex, self.owner, 1000, "fixture", self.owner, time.time()))
        rule = self.admin.put("/api/admin/billing/rules/seedance-2.5", json={"points_per_second": 2, "enabled": True,
            "revision": 0, "pricing": {"resolutions": {"4k": 9}, "audio_per_second": 3, "reference_per_second": 5}})
        self.assertEqual(rule.status_code, 200, rule.json)
        payload = self.payload(audio=True, resolution="4k")
        rejected = self.one.post("/api/jobs/quote", json=payload)
        self.assertTrue(rejected.json["needs_reference"])
        url = payload["references"]["video"]["url"]
        with self.store.connection() as db:
            db.execute("INSERT INTO reference_checks VALUES (?,?,?,?)", (self.owner, sha256(url.encode()).hexdigest(),
                       json.dumps({"duration": 2.1, "width": 720, "height": 1280, "fps": 24, "codec": "h264"}), time.time() + 60))
        quote = self.one.post("/api/jobs/quote", json=payload).json
        self.assertEqual(quote["breakdown"], {"output": 36, "audio": 12, "reference": 15})
        confirmation = {key: quote[key] for key in ("model", "duration", "resolution", "ratio", "points")}
        self.assertEqual(self.one.post("/api/jobs", json=dict(payload, points_rate_revision=1,
                         points_quote=dict(confirmation, points=62))).status_code, 409)
        created = self.one.post("/api/jobs", json=dict(payload, points_rate_revision=1, points_quote=confirmation))
        self.assertEqual(created.status_code, 202, created.json)
        with self.store.connection() as db:
            record = db.execute("SELECT points,quote_snapshot FROM job_point_records WHERE job_id=?", (created.json["id"],)).fetchone()
        self.assertEqual(record["points"], 63)
        self.assertEqual(json.loads(record["quote_snapshot"])["reference_seconds"], 3)
        self.assertEqual(check_database(self.store.root / DB_FILENAME)["schema_version"], SCHEMA_VERSION)

    def test_image_history_is_owner_scoped_and_filtered(self):
        jobs = self.app.extensions["jinyan_image_jobs"]
        saved = jobs.create(str(uuid4()), self.owner, "try-on", {"assets": [], "profile": {"height": 170}})
        jobs.create(str(uuid4()), self.owner, "flat-lay", {"assets": []})
        self.assertEqual([item["id"] for item in self.one.get("/api/images/history?operation=try-on&state=queued").json["items"]],
                         [saved["id"]])
        self.assertEqual(self.two.get("/api/images/history").json["items"], [])
        self.assertEqual(self.two.get("/api/images/jobs/" + saved["id"]).status_code, 404)

    def test_compatible_preview_is_queued_private_and_keeps_original(self):
        job = self.store.create(self.payload()["request_id"], self.payload(), owner=self.owner)
        path = self.store.output(job["id"])
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=1440x810:r=24",
                        "-t", "2", "-c:v", "libx265", "-threads", "1", "-x265-params", "pools=none:frame-threads=1",
                        str(path)], check=True, capture_output=True, timeout=30)
        media = probe_video(path)
        self.store.update(job["id"], "succeeded", result_metadata=media)
        original = sha256(path.read_bytes()).hexdigest()
        endpoint = "/api/jobs/" + job["id"] + "/preview"
        self.assertEqual(self.two.post(endpoint).status_code, 404)
        self.assertEqual(self.one.post(endpoint).json["state"], "queued")
        previews = self.app.extensions["jinyan_video_previews"]
        self.assertTrue(previews.tick())
        self.assertEqual(self.one.get(endpoint).json["state"], "ready")
        with self.one.get(endpoint + "/video", headers={"Range": "bytes=0-255"}) as response:
            self.assertEqual(response.status_code, 206)
        self.assertEqual(probe_video(previews.path(job["id"]))["codec"], "h264")
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), original)

    def test_reference_check_limits_outbound_and_checks_previous_grant(self):
        self.worker.runninghub = Mock()
        request = {"model": "seedance-2.5", "video": {"url": "https://media.example.org/ref.mp4"}}
        self.assertFalse(self.one.post("/api/references/check", json=request).json["verified"])
        self.worker.runninghub.fetch_source.assert_not_called()
        response = self.one.post("/api/references/validate", json={"model": "seedance-2.5",
                                 "references": {"character": {"asset_id": "asset-owner-required"}}})
        self.assertEqual(response.status_code, 403)
        response = self.one.post("/api/references/validate", json={"model": "seedance-2.5",
                                 "references": {"video": {"url": "https://media.example.org/a.mp4?X-Tos-Date=20200101T000000Z&X-Tos-Expires=60"}}})
        self.assertEqual(response.status_code, 400)

    def test_tos_lifecycle_and_cross_process_version_gate(self):
        def rule(days, prefix="jinyan/references/"):
            return SimpleNamespace(prefix=prefix, status="Enabled", tags=[], filter=None,
                                   expiration=SimpleNamespace(days=days, date=None))
        sdk = Mock()
        sdk.get_bucket_lifecycle.return_value.rules = [rule(9)]
        storage = TosStorage(sdk, None, "fixture")
        self.assertEqual(storage.lifecycle_report(7 * 86400)["status"], "verified")
        sdk.get_bucket_lifecycle.return_value.rules.append(rule(1, "jinyan/references/private/"))
        self.assertEqual(storage.lifecycle_report(7 * 86400)["status"], "conflict")
        revision = "a" * 40
        first, other = WorkerStatus(self.worker, revision), WorkerStatus(self.worker, "b" * 40)
        with self.store.connection() as db:
            db.execute("INSERT INTO worker_status VALUES (1,?,?,?,?)",
                       (first.instance, revision, time.time(), json.dumps({"generation_ready": True})))
        self.assertIsNotNone(first.current())
        self.assertIsNone(other.current())
        with self.store.connection() as db:
            db.execute("UPDATE worker_status SET updated_at=0")
        self.assertIsNone(first.current())

    def test_hold_assignment_is_audited_and_preserves_reservation(self):
        payload = self.payload()
        job = self.store.create(payload["request_id"], payload, owner=self.owner)
        self.store.update(job["id"], "submit_unknown")
        with self.store.connection() as db:
            reviewer = db.execute("SELECT id FROM users WHERE role='admin'").fetchone()[0]
            db.execute("""INSERT INTO job_point_records (job_id,owner_id,account_type,points,rate_revision,
                          points_per_second,duration,state,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                       (job["id"], self.owner, "external", 11, 1, 1, 4, "pending", time.time() - 22000, time.time()))
        base = "/api/admin/billing/holds"
        self.assertEqual(self.one.get(base).status_code, 403)
        self.assertEqual(self.admin.get(base).json["items"][0]["points"], 11)
        self.assertEqual(self.admin.put(base + "/" + job["id"], json={"reviewer": reviewer}).status_code, 200)
        self.assertEqual(self.admin.put(base + "/" + job["id"], json={"reviewer": None}).status_code, 409)
        self.assertIn(job["id"].encode(), self.admin.get(base + ".csv").data)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM job_point_records WHERE job_id=?", (job["id"],)).fetchone()[0], "pending")
            self.assertTrue(db.execute("SELECT 1 FROM operations WHERE action='hold_assign' AND target=?", (job["id"],)).fetchone())

    def test_cleanup_quarantines_only_stale_derivatives_and_retains_valid_backup(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        backups = Path(temporary.name)
        backup_database(self.store.root, backups / "restore-point", with_media=True)
        (backups / "unverified").mkdir()
        preview = self.store.root / "video-previews"
        preview.mkdir()
        derived = preview / (uuid4().hex + ".mp4")
        derived.write_bytes(b"disposable preview")
        old = time.time() - 8 * 86400
        os.utime(derived, (old, old))
        first = maintenance_plan(self.store.root, backups)
        self.assertEqual(len(first["keep_backups"]), 1)
        self.assertEqual(len(first["unverified_backups"]), 1)
        self.assertEqual(first["preview_candidate_bytes"], len(b"disposable preview"))
        destination = self.store.root / "preview-quarantine-test"
        self.assertEqual(quarantine_previews(self.store.root, first, destination)["bytes"], first["preview_candidate_bytes"])
        self.assertTrue((destination / derived.name).is_file())
        self.assertTrue((backups / "restore-point").is_dir())
