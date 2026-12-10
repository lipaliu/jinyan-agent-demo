from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from PIL import Image

from jinyan_backend.api import create_app
from jinyan_backend.runninghub import WHITE_MODEL
from jinyan_backend.console import restore_connections
from jinyan_backend.links import resolve
from jinyan_backend.store import Store
from jinyan_backend.worker import Worker


PASSWORD = "Offline-fixture-123"


class MockArk:
    ready = True

    def __init__(self):
        self.receipts = []
        self.status = "running"

    def check_key(self, key):
        self.test_key = key

    def create(self, payload):
        self.receipts.append(payload)
        return "cgt-jinyan-admin-fixture-" + str(len(self.receipts))

    def query(self, ident):
        return {"id": ident, "status": self.status, "usage": {"total_tokens": 125, "debug": "untrusted"}}


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.ark = MockArk()
        self.worker = Worker(self.store, self.ark, None)
        self.store.control.bootstrap("administrator", PASSWORD)
        self.user = self.store.control.create_user("creator-one", PASSWORD, "user")
        self.other = self.store.control.create_user("creator-two", PASSWORD, "user")
        self.app = create_app(self.worker, accounts=True)
        self.admin = self.login("administrator")
        self.creator = self.login("creator-one")
        self.second = self.login("creator-two")

    def login(self, name):
        client = self.app.test_client()
        answer = client.post("/api/account/login", json={"username": name, "password": PASSWORD})
        self.assertEqual(answer.status_code, 200, answer.json)
        self.assertIn("HttpOnly", answer.headers["Set-Cookie"])
        return client

    def spec(self):
        return {
            "request_id": str(uuid4()), "title": "离线复刻", "model": "seedance-2.5", "duration": 10,
            "garment": "米色夹克", "character": "虚构人物",
            "references": {"video": {"url": "https://media.example.org/test.mp4"}},
        }

    def settings(self, **values):
        original = self.store.control.settings()
        return self.admin.put("/api/admin/settings", json={"revision": original["revision"], **values})

    def image(self, client):
        file = BytesIO()
        Image.new("RGB", (320, 400), "red").save(file, "PNG")
        file.seek(0)
        answer = client.post("/api/scenes", data={"file": (file, "fixture.png")})
        self.assertEqual(answer.status_code, 201, answer.json)
        return answer.json["id"]

    def test_only_super_admin_can_grant_a_provider_reference_to_one_account(self):
        self.store.control.create_user("operator", PASSWORD, "admin")
        operator = self.login("operator")
        self.worker.relay = MockArk()
        url = "/api/admin/users/" + self.user["id"] + "/provider-assets"
        grant = {"provider": "toapis", "reference": "group-fixture-001", "enabled": True}
        spec = self.spec()
        spec["references"]["character"] = {
            "url": "https://media.example.org/portrait.jpg", "real_avatar_group_id": grant["reference"],
        }
        self.assertEqual(self.creator.post("/api/jobs", json=spec).status_code, 403)
        self.assertEqual(operator.put(url, json=grant).status_code, 403)
        self.assertEqual(self.admin.put(url, json=grant).status_code, 200)
        self.assertEqual(self.admin.get(url).json["items"], [{"provider": "toapis", "reference": grant["reference"]}])
        answer = self.creator.post("/api/jobs", json=spec)
        self.assertEqual(answer.status_code, 202, answer.json)
        self.assertEqual(self.store.get(answer.json["id"])["provider"], "toapis")
        self.assertEqual(self.second.get("/api/jobs/" + answer.json["id"]).status_code, 404)
        self.assertEqual(self.second.post("/api/jobs", json={**spec, "request_id": uuid4().hex}).status_code, 403)
        self.assertEqual(self.admin.put(url, json={**grant, "enabled": False}).status_code, 200)
        self.assertEqual(self.creator.post("/api/jobs", json={**spec, "request_id": uuid4().hex}).status_code, 403)
        self.assertEqual(self.creator.post("/api/jobs", json=spec).json["id"], answer.json["id"])

    def test_sessions_roles_ownership_and_idempotency(self):
        unsigned = self.app.test_client()
        self.assertEqual(unsigned.get("/").location, "/login")
        self.assertEqual(unsigned.get("/api/jobs").status_code, 401)
        self.assertEqual(self.creator.get("/api/admin/overview").status_code, 403)
        self.assertEqual(self.creator.get("/admin").status_code, 403)
        with self.admin.get("/admin") as response:
            self.assertEqual(response.status_code, 200)
        spec = self.spec()
        answer = self.creator.post("/api/jobs", json=spec)
        job_id = answer.json["id"]
        self.assertEqual(answer.status_code, 202)
        self.assertEqual(self.creator.post("/api/jobs", json=spec).json["id"], job_id)
        self.assertEqual(self.second.post("/api/jobs", json=spec).status_code, 409)
        self.assertEqual(self.second.get("/api/jobs").json["jobs"], [])
        for suffix in ("", "/video"):
            self.assertEqual(self.second.get(f"/api/jobs/{job_id}{suffix}").status_code, 404)
        for operation in ("cancel", "resume"):
            self.assertEqual(self.second.post(f"/api/jobs/{job_id}/{operation}", json={}).status_code, 404)
        self.assertEqual(self.creator.post(f"/api/jobs/{job_id}/reconcile", json={}).status_code, 403)
        self.assertEqual(self.admin.get("/api/admin/jobs").json["items"][0]["owner"], "creator-one")
        self.assertEqual(self.admin.get("/api/jobs").json["jobs"], [])

    def test_receipt_and_batch_status_are_scoped_to_the_request_owner(self):
        spec = self.spec()
        job = self.creator.post("/api/jobs", json=spec).json
        receipt = "/api/jobs/receipts/" + spec["request_id"]
        status = "/api/jobs/status?id=" + job["id"]
        self.assertEqual(self.creator.get(receipt).json["id"], job["id"])
        self.assertEqual(self.creator.get(status).json["jobs"][0]["id"], job["id"])
        self.assertEqual(self.second.get(receipt).status_code, 404)
        self.assertEqual(self.second.get(status).json["jobs"], [])
        self.assertEqual(self.admin.get(receipt).status_code, 404)
        self.assertEqual(self.creator.get("/api/jobs/status?id=bad").status_code, 400)

    def test_operator_can_see_queue_status_without_access_to_another_account_media_or_cancel(self):
        self.store.control.create_user("operator", PASSWORD, "admin")
        staff = self.login("operator")
        job = self.creator.post("/api/jobs", json=self.spec()).json
        path = "/api/jobs/" + job["id"]
        self.assertFalse(staff.get(path).json["can_cancel"])
        self.assertEqual(staff.post(path + "/cancel").status_code, 403)
        self.store.update(job["id"], "succeeded")
        self.assertIsNone(staff.get(path).json["video_url"])
        self.assertEqual(staff.get(path + "/video").status_code, 403)
        scene = self.image(self.creator)
        self.assertEqual(staff.get(f"/api/scenes/{scene}/image").status_code, 404)

    def test_runninghub_uncertain_receipt_requires_audited_super_admin_review(self):
        self.worker.runninghub = Mock(ready=True)
        original = self.store.create(
            str(uuid4()), {"model": WHITE_MODEL, "title": "原白模单", "duration": None, "references": {
                "video": {"url": "https://example.douyinvod.com/fixture.mp4"}}},
            owner=self.user["id"], provider="runninghub",
        )
        self.store.update(original["id"], "submit_unknown")
        receipt = "1234567890123456"
        self.worker.runninghub.query.return_value = {"id": receipt, "status": "running"}
        path = f"/api/jobs/{original['id']}/reconcile"
        self.assertEqual(self.creator.post(path, json={"task_id": receipt}).status_code, 403)
        self.assertEqual(self.admin.post(path, json={"task_id": receipt}).status_code, 400)
        payload = {"task_id": receipt, "evidence": "已核对提交时间及目标转换工作流"}
        self.assertEqual(self.admin.post(path, json=payload).json["task_id"], receipt)
        self.assertEqual(self.admin.post(path, json=payload).json["task_id"], receipt)
        self.worker.runninghub.query.assert_called_once_with(receipt)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operations WHERE action='runninghub_receipt_reconcile'").fetchone()[0], 1)

    def test_provider_account_binding_prevents_dispatch_after_an_unidentified_key_change(self):
        self.ark.key = "old-offline-key"
        job_id = self.creator.post("/api/jobs", json=self.spec()).json["id"]
        self.ark.key = "different-offline-key"
        self.worker.tick()
        record = self.store.get(job_id)
        self.assertEqual((record["state"], record["failure_code"]), ("queued", "provider_account_changed"))
        self.assertEqual(self.ark.receipts, [])
        self.ark.key = "old-offline-key"
        with self.store.connection() as db:
            db.execute("UPDATE jobs SET next_at=0 WHERE id=?", (job_id,))
        self.worker.tick()
        self.assertEqual(self.store.get(job_id)["state"], "provider_queued")

    def test_image_edit_is_persisted_and_owner_can_fetch_validated_result(self):
        with patch.dict("os.environ", {"JINYAN_SEEDREAM_MODEL": "seedream-fixture"}):
            self.app = create_app(self.worker, accounts=True)
        creator = self.login("creator-one")
        other = self.login("creator-two")
        image = BytesIO()
        Image.new("RGB", (320, 400), "red").save(image, "JPEG")
        raw_image = image.getvalue()
        request_id = str(uuid4())
        route = "/api/images/prepare/flat-lay?async=1"
        first = creator.post(route, data={"file": (BytesIO(raw_image), "source.jpg"), "request_id": request_id})
        self.assertEqual(first.status_code, 202, first.json)
        task = first.json
        again = creator.post(route, data={"file": (BytesIO(raw_image), "source.jpg"), "request_id": request_id})
        self.assertEqual(again.json["id"], task["id"])
        images = self.app.extensions["jinyan_image_jobs"]
        editor = Mock(return_value=BytesIO(raw_image))
        self.assertTrue(images.tick(editor))
        self.assertFalse(images.tick(editor))
        editor.assert_called_once()
        result = creator.get("/api/images/jobs/" + task["id"]).json
        self.assertEqual(result["state"], "succeeded")
        with creator.get(result["result_url"]) as preview:
            self.assertEqual(preview.data, raw_image)
        self.assertEqual(other.get(result["result_url"]).status_code, 404)
        self.assertIsNone(other.get("/api/images/jobs?operation=flat-lay").json["job"])
        with self.store.connection() as db:
            db.execute("UPDATE image_jobs SET state='running' WHERE id=?", (task["id"],))
        images.recover()
        self.assertEqual(creator.get("/api/images/jobs/" + task["id"]).json["state"], "succeeded")

    def test_cost_import_previews_conflicts_and_replays_without_extra_entries(self):
        job_id = self.creator.post("/api/jobs", json=self.spec()).json["id"]
        self.store.update(job_id, "provider_queued", task_id="cgt-jinyan-verify-invoice")
        header = "provider,task_id,amount_fen,evidence\n"
        item = "ark,cgt-jinyan-verify-invoice,1278,fixture receipt"
        unknown = "\nark,cgt-jinyan-missing,1,unmatched"
        route = "/api/admin/billing/import"
        self.assertEqual(self.admin.post(route, json={"csv": header + item, "apply": False}).json["items"][0]["status"], "new")
        self.assertEqual(self.admin.post(route, json={"csv": header + item + unknown, "apply": True}).status_code, 409)
        self.assertEqual(self.admin.post(route, json={"csv": header + item, "apply": True}).json["written"], 1)
        self.assertEqual(self.admin.post(route, json={"csv": header + item, "apply": True}).json["written"], 0)
        self.assertEqual(self.admin.post(route, json={"csv": header + item.replace("1278", "999"), "apply": True}).status_code, 409)
        self.assertEqual(len(self.admin.get(f"/api/admin/billing/{job_id}/evidence").json["items"]), 1)

    def test_scene_pagination_and_folder_archive_respect_ownership_and_revisions(self):
        route = "/api/scenes/folders"
        parent = self.creator.post(route, json={"name": "外景"}).json
        child = self.creator.post(route, json={"name": "棚拍", "parent_id": parent["id"]}).json
        path = f"{route}/{parent['id']}"
        changes = {"name": "外景拍摄", "revision": 0, "parent_id": None, "archived": False}
        self.assertEqual(self.creator.put(path, json={**changes, "parent_id": child["id"]}).status_code, 400)
        self.assertEqual(self.creator.put(path, json={**changes, "archived": True}).status_code, 400)
        self.assertEqual(self.second.put(path, json=changes).status_code, 404)
        self.assertEqual(self.creator.put(path, json=changes).json["revision"], 1)
        self.assertEqual(self.creator.put(path, json=changes).status_code, 409)
        for amount in range(41):
            self.store.add_asset({
                "id": uuid4().hex, "kind": "image", "name": f"布景 {amount:02}.png",
                "filename": f"scene-{amount}.png", "mime": "image/png", "size": 1, "metadata": {},
            }, scene=True, owner=self.user["id"], scene_folder=child["id"])
        page = f"/api/scenes?view=page&folder={child['id']}&q=布景"
        actual = self.creator.get(page).json
        self.assertEqual(len(actual["items"]), 40)
        self.assertEqual(actual["next_offset"], 40)
        self.assertEqual(len(self.creator.get(page + "&offset=40").json["items"]), 1)
        self.assertEqual(self.second.get(page).status_code, 404)
        leaf = self.creator.post(route, json={"name": "待归档"}).json
        leaf_route = f"{route}/{leaf['id']}"
        archived = self.creator.put(leaf_route, json={**leaf, "archived": True}).json
        self.assertTrue(archived["archived"])
        self.assertNotIn(leaf["id"], [folder["id"] for folder in self.creator.get("/api/scenes").json["folders"]])
        restored = self.creator.put(leaf_route, json={**archived, "archived": False}).json
        self.assertFalse(restored["archived"])
        actor = self.admin.get("/api/account/session").json["user"]["id"]
        response = self.admin.patch("/api/admin/users/" + actor, json={"role": "user", "enabled": True})
        self.assertEqual(response.status_code, 409)
        self.admin.patch("/api/admin/users/" + self.user["id"], json={"role": "user", "enabled": False})
        self.assertEqual(self.creator.get("/api/jobs").status_code, 401)

    def test_admin_directory_filters_pages_and_preserves_account_privacy(self):
        self.store.control.create_user("external-fixture", PASSWORD, "user", account_type="external")
        first = self.admin.get("/api/admin/users?page_size=2").json
        second = self.admin.get("/api/admin/users?page_size=2&page=2").json
        self.assertEqual(first["summary"], {"total": 4, "enabled": 4, "admins": 1, "external": 1})
        self.assertEqual(len({user["id"] for user in first["items"] + second["items"]}), 4)
        filtered = self.admin.get("/api/admin/users?q=EXTERNAL&role=user&account_type=external&status=enabled").json
        self.assertEqual([user["username"] for user in filtered["items"]], ["external-fixture"])
        self.assertEqual(self.admin.get("/api/admin/users?page_size=1000").status_code, 400)
        self.assertEqual(self.creator.get("/api/admin/users?page=1").status_code, 403)
        detail = self.admin.get("/api/admin/users/" + self.user["id"]).json
        self.assertTrue(detail["last_login_at"])
        self.assertEqual(detail["sessions"], 1)
        self.assertNotIn("password_hash", detail)

    def test_account_edits_check_revision_and_operator_and_audit_session_changes(self):
        member = "/api/admin/users/" + self.user["id"]
        staff = self.store.control.create_user("staff-operator", PASSWORD, "admin")
        staff_client = self.login("staff-operator")
        admin_id = self.admin.get("/api/account/session").json["user"]["id"]
        self.assertEqual(staff_client.post("/api/admin/users/" + admin_id + "/revoke-sessions", json={}).status_code, 403)
        self.assertEqual(self.admin.post(member + "/revoke-sessions", json={}).json, {"revoked": 1})
        self.assertEqual(self.creator.get("/api/jobs").status_code, 401)
        disabled = self.admin.patch(member, json={"role": "user", "enabled": False, "revision": 0})
        self.assertEqual(disabled.status_code, 200, disabled.json)
        self.assertEqual(disabled.json["revision"], 1)
        self.assertEqual(self.admin.patch(member, json={"role": "user", "enabled": True, "revision": 0}).status_code, 409)
        self.assertEqual(self.admin.get(member).json["enabled"], 0)
        events = self.admin.get("/api/admin/operations?kind=accounts&q=" + self.user["id"]).json["items"]
        self.assertTrue({"user_update", "user_sessions_revoke"} <= {event["action"] for event in events})
        self.assertEqual(staff_client.patch("/api/admin/users/" + staff["id"],
                                           json={"role": "admin", "enabled": False}).status_code, 403)

    def test_communication_lists_and_writes_avoid_overwriting_newer_edits(self):
        notice_id = self.admin.put("/api/admin/notices", json={"title": "新版公告", "body": "详情", "published": False}).json["id"]
        listing = self.admin.get("/api/admin/notices?status=draft&q=新版").json
        notice = listing["items"][0]
        update = {"id": notice_id, "title": "新版公告", "body": "详情", "published": True, "updated_at": notice["updated_at"]}
        self.assertEqual(self.admin.put("/api/admin/notices", json=update).status_code, 200)
        self.assertEqual(self.admin.put("/api/admin/notices", json=update).status_code, 409)
        self.creator.post("/api/feedback", json={"message": "发布验收反馈"})
        data = self.admin.get("/api/admin/feedback?status=open&q=creator-one").json
        feedback = data["items"][0]
        url = "/api/admin/feedback/" + feedback["id"]
        reply = {"reply": "已处理", "closed": True, "updated_at": feedback["updated_at"]}
        self.assertEqual(self.admin.patch(url, json=reply).status_code, 200)
        self.assertEqual(self.admin.patch(url, json=reply).status_code, 409)
        self.assertEqual(self.admin.get("/api/admin/feedback?status=closed").json["total"], 1)

    def test_audit_records_explain_legacy_access_and_search_by_label_or_title(self):
        job = self.creator.post("/api/jobs", json={**self.spec(), "title": "雪场片段复刻"}).json["id"]
        route = "/api/jobs/<job_id>"
        endpoint = "/api/admin/operations"
        self.assertEqual(self.admin.get("/api/jobs/" + job).status_code, 200)
        # The download action is an access attempt even while the result is unavailable.
        self.assertEqual(self.admin.get(f"/api/jobs/{job}/video?download=1").status_code, 404)
        for query, label, detail in (
            ("查看任务详情", "查看任务详情", route),
            ("下载成片", "请求下载成片", route + "/video?download=1"),
        ):
            records = self.admin.get(endpoint, query_string={"q": query, "kind": "tasks"}).json["items"]
            self.assertEqual(len(records), 1)
            event = records[0]
            self.assertEqual((event["action_label"], event["subject_name"], event["target_label"]),
                             (label, "雪场片段复刻", "任务编号"))
            self.assertEqual((event["action"], event["target"], event["detail"]), ("admin_job_access", job, detail))
        records = self.admin.get(endpoint, query_string={"q": "雪场片段", "kind": "tasks"}).json["items"]
        self.assertEqual({event["action_label"] for event in records}, {"查看任务详情", "请求下载成片"})
        self.assertEqual(self.creator.get(endpoint).status_code, 403)

    def test_audit_cursor_keeps_its_place_when_new_events_arrive(self):
        for index in range(53):
            self.store.control.log(self.user["id"], "request", "cursor-" + str(index))
        first = self.admin.get("/api/admin/operations?q=cursor-&kind=requests").json
        self.assertEqual(len(first["items"]), 50)
        self.store.control.log(self.user["id"], "request", "cursor-new")
        suffix = "&before=" + str(first["next_before"])
        second = self.admin.get("/api/admin/operations?q=cursor-&kind=requests" + suffix).json
        self.assertEqual([entry["target"] for entry in second["items"]], ["cursor-2", "cursor-1", "cursor-0"])
        self.assertIsNone(second["next_before"])

    def test_change_password_revokes_other_sessions(self):
        second_session = self.login("creator-one")
        self.assertEqual(self.creator.post("/api/account/password", json={
            "previous": "incorrect", "replacement": "Offline-Replacement!",
        }).status_code, 400)
        self.assertEqual(self.creator.post("/api/account/password", json={
            "previous": PASSWORD, "replacement": "Offline-Replacement!",
        }).status_code, 200)
        self.assertEqual(second_session.get("/api/jobs").status_code, 401)
        self.assertEqual(self.creator.get("/api/jobs").status_code, 200)
        self.assertEqual(self.app.test_client().post("/api/account/login", json={
            "username": "creator-one", "password": "Offline-Replacement!",
        }).status_code, 200)

    def test_sidebar_destinations_share_one_shell_and_keep_admin_access_checks(self):
        with self.admin.get("/") as response:
            shell = response.data
        self.assertTrue(b'id="creative-sidebar"' in shell and b'id="management-view"' in shell)
        for section in ("settings", "billing", "logs", "users", "announcements", "feedback"):
            route = "/admin/" + section
            with self.admin.get(route) as response:
                self.assertEqual(response.status_code, 200, route)
                self.assertTrue(response.data == shell, route + " did not return the workbench shell")
            self.assertEqual(self.creator.get(route).status_code, 403, route)
            with self.app.test_client().get(route) as response:
                self.assertEqual(response.location, "/login", route)
        with self.creator.get("/account") as response:
            self.assertTrue(response.data == shell)
        with self.app.test_client().get("/login") as response:
            self.assertTrue(b'id="login-form"' in response.data and b'id="creative-sidebar"' not in response.data)
        self.assertEqual(self.creator.get("/api/admin/billing").status_code, 403)

    def test_points_and_provider_cost_evidence_are_separate_and_idempotent(self):
        owner = self.user["id"]
        credits = "/api/admin/credits/" + owner
        addition = {"request_id": uuid4().hex, "delta": 18, "reason": "内部测试调增"}
        self.assertEqual(self.creator.get("/api/account/credits").json["balance"], 0)
        self.assertEqual(self.creator.post(credits, json=addition).status_code, 403)
        self.assertEqual(self.admin.post(credits, json=addition).json["balance"], 18)
        self.assertEqual(self.admin.post(credits, json=addition).json["balance"], 18)
        self.assertEqual(self.admin.post(credits, json={**addition, "delta": 10}).status_code, 409)
        self.assertEqual(self.admin.post(credits, json={
            **addition, "request_id": uuid4().hex, "delta": -19,
        }).status_code, 409)
        self.assertEqual(len(self.creator.get("/api/account/credits").json["entries"]), 1)
        self.assertEqual(self.second.get("/api/account/credits").json["balance"], 0)
        job = self.creator.post("/api/jobs", json=self.spec()).json["id"]
        route = "/api/admin/billing/" + job
        self.assertEqual(self.admin.put(route, json={"amount_fen": 17, "evidence": "账单条目01", "revision": 0}).status_code, 409)
        self.store.update(job, "provider_queued", task_id="cgt-verified-billing")
        pending = self.admin.get("/api/admin/billing").json
        self.assertIsNone(pending["totals"]["confirmed_fen"])
        self.assertEqual(pending["totals"]["pending"], 1)
        self.assertIsNone(pending["items"][0]["amount_fen"])
        self.store.record_usage(job, {"total_tokens": 145})
        proof = {"amount_fen": 0, "evidence": "供应商确认此单未计费", "revision": 0}
        self.assertEqual(self.admin.put(route, json=proof).json["revision"], 1)
        self.assertEqual(self.admin.put(route, json=proof).json["revision"], 1)
        self.assertEqual(self.admin.put(route, json={**proof, "amount_fen": 17}).status_code, 409)
        billing = self.admin.get("/api/admin/billing", query_string={"owner": owner}).json
        self.assertEqual(billing["totals"]["confirmed_fen"], 0)
        self.assertEqual(billing["totals"]["confirmed"], 1)
        self.assertEqual(billing["totals"]["pending"], 0)
        self.assertEqual(billing["items"][0]["provider_usage"], {"total_tokens": 145})
        self.assertEqual(self.creator.get("/api/account/credits").json["balance"], 18)

    def test_legacy_assets_and_jobs_attached_when_first_admin_is_created(self):
        with tempfile.TemporaryDirectory() as folder:
            legacy = Store(Path(folder))
            job = legacy.create("legacy-request-id", self.spec())
            legacy.add_asset({"id": "legacy-image", "kind": "image", "name": "image", "filename": "image.png",
                              "mime": "image/png", "size": 1, "metadata": {}}, scene=True)
            legacy.control.bootstrap("operator", PASSWORD)
            principal, _ = legacy.control.login("operator", PASSWORD)
            restored = Store(Path(folder))
            self.assertEqual(restored.get(job["id"])["owner_id"], principal["id"])
            self.assertEqual(restored.asset("legacy-image")["owner_id"], principal["id"])
            self.assertEqual(len(restored.scene_assets(owner=principal["id"])), 1)

    def test_private_and_shared_scene_assets(self):
        image_id = self.image(self.creator)
        self.assertEqual(self.second.get("/api/scenes").json["items"], [])
        self.assertEqual(self.second.get(f"/api/scenes/{image_id}/image").status_code, 404)
        spec = self.spec()
        spec["references"]["scene"] = {"upload_id": image_id}
        self.assertEqual(self.second.post("/api/jobs", json=spec).status_code, 400)
        self.assertEqual(self.admin.patch(f"/api/admin/scenes/{image_id}", json={"shared": True}).status_code, 200)
        with self.second.get(f"/api/scenes/{image_id}/image") as response:
            self.assertEqual(response.status_code, 200)
        receipt = self.second.post("/api/jobs", json=spec)
        self.assertEqual(receipt.status_code, 202)
        self.admin.patch(f"/api/admin/scenes/{image_id}", json={"shared": False})
        self.assertEqual(self.second.get(f"/api/scenes/{image_id}/image").status_code, 404)
        self.assertEqual(self.second.post("/api/jobs", json=spec).json["id"], receipt.json["id"])

    def test_scene_folders_and_edits_are_scoped_to_the_scene_owner(self):
        folder = self.creator.post("/api/scenes/folders", json={"name": "专用场景"}).json["id"]
        self.assertEqual(self.second.get("/api/scenes").json["folders"], [])
        self.assertEqual(self.second.post("/api/scenes/folders", json={"name": "专用场景"}).status_code, 201)
        self.assertEqual(self.second.post("/api/scenes/folders", json={"name": "子目录", "parent_id": folder}).status_code, 404)
        image = self.image(self.creator)
        route = f"/api/scenes/{image}"
        details = {"name": "测试场景", "folder_id": folder, "revision": 0}
        self.assertEqual(self.creator.put(route, json=details).status_code, 200)
        self.assertEqual(self.admin.patch(f"/api/admin/scenes/{image}", json={"shared": True}).status_code, 200)
        shared = self.second.get("/api/scenes").json["items"][0]
        self.assertFalse(shared["editable"])
        self.assertIsNone(shared["folder_id"])
        self.assertEqual(self.second.put(route, json={**details, "folder_id": None, "revision": 1}).status_code, 404)

    def test_new_tasks_snapshot_settings_and_preserve_original_receipt(self):
        self.assertEqual(self.settings(prompt="新任务使用这版模板", max_active=1, max_active_per_user=1).status_code, 200)
        spec = self.spec()
        first = self.creator.post("/api/jobs", json=spec).json["id"]
        second = self.creator.post("/api/jobs", json=self.spec()).json["id"]
        self.assertEqual(self.settings(prompt="更新后的模板", paused=True).status_code, 200)
        self.assertIsNone(self.store.next_job(self.store.control.settings()))
        self.assertEqual(self.creator.post("/api/jobs", json=self.spec()).status_code, 503)
        self.assertEqual(self.creator.post("/api/jobs", json=spec).json["id"], first)
        self.settings(paused=False)
        self.assertTrue(self.worker.tick())
        self.assertIn("新任务使用这版模板", self.ark.receipts[0]["content"][0]["text"])
        self.assertIsNone(self.store.next_job(self.store.control.settings()))
        self.assertEqual(self.store.get(second)["state"], "queued")
        self.store.update(first, "provider_queued")
        self.worker.poll(self.store.get(first))
        self.assertEqual(self.creator.get(f"/api/jobs/{first}").json["usage"], {"total_tokens": 125})
        self.assertEqual(self.settings(models=["seedance-2.0"], default_model="seedance-2.0").status_code, 200)
        self.assertEqual(self.creator.get("/api/config").json["default_model"], "seedance-2.0")
        self.assertEqual(self.creator.post("/api/jobs", json=self.spec()).status_code, 400)
        self.assertEqual(self.creator.post("/api/jobs", json=spec).json["id"], first)
        self.assertEqual(self.admin.put("/api/admin/settings", json={"revision": 1}).status_code, 409)

    def test_credentials_validation_encrypts_and_recovers_without_echoing(self):
        key = "offline-ark-secret-value"
        self.assertEqual(self.creator.post("/api/admin/connection/ark", json={"key": key, "save": True}).status_code, 403)
        self.assertEqual(self.admin.post("/api/admin/connection/ark", json={"key": key, "save": False}).status_code, 200)
        self.assertIsNone(self.store.control.secret("ark"))
        with patch("jinyan_backend.console.Ark", return_value=self.ark):
            saved = self.admin.post("/api/admin/connection/ark", json={"key": key, "save": True})
            self.assertEqual(saved.status_code, 200, saved.json)
            reopened = Worker(Store(Path(self.temp.name)), MockArk(), None)
            restore_connections(reopened)
            self.assertIs(reopened.ark, self.ark)
        self.assertNotIn(key.encode(), saved.data)
        self.assertNotIn(key.encode(), self.admin.get("/api/admin/overview").data)
        self.assertNotIn(key.encode(), (Path(self.temp.name) / "jinyan.sqlite3").read_bytes())
        self.assertEqual(reopened.store.control.secret("ark"), {"key": key})
        self.creator.post("/api/jobs", json=self.spec())
        self.assertEqual(self.admin.post("/api/admin/connection/ark", json={"key": key, "save": True}).status_code, 409)
        with patch("jinyan_backend.console.TosStorage.configure", return_value=Mock()) as TOS:
            payload = dict(bucket="test-private-bucket", region="cn-shanghai", access="offline-AK-12345",
                           secret="offline-SK-12345", save=True)
            self.assertEqual(self.admin.post("/api/admin/connection/tos", json=payload).status_code, 200)
            TOS.return_value.check_bucket.assert_called_once()

    def test_admin_default_output_and_preview_use_the_same_capabilities(self):
        current = self.admin.get("/api/admin/overview").json["settings"]
        updates = {"revision": current["revision"], "default_duration": 23,
                   "default_resolution": "1080p", "default_ratio": "16:9"}
        self.assertEqual(self.admin.put("/api/admin/settings", json={
            **updates, "default_model": "seedance-2.0",
        }).status_code, 400)
        reply = self.admin.put("/api/admin/settings", json=updates)
        self.assertEqual(reply.status_code, 200, reply.json)
        config = self.creator.get("/api/config").json
        self.assertEqual((config["default_duration"], config["default_resolution"], config["default_ratio"]),
                         (23, "1080p", "16:9"))
        preview = self.admin.post("/api/admin/settings/preview", json={
            "model": "seedance-2.5", "duration": 23, "resolution": "1080p", "ratio": "16:9", "audio": True,
        })
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertEqual((preview.json["duration"], preview.json["resolution"], preview.json["ratio"]),
                         (23, "1080p", "16:9"))
        self.assertEqual(self.ark.receipts, [])

    def test_template_example_validates_url_and_preserves_older_editor_payloads(self):
        path = "/api/admin/templates"
        sample = {"title": "运镜练习", "brief": "以中景缓慢推进", "model": "seedance-2.5",
                  "duration": 5, "audio": False, "enabled": True}
        self.assertEqual(self.admin.put(path, json={**sample, "example_url": "http://127.0.0.1/x.mp4"}).status_code, 400)
        self.assertEqual(self.admin.put(path, json={**sample, "example_url": "https://media.example.org/page"}).status_code, 400)
        url = "https://media.example.org/example.mp4?variant=2"
        created = self.admin.put(path, json={**sample, "example_url": url, "duration": 22,
                                             "resolution": "4k", "ratio": "1:1"})
        self.assertEqual(created.status_code, 200, created.json)
        template = self.creator.get("/api/templates").json["items"][0]
        self.assertEqual((template["example_url"], template["duration"]), (url, 22))
        ident = created.json["id"]
        self.assertEqual(self.admin.put(path, json={**sample, "id": ident}).status_code, 200)
        template = self.creator.get("/api/templates").json["items"][0]
        self.assertEqual((template["example_url"], template["resolution"], template["ratio"]), (url, "4k", "1:1"))
        self.assertEqual(self.admin.put(path, json={**sample, "id": ident, "example_url": ""}).status_code, 200)
        self.assertEqual(self.creator.get("/api/templates").json["items"][0]["example_url"], "")

    def test_templates_notices_feedback_diagnostics_and_link_bridge(self):
        saved = self.admin.put("/api/admin/templates", json={
            "title": "工作台模板", "brief": "运动风", "model": "seedance-2.5", "duration": 5,
            "audio": False, "enabled": True,
        })
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual(self.creator.get("/api/templates").json["items"][0]["duration"], 5)
        preview = self.admin.post("/api/admin/settings/preview", json={
            "model": "seedance-2.5", "duration": 10, "audio": False, "prompt": "预览",
        })
        self.assertIn("预览".encode("utf8"), preview.json["prompt"].encode("utf8"))
        self.assertEqual(self.ark.receipts, [])
        self.admin.put("/api/admin/notices", json={"title": "金颜更新", "body": "公告", "published": True})
        self.assertEqual(self.creator.get("/api/notices").json["items"][0]["title"], "金颜更新")
        failed = self.creator.get("/api/jobs/missing")
        ident = failed.headers["X-Request-Id"]
        self.assertEqual(self.second.post("/api/feedback", json={"message": "测试", "request_id": ident}).status_code, 404)
        feedback = self.creator.post("/api/feedback", json={"message": "我的任务加载失败", "request_id": ident})
        self.assertEqual(feedback.status_code, 201, feedback.json)
        self.admin.patch("/api/admin/feedback/" + feedback.json["id"], json={"reply": "已核对", "closed": True})
        self.assertEqual(self.creator.get("/api/feedback").json["items"][0]["state"], "closed")
        self.assertEqual(self.admin.get("/api/admin/operations", query_string={"q": ident}).json["items"][0]["action"],
                         "request")
        self.assertEqual(self.creator.post("/api/portraits", json={"label": "测试人物", "asset_id": "asset://photo-test"}).status_code, 200)
        self.assertEqual(self.second.get("/api/portraits").json["items"], [])
        url = "https://www.douyin.com/video/123"
        self.assertEqual(self.creator.post("/api/links/resolve", json={"url": url}).status_code, 403)
        self.settings(links_enabled=True)
        with patch("jinyan_backend.console.links.check_account"):
            self.assertEqual(self.admin.post("/api/admin/connection/links", json={
                "key": "offline-tikhub-key", "save": True,
            }).status_code, 200)
        with patch("jinyan_backend.console.links.resolve", return_value="https://v.douyinvod.com/reference.mp4") as call:
            self.assertEqual(self.creator.post("/api/links/resolve", json={"url": url}).status_code, 200)
            call.assert_called_once_with(url, "offline-tikhub-key")

    def test_resolver_only_sends_credentials_to_provider_and_uses_main_post(self):
        main_url = "https://v.douyinvod.com/main.mp4"
        response = Mock(status_code=200)
        response.iter_content.return_value = [json.dumps({"code": 200, "data": {
            "aweme_detail": {"aweme_id": "123", "video": {"play_addr": {"url_list": [main_url]}}},
            "recommend": {"video_url": "https://v.douyinvod.com/unrelated.mp4"},
        }}).encode()]
        with patch("jinyan_backend.links.requests.Session") as session:
            client = session.return_value.__enter__.return_value
            client.get.return_value.__enter__.return_value = response
            self.assertEqual(resolve("https://www.douyin.com/video/123", "offline-tikhub-key"), main_url)
            self.assertTrue(client.get.call_args.args[0].startswith("https://api.tikhub.io/"))
            self.assertFalse(client.get.call_args.kwargs["allow_redirects"])
            with self.assertRaises(ValueError):
                resolve("https://www.douyin.com/video/456", "offline-tikhub-key")

    def test_tikhub_account_check_precedes_credential_save(self):
        key = "offline-tikhub-account-key"
        path = "/api/admin/connection/links"
        with patch("jinyan_backend.links.requests.Session") as session:
            client = session.return_value.__enter__.return_value
            response = client.get.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [b'{"code":200,"user_data":{"account_disabled":true}}']
            self.assertEqual(self.admin.post(path, json={"key": key, "save": True}).status_code, 400)
            self.assertIsNone(self.store.control.secret("links"))
            response.iter_content.return_value = [b'{"code":200,"user_data":{"is_active":true}}']
            self.assertEqual(self.admin.post(path, json={"key": key, "save": False}).status_code, 200)
            self.assertIsNone(self.store.control.secret("links"))
            saved = self.admin.post(path, json={"key": key, "save": True})
            self.assertEqual(saved.status_code, 200, saved.json)
            self.assertNotIn(key.encode(), saved.data)
            self.assertEqual(self.store.control.secret("links"), {"key": key})
            self.assertEqual(client.get.call_args.args,
                             ("https://api.tikhub.io/api/v1/tikhub/user/get_user_info",))


if __name__ == "__main__":
    unittest.main()
