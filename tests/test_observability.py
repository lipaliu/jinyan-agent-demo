from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from pathlib import Path
from shutil import copyfile
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from jinyan_backend.api import create_app
from jinyan_backend.background import queue_history, queue_snapshot, record_stages, write_history
from jinyan_backend.capacity import capacity_cohorts, record_incident
from jinyan_backend.preflight import ReferencePreflights
from jinyan_backend.preview import ENCODING_VERSION
from jinyan_backend.seedance import ArkError
from jinyan_backend.store import Store
from jinyan_backend.worker import Worker
from tools.smoke_server import FixtureImageSource, FixtureRelay, OfflineService, create_clip


PASSWORD = "Offline-observability-fixture-45"


class ObservabilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "workbench")
        self.store.control.bootstrap("obs-admin", PASSWORD)
        self.owner = self.store.control.create_user("obs-creator", PASSWORD, "user")["id"]
        self.worker = Worker(self.store, FixtureImageSource(), None, relay=FixtureRelay(), runninghub=OfflineService())

    def login(self, app, username):
        client = app.test_client()
        response = client.post("/api/account/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(response.status_code, 200, response.json)
        return client

    def job(self, model="seedance-2.5", resolution=None, provider="toapis"):
        spec = {"model": model, "duration": 4, "title": "fixture",
                "references": {"video": {"url": "https://media.example.org/ref.mp4"}}}
        if resolution is not None:
            spec["resolution"] = resolution
        return self.store.create(str(uuid4()), spec, owner=self.owner, provider=provider)["id"]

    def test_capacity_separates_models_and_resolutions_and_shows_failure_only_group(self):
        now = time.time() - 300
        with self.store.connection() as db:
            db.execute("UPDATE capacity_tracking SET started_at=?", (now - 100,))
        cases = [
            ("seedance-2.5", "480p", "toapis", 3),
            ("seedance-2.5", "4k", "toapis", 42),
            ("seedance-2.0", "480p", "toapis", 12),
            ("seedance-2.5", None, "toapis", 6),
            ("runninghub-video-white-model", None, "runninghub", 16),
        ]
        for model, resolution, provider, duration in cases:
            ident = self.job(model, resolution, provider)
            with self.store.connection() as db:
                db.execute("""UPDATE jobs SET state='succeeded',created_at=?,first_preparing_at=?,submitted_at=?,
                              provider_started_at=?,provider_completed_at=?,updated_at=? WHERE id=?""",
                           (now, now + 1, now + 2, now + 3, now + 3 + duration, now + 4 + duration, ident))
        incident = self.job("seedance-2.5", "1080p")
        record_incident(self.store, self.store.get(incident), "generation", "timeout")
        app = create_app(self.worker)
        admin = self.login(app, "obs-admin")
        result = admin.get("/api/admin/provider-capacity")
        self.assertEqual(result.status_code, 200)
        cohorts = {(item["model"], item["resolution"]): item for item in result.json["cohorts"]["toapis"]}
        self.assertEqual(cohorts[("seedance-2.5", "480p")]["p95"]["generation"], 3)
        self.assertEqual(cohorts[("seedance-2.5", "4k")]["p95"]["generation"], 42)
        self.assertEqual(cohorts[("seedance-2.0", "480p")]["p95"]["generation"], 12)
        self.assertEqual(cohorts[("seedance-2.5", "720p")]["samples"], 1)
        self.assertEqual(cohorts[("seedance-2.5", "1080p")]["health"]["timed_out_jobs"], 1)
        self.assertEqual(cohorts[("seedance-2.5", "1080p")]["samples"], 0)
        self.assertEqual(result.json["cohorts"]["runninghub"][0]["resolution"], "source")
        self.assertEqual(result.json["providers"]["toapis"]["samples"], 4)
        with self.store.connection() as db:
            self.assertEqual(capacity_cohorts(db, time.time())["ark"], [])
            with patch("jinyan_backend.capacity.MAX_SAMPLES", 1):
                self.assertEqual(sum(item["samples"] for item in capacity_cohorts(db, time.time())["toapis"]), 4)

    def test_history_keeps_independent_windows_durations_and_prunes_old_buckets(self):
        now = time.time()
        with self.store.connection() as db:
            write_history(db, "preview", now - 32 * 86400, failed=7, depth=(12, 1))
            write_history(db, "preview", now - 8 * 86400, succeeded=4, depth=(1, 0))
            write_history(db, "preflight", now - 2 * 3600, queued=4, started=2, wait_ms=7000, depth=(5, 1))
            write_history(db, "preflight", now - 2 * 3600, succeeded=1, timed_out=1,
                          run_ms=9000, run_samples=2, depth=(3, 0))
            queue_snapshot(db, {"preflight": {"queued": 0, "running": 0}, "preview": {"queued": 0, "running": 0}}, now)
            self.assertEqual(db.execute("SELECT count(*) FROM background_queue_history WHERE failed=7").fetchone()[0], 0)
        app = create_app(self.worker)
        client = self.login(app, "obs-admin")
        trend = client.get("/api/admin/background-queues/history?period=24h").json
        self.assertEqual(trend["bucket_seconds"], 300)
        sample = next(item for item in trend["queues"]["preflight"]["buckets"] if item["queued"])
        self.assertEqual((sample["timed_out"], sample["peak_queued"], sample["average_wait_seconds"], sample["average_run_seconds"]),
                         (1, 5, 3.5, 4.5))
        month = client.get("/api/admin/background-queues/history?period=30d").json
        self.assertEqual(month["bucket_seconds"], 86400)
        self.assertEqual(sum(item["succeeded"] for item in month["queues"]["preview"]["buckets"]), 4)
        week = client.get("/api/admin/background-queues/history?period=7d").json
        self.assertEqual(sum(item["succeeded"] for item in week["queues"]["preview"]["buckets"]), 0)
        self.assertEqual(client.get("/api/admin/background-queues/history?period=year").status_code, 400)
        creator = self.login(app, "obs-creator")
        self.assertEqual(creator.get("/api/admin/background-queues/history").status_code, 403)
        dbfile = (self.store.root / "jinyan.sqlite3").as_uri()
        with closing(sqlite3.connect(dbfile + "?mode=ro", uri=True)) as reopened:
            reopened.row_factory = sqlite3.Row
            self.assertEqual(len(queue_history(reopened, "24h", now)["queues"]["preflight"]["buckets"]), 2)

    def test_preflight_retry_dedup_and_timeout_history(self):
        clip = self.root / "clip.mp4"
        create_clip(clip, 3, 480, 854)

        def fetch(url, target, *, limit):
            if url.endswith("slow.mp4"):
                raise ArkError("fixture timeout", incident="timeout")
            copyfile(clip, target)

        preflight = ReferencePreflights(self.store, fetch)
        for name in ("success", "slow", "expired"):
            args = (self.owner, f"https://sample.douyinvod.com/{name}.mp4", "seedance-2.5", "toapis")
            first = preflight.enqueue(*args)
            self.assertEqual(preflight.enqueue(*args)["id"], first["id"])
            if name == "expired":
                with self.store.connection() as db:
                    db.execute("UPDATE reference_preflights SET expires_at=? WHERE id=?", (time.time() - 1, first["id"]))
            self.assertEqual(preflight.tick(), name != "expired")
        self.assertFalse(preflight.tick())
        with self.store.connection() as db:
            buckets = queue_history(db, "24h", time.time())["queues"]["preflight"]["buckets"]
        totals = {key: sum(row[key] for row in buckets) for key in ("queued", "started", "succeeded", "failed", "timed_out")}
        self.assertEqual(totals, {"queued": 3, "started": 2, "succeeded": 1, "failed": 0, "timed_out": 2})

    def test_preview_refreshes_source_or_profile_and_reuses_identical_bytes(self):
        ident = self.job()
        original = self.store.output(ident)
        create_clip(original, 2, 480, 854)
        original_hash = sha256(original.read_bytes()).hexdigest()
        self.store.update(ident, "succeeded")
        app = create_app(self.worker)
        client = self.login(app, "obs-creator")
        previews = app.extensions["jinyan_video_previews"]
        url = f"/api/jobs/{ident}/preview"

        def generate():
            self.assertEqual(client.post(url + "?compat=1").status_code, 202)
            self.assertTrue(previews.tick())
            self.assertEqual(client.get(url + "?compat=1").json["state"], "ready")

        def etag():
            with client.get(url + "/video", headers={"Range": "bytes=0-63"}) as response:
                self.assertEqual(response.status_code, 206)
                self.assertEqual(len(response.data), 64)
                return response.headers["ETag"]

        generate()
        first = etag()
        record = previews.ready_record(ident)
        self.assertEqual(record["source_sha256"], original_hash)
        self.assertEqual(record["encoding_version"], ENCODING_VERSION)
        os.utime(original, (time.time() - 40, time.time() - 40))
        self.assertEqual(client.get(url + "/video").status_code, 404)
        with patch("jinyan_backend.preview.subprocess.run", side_effect=AssertionError("unchanged source re-encoded")):
            generate()
        self.assertEqual(etag(), first)
        replacement = self.root / "replacement.mp4"
        create_clip(replacement, 3, 480, 854)
        updated_hash = sha256(replacement.read_bytes()).hexdigest()
        replacement.replace(original)
        self.assertEqual(client.get(url + "/video").status_code, 404)
        generate()
        second = etag()
        self.assertNotEqual(first, second)
        self.assertEqual(previews.ready_record(ident)["source_sha256"], updated_hash)
        with patch("jinyan_backend.preview.ENCODING_VERSION", "fixture-new-profile"):
            self.assertEqual(client.get(url + "/video").status_code, 404)
            generate()
            self.assertNotEqual(etag(), second)
            self.assertEqual(previews.ready_record(ident)["encoding_version"], "fixture-new-profile")
            artifact = previews.path(ident)
            broken = self.root / "interrupted-output.mp4"
            broken.write_bytes(b"incomplete")
            broken.replace(artifact)
            self.assertEqual(client.get(url + "/video").status_code, 404)
            generate()
            self.assertEqual(previews.ready_record(ident)["source_sha256"], updated_hash)
        self.assertEqual(sha256(original.read_bytes()).hexdigest(), updated_hash)
        with self.store.connection() as db:
            rows = queue_history(db, "24h", time.time())["queues"]["preview"]["buckets"]
        self.assertEqual(sum(row["succeeded"] for row in rows), 5)
        with self.store.connection() as db:
            stages = queue_history(db, "24h", time.time())["queues"]["preview"]["stage_p95"]
        self.assertEqual(stages["fingerprint"]["samples"], 5)
        self.assertEqual(stages["encode"]["samples"], 4)
        self.assertEqual(stages["publish"]["samples"], 4)

    def test_spec_cap_is_atomic_and_other_specs_can_bypass_older_waiters(self):
        settings = self.store.control.settings()
        rules = {"toapis/seedance-2.5/4k": 1}
        settings = self.store.control.save_settings({"revision": settings["revision"], "spec_slot_limits": rules})
        heavy = [self.store.get(self.job(resolution="4k")) for _ in range(8)]
        light = self.job(resolution="480p")
        other_model = self.job(model="seedance-2.0", resolution="4k")
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(lambda job: self.store.claim(job, settings), heavy)), 1)
        self.assertEqual(self.store.next_job(settings, providers=("toapis",))["id"], light)
        self.assertTrue(self.store.claim(self.store.get(light), settings))
        self.assertEqual(self.store.next_job(settings, providers=("toapis",))["id"], other_model)
        with self.assertRaises(ValueError):
            self.store.control.save_settings({"revision": settings["revision"], "spec_slot_limits": {"wrong/spec/key": 2}})

    def test_stage_percentile_merges_histograms_and_retains_reached_failure_stages(self):
        now = time.time()
        with self.store.connection() as db:
            for _ in range(19):
                record_stages(db, "preflight", now - 900, {"fetch": 15})
            record_stages(db, "preflight", now, {"fetch": 6383, "probe": 345})
            record_stages(db, "preview", now, {"encode": 6789})
            record_stages(db, "preview", now - 32 * 86400, {"encode": 1})
            queue_snapshot(db, {}, now)
            stages = queue_history(db, "7d", now)["queues"]
            self.assertEqual(db.execute("SELECT sum(samples) FROM queue_stage_histogram WHERE upper_ms=10").fetchone()[0], None)
        self.assertEqual(stages["preflight"]["stage_p95"]["fetch"], {"samples": 20, "p95_seconds": 0.02})
        self.assertEqual(stages["preflight"]["stage_p95"]["probe"], {"samples": 1, "p95_seconds": 0.35})
        self.assertEqual(stages["preview"]["stage_p95"]["encode"], {"samples": 1, "p95_seconds": 6.8})

    def test_old_versions_evict_first_and_hot_previews_warm_only_off_peak(self):
        now = time.time()
        app = create_app(self.worker)
        previews = app.extensions["jinyan_video_previews"]
        previews.root.mkdir()
        hot, another, modern = [self.job() for _ in range(3)]
        clip = self.root / "warm-clip.mp4"
        create_clip(clip, 2, 480, 854)
        for ident in (hot, another, modern):
            copyfile(clip, self.store.output(ident))
            previews.path(ident).write_bytes(b"d" * 12)
            self.store.update(ident, "succeeded")
        with self.store.connection() as db:
            db.executemany("""INSERT INTO video_previews(job_id,state,updated_at,accessed_at,encoding_version,play_count,last_played_at)
                           VALUES (?,'ready',?,?,?,?,?)""",
                           [(hot, now, now - 25, "old-profile", 7, now - 25),
                            (another, now, now - 20, "old-profile", 3, now - 20),
                            (modern, now, now - 600, ENCODING_VERSION, 2, now - 600)])
        self.assertEqual(previews.trim(24), 24)
        self.assertFalse(previews.path(hot).exists())
        self.assertTrue(previews.path(modern).exists())
        self.assertFalse(previews.schedule_warm(now=now))
        setup = self.store.control.settings()
        self.store.control.save_settings({"revision": setup["revision"], "preview_warm_enabled": True,
                                         "preview_warm_hour_utc": time.gmtime(now).tm_hour, "preview_warm_window_hours": 3})
        self.assertFalse(previews.schedule_warm(now=now - 4 * 3600))
        blocker = self.job()
        self.assertFalse(previews.schedule_warm(now=now))
        self.store.update(blocker, "cancelled")
        self.assertTrue(previews.schedule_warm(now=now))
        self.assertTrue(previews.tick())
        self.assertEqual(previews.ready_record(hot)["encoding_version"], ENCODING_VERSION)
        self.assertFalse(previews.schedule_warm(now=now + 10))
        self.assertTrue(previews.schedule_warm(now=now + 601))
        self.assertTrue(previews.tick())
        self.assertEqual(previews.ready_record(another)["encoding_version"], ENCODING_VERSION)
