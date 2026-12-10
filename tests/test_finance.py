import concurrent.futures
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from jinyan_backend.api import create_app
from jinyan_backend.database import DB_FILENAME, KEY_FILENAME, SCHEMA_VERSION, backup_database, check_database, restore_database
from jinyan_backend.store import Store
from jinyan_backend.wallet import InsufficientPoints
from jinyan_backend.worker import Worker
from test_workspace import MockArk, PASSWORD


class FinanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "data")
        self.store.control.bootstrap("administrator", PASSWORD)
        self.member = self.store.control.create_user("external-one", PASSWORD, "user", account_type="external")
        self.staff = self.store.control.create_user("operator-one", PASSWORD, "admin")
        self.ark = MockArk()
        self.app = create_app(Worker(self.store, self.ark, None))
        self.admin = self.login("administrator")
        self.member_client = self.login("external-one")
        self.staff_client = self.login("operator-one")

    def login(self, username):
        client = self.app.test_client()
        self.assertEqual(client.post("/api/account/login", json={"username": username, "password": PASSWORD}).status_code, 200)
        return client

    def settings(self):
        return self.store.control.settings()

    def model_price(self, points, revision=0, enabled=True):
        response = self.admin.put("/api/admin/billing/rules/seedance-2.5",
                                  json={"points_per_second": points, "enabled": enabled, "revision": revision})
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["revision"]

    def top_up(self, points):
        response = self.admin.post("/api/admin/credits/" + self.member["id"],
                                   json={"request_id": uuid4().hex, "delta": points, "reason": "离线测试发放"})
        self.assertEqual(response.status_code, 200, response.json)

    def spec(self):
        return {"request_id": str(uuid4()), "model": "seedance-2.5", "duration": 5, "title": "测试",
                "garment": "夹克", "character": "虚构人物",
                "references": {"video": {"url": "https://media.example.org/reference.mp4"}}}

    def submit(self, revision):
        spec = {**self.spec(), "points_rate_revision": revision}
        response = self.member_client.post("/api/jobs", json=spec)
        self.assertEqual(response.status_code, 202, response.json)
        return response.json["id"], spec

    def amounts(self):
        credits = self.member_client.get("/api/account/credits").json
        return credits["balance"], credits["held"], credits["available"]

    def test_balance_precheck_price_snapshot_and_exact_one_charge(self):
        revision = self.model_price(4)
        missing = self.member_client.post("/api/jobs", json={**self.spec(), "points_rate_revision": revision})
        self.assertEqual(missing.status_code, 402)
        self.assertEqual(self.member_client.get("/api/jobs").json["jobs"], [])
        self.top_up(30)
        self.assertEqual(self.member_client.post("/api/jobs", json=self.spec()).status_code, 409)
        quote = self.member_client.get("/api/account/points-quote?model=seedance-2.5&duration=5").json
        self.assertEqual((quote["points"], quote["available"], quote["rate_revision"]), (20, 30, revision))
        job, spec = self.submit(revision)
        self.assertEqual(self.amounts(), (30, 20, 10))
        self.assertEqual(self.member_client.post("/api/jobs", json=spec).json["id"], job)
        self.assertEqual(self.amounts(), (30, 20, 10))
        self.assertEqual(self.admin.post("/api/admin/credits/" + self.member["id"], json={
            "request_id": uuid4().hex, "delta": -11, "reason": "此项有预留",
        }).status_code, 409)
        new_revision = self.model_price(10, revision)
        self.assertGreater(new_revision, revision)
        self.store.update(job, "submit_unknown")
        self.assertEqual(self.amounts(), (30, 20, 10))
        self.store.update(job, "provider_queued", task_id="cgt-current123")
        self.store.update(job, "succeeded")
        self.store.update(job, "succeeded")
        self.assertEqual(self.amounts(), (10, 0, 10))
        self.assertEqual(self.member_client.get("/api/jobs/" + job).json["points_state"], "settled")
        self.assertEqual(self.admin.get("/api/admin/billing").json["totals"]["charged_points"], 20)
        self.assertIsNone(self.admin.get("/api/admin/billing").json["totals"]["confirmed_fen"])

    def test_cancel_release_and_concurrent_submission_does_not_overdraw(self):
        revision = self.model_price(5)
        self.top_up(35)
        def race():
            try:
                result = self.store.create(str(uuid4()), self.spec(), owner=self.member["id"],
                                           config=self.settings(), expected_rate=revision)
                return result["id"]
            except InsufficientPoints:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: race(), range(5)))
        self.assertEqual(len([key for key in results if key]), 1)
        self.assertEqual(self.amounts(), (35, 25, 10))
        job = next(key for key in results if key)
        self.assertEqual(self.member_client.post("/api/jobs/" + job + "/cancel", json={}).status_code, 200)
        self.assertEqual(self.amounts(), (35, 0, 35))
        job, _ = self.submit(revision)
        self.store.update(job, "archive_failed", task_id="cgt-archive001")
        self.assertEqual(self.amounts(), (35, 25, 10))
        self.store.update(job, "failed")
        self.assertEqual(self.amounts(), (35, 0, 35))

    def test_closing_a_review_job_releases_wallet_but_preserves_supplier_review(self):
        revision = self.model_price(5)
        self.top_up(30)
        job, _ = self.submit(revision)
        route = "/api/admin/jobs/" + job + "/close-unfulfilled"
        evidence = {"evidence": "离线模拟工单，已核实无法交付"}
        self.assertEqual(self.admin.post(route, json=evidence).status_code, 409)
        self.store.update(job, "submit_unknown")
        self.assertEqual(self.staff_client.post(route, json=evidence).status_code, 403)
        self.assertEqual(self.admin.post(route, json={"evidence": ""}).status_code, 400)
        self.assertEqual(self.admin.post(route, json=evidence).status_code, 200)
        self.assertEqual(self.admin.post(route, json=evidence).status_code, 200)
        self.assertEqual(self.amounts(), (30, 0, 30))
        report = self.admin.get("/api/admin/billing").json
        self.assertEqual(report["totals"]["pending"], 1)
        self.assertIsNone(report["totals"]["confirmed_fen"])
        self.assertEqual(report["items"][0]["closure_evidence"], evidence["evidence"])
        self.assertEqual(report["items"][0]["points_state"], "released")
        log = self.admin.get("/api/admin/operations", query_string={"kind": "tasks", "q": job}).json
        self.assertEqual([item["action"] for item in log["items"]], ["job_close_no_delivery"])
        pending = self.admin.get("/api/admin/billing", query_string={"state": "pending", "q": job}).json
        self.assertEqual([item["id"] for item in pending["items"]], [job])
        result = self.admin.put("/api/admin/billing/" + job, json={
            "amount_fen": 0, "evidence": "mock verified zero evidence", "revision": 0,
        })
        self.assertEqual(result.status_code, 200)
        pending = self.admin.get("/api/admin/billing?state=pending").json
        self.assertEqual(pending["totals"]["tasks"], 0)
        verified = self.admin.get("/api/admin/billing", query_string={"state": "zero", "q": "verified zero"}).json
        self.assertEqual((verified["totals"]["pending"], verified["totals"]["confirmed_fen"]), (0, 0))
        self.assertEqual([item["id"] for item in verified["items"]], [job])

    def test_internal_job_accounting_and_admin_access_boundaries(self):
        revision = self.model_price(15)
        task = self.staff_client.post("/api/jobs", json={**self.spec(), "points_rate_revision": revision})
        self.assertEqual(task.status_code, 202)
        self.store.update(task.json["id"], "succeeded")
        self.assertEqual(self.staff_client.get("/api/account/credits").json["balance"], 0)
        self.assertEqual(self.admin.get("/api/admin/billing").json["totals"]["internal_points"], 75)
        denied = self.staff_client.put("/api/admin/billing/rules/seedance-2.5",
                                       json={"points_per_second": 0, "enabled": False, "revision": revision})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(self.staff_client.get("/api/admin/database/check").status_code, 403)
        self.assertEqual(self.staff_client.patch("/api/admin/users/" + self.member["id"],
                          json={"role": "super_admin", "enabled": True}).status_code, 403)
        self.assertEqual(self.staff_client.patch("/api/admin/users/" + self.member["id"],
                          json={"role": "user", "enabled": True, "account_type": "internal"}).status_code, 403)
        self.assertEqual(self.staff_client.post("/api/admin/users",
                         json={"username": "staff-user", "password": PASSWORD, "role": "user"}).status_code, 201)

    def test_package_orders_snapshot_prices_and_credit_once(self):
        package = self.admin.put("/api/admin/point-packages",
                                 json={"title": "测试套餐", "points": 100, "amount_fen": 1999, "enabled": True, "revision": 0}).json
        key = {"request_id": uuid4().hex, "package_id": package["id"], "revision": 1}
        job = self.member_client.post("/api/account/point-orders", json=key).json
        self.assertEqual(job["amount_fen"], 1999)
        self.assertEqual(self.member_client.post("/api/account/point-orders", json=key).json["id"], job["id"])
        self.admin.put("/api/admin/point-packages", json={"id": package["id"], "title": "新名称", "points": 200,
                      "amount_fen": 2999, "enabled": True, "revision": 1})
        self.assertEqual(self.member_client.post("/api/account/point-orders", json={**key, "request_id": uuid4().hex}).status_code, 409)
        route = "/api/admin/point-orders/" + job["id"] + "/confirm"
        proof = {"receipt": "OFFLINE-PAYMENT-01", "amount_fen": 1999}
        self.assertEqual(self.admin.post(route, json={**proof, "amount_fen": 2999}).status_code, 409)
        self.assertEqual(self.staff_client.post(route, json=proof).status_code, 403)
        self.assertEqual(self.amounts(), (0, 0, 0))
        for _ in range(2):
            self.assertEqual(self.admin.post(route, json=proof).json["state"], "paid")
        self.assertEqual(self.amounts(), (100, 0, 100))
        self.assertEqual(self.member_client.post("/api/account/point-orders/" + job["id"] + "/cancel").status_code, 404)
        second = self.member_client.post("/api/account/point-orders", json={**key, "request_id": uuid4().hex, "revision": 2}).json
        self.assertEqual(self.admin.post("/api/admin/point-orders/" + second["id"] + "/confirm",
                         json={**proof, "amount_fen": 2999}).status_code, 409)
        self.assertNotIn("receipt", self.member_client.get("/api/account/point-orders").json["items"][-1])

    def test_backup_restore_checks_key_and_schema_without_touching_source(self):
        self.top_up(65)
        self.store.control.save_secret("links", {"key": "test-private-value"})
        backup = self.root / "snapshot"
        restore = self.root / "recovery"
        report = backup_database(self.store.root, backup)
        self.assertEqual(report["schema_version"], SCHEMA_VERSION)
        self.assertTrue((backup / KEY_FILENAME).is_file())
        self.assertEqual(restore_database(backup, restore)["counts"], report["counts"])
        recovered = Store(restore)
        self.assertEqual(recovered.control.secret("links"), {"key": "test-private-value"})
        self.assertEqual(check_database(self.store.root / DB_FILENAME)["status"], "ok")
        (backup / KEY_FILENAME).write_text("changed", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "校验"):
            restore_database(backup, self.root / "invalid-copy")
        self.assertFalse((self.root / "invalid-copy").exists())

    def test_schema_upgrade_from_legacy_ddl_is_idempotent(self):
        import sqlite3
        root = self.root / "pre-admin-legacy"
        root.mkdir()
        with closing(sqlite3.connect(root / DB_FILENAME)) as db, db:
            db.executescript("""
                CREATE TABLE jobs (
                  id TEXT PRIMARY KEY,request_id TEXT UNIQUE NOT NULL,spec TEXT NOT NULL,state TEXT NOT NULL,
                  task_id TEXT,error TEXT,attempts INTEGER NOT NULL DEFAULT 0,created_at REAL NOT NULL,
                  updated_at REAL NOT NULL,next_at REAL NOT NULL
                );
            """)
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,0,?,?,?)",
                       ("old", "request", json.dumps(self.spec()), "succeeded", "cgt-old-001", None, 1, 1, 1))
        self.assertEqual(check_database(root / DB_FILENAME)["schema_version"], 0)
        migrated = Store(root)
        migrated.control.bootstrap("migration-admin", PASSWORD)
        migrated = Store(root)
        self.assertEqual(check_database(root / DB_FILENAME)["schema_version"], SCHEMA_VERSION)
        self.assertEqual(migrated.get("old")["task_id"], "cgt-old-001")
        self.assertIsNone(migrated.get("old")["customer_points"])
        self.assertTrue(migrated.control.login("migration-admin", PASSWORD)[0]["is_super_admin"])


if __name__ == "__main__":
    unittest.main()
