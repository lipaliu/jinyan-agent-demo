from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import requests
from PIL import Image

from jinyan_backend.api import create_app
from jinyan_backend.links import ShareResolver, resolve, share_address
from jinyan_backend.media import MIB, MediaError, TosStorage
from jinyan_backend.runninghub import RunningHub, WHITE_MODEL
from jinyan_backend.seedance import Ark, ArkError, create_payload
from jinyan_backend.store import Store
from jinyan_backend.toapis import ToApis
from jinyan_backend.worker import Worker


class StubArk:
    ready = True

    def __init__(self, clip):
        self.clip = clip
        self.receipts = []
        self.status = "queued"
        self.error = None
        self.fail_download = False

    def create(self, payload):
        self.receipts.append(payload)
        if self.error:
            raise self.error
        return "cgt-test-001"

    def query(self, task_id):
        assert task_id == "cgt-test-001"
        return {"status": self.status, "content": {"video_url": "https://files.volces.com/result.mp4"}}

    def download(self, url, target):
        if self.fail_download:
            raise ArkError("下载暂不可用", retryable=True)
        target.write_bytes(self.clip)


class BackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as fixtures:
            clip = Path(fixtures) / "sample.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=720x1280:rate=24",
                 "-threads", "2", "-t", "10", "-pix_fmt", "yuv420p", "-c:v", "libx264", str(clip)],
                check=True, capture_output=True,
            )
            cls.clip = clip.read_bytes()
        image = BytesIO()
        Image.new("RGB", (320, 400), "red").save(image, "PNG")
        cls.image = image.getvalue()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.ark = StubArk(self.clip)
        self.worker = Worker(self.store, self.ark, None, poll_seconds=0)
        self.app = create_app(self.worker, accounts=False)
        self.client = self.app.test_client()
        self.spec = {
            "request_id": str(uuid4()), "title": "测试复刻", "model": "seedance-2.5",
            "duration": 10, "audio": False, "grain": True,
            "garment": "蓝色外套", "character": "短发", "lock_hair": True,
            "body": {"height": 168, "weight": 49}, "pose": "转身",
            "scene": "雪景", "accessories": ["帽子"],
            "references": {"video": {"url": "https://media.example.org/reference.mp4"}},
        }

    def submit(self):
        reply = self.client.post("/api/jobs", json=self.spec)
        self.assertEqual(reply.status_code, 202, reply.json)
        return reply.json["id"]

    def upload(self, kind, data, name):
        return self.client.post("/api/assets", data={"kind": kind, "file": (BytesIO(data), name)})

    def make_result(self, size, duration):
        path = Path(self.temp.name) / "expected-result.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", f"color=size={size}:rate=24",
             "-t", str(duration), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
             "-threads", "2", str(path)],
            check=True, capture_output=True, timeout=30,
        )
        return path.read_bytes()

    def test_share_preview_and_job_use_same_resolved_media(self):
        self.worker.share_resolver = ShareResolver("fixture-key")
        share = "https://v.douyin.com/work/"
        media = "https://example.douyinvod.com/reference.mp4"
        with patch("jinyan_backend.links.resolve", return_value=media) as resolve:
            parsed = self.client.post("/api/links/resolve", json={"url": f"打开抖音 {share}，看看视频。"})
            self.assertEqual(parsed.json, {"share_url": share, "url": media})
            self.spec["references"]["video"] = {"share_url": share}
            job = self.submit()
            self.worker.tick()
            self.assertEqual(self.store.get(job)["state"], "provider_queued")
            self.assertEqual(self.ark.receipts[0]["content"][1]["video_url"]["url"], media)
            resolve.assert_called_once_with(share, "fixture-key")

    def test_missing_or_failed_link_provider_does_not_submit_to_ark(self):
        self.worker.share_resolver = ShareResolver("")
        share = "https://xhslink.cn/o/abc"
        self.spec["references"]["video"] = {"share_url": share}
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 503)
        self.assertEqual(self.client.post("/api/links/resolve", json={"url": "https://example.org/video"}).status_code, 400)
        self.worker.share_resolver = ShareResolver("fixture-key")
        job = self.submit()
        with patch("jinyan_backend.links.resolve", side_effect=ValueError("解析失败")):
            self.worker.tick()
        self.assertEqual(self.store.get(job)["state"], "failed")
        self.assertIn("本地上传", self.store.get(job)["error"])
        self.assertEqual(self.ark.receipts, [])

    def test_douyin_parser_accepts_the_observed_mp4_cdn(self):
        share = "https://www.iesdouyin.com/share/video/12345/"
        media = "https://v5-dy-ov-experiment.zjcdn.com/media/file.mp4"
        result = {"code": 200, "data": {"aweme_detail": {
            "aweme_id": "12345", "video": {"play_addr_h264": {"url_list": [media]}},
        }}}
        with patch("jinyan_backend.links.requests.Session") as session:
            http = session.return_value.__enter__.return_value
            response = http.get.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [json.dumps(result).encode()]
            self.assertEqual(resolve(share, "fixture-key"), media)
            self.assertEqual(http.get.call_args.kwargs["params"], {"share_url": share})

    def test_xiaohongshu_and_kuaishou_resolve_only_the_matching_primary_video(self):
        note = "a01234567890a01234567890"
        cases = (
            ("https://www.xiaohongshu.com/explore/" + note, "https://media.xhscdn.com/primary.mp4",
             {"note_card": {"note_id": note, "type": "video", "video": {
                 "media": {"stream": [{"masterUrl": "https://media.xhscdn.com/primary.mp4"}]},
             }}, "recommend": {"video_url": "https://media.xhscdn.com/other.mp4"}},
             {"note_card": {"note_id": note, "type": "normal"}}),
            ("https://www.kuaishou.com/short-video/fixture", "https://media.kwaicdn.com/primary.mp4",
             {"photo": {"photoId": "fixture", "photoUrl": "https://media.kwaicdn.com/primary.mp4"},
              "recommendations": [{"video_url": "https://media.kwaicdn.com/other.mp4"}]},
             {"photo": {"photoId": "different", "photoUrl": "https://media.kwaicdn.com/other.mp4"}}),
        )
        for share, media, good, bad in cases:
            with self.subTest(share=share), patch("jinyan_backend.links.requests.Session") as session:
                http = session.return_value.__enter__.return_value
                response = http.get.return_value.__enter__.return_value
                response.status_code = 200
                response.iter_content.return_value = [json.dumps({"code": 200, "data": good}).encode()]
                self.assertEqual(resolve(share, "fixture-key"), media)
                response.iter_content.return_value = [json.dumps({"code": 200, "data": bad}).encode()]
                with self.assertRaises(ValueError):
                    resolve(share, "fixture-key")

    def test_legacy_tikhub_wrappers_select_a_single_video_post(self):
        note_url = "https://xhslink.cn/o/abc"
        douyin_url = "https://www.douyin.com/video/12345"
        photo_post = {"aweme_id": "12345", "images": [{}],
                      "video": {"play_addr": {"url_list": ["https://v.douyinvod.com/photo.mp4"]}}}
        with patch("jinyan_backend.links.requests.Session") as session:
            http = session.return_value.__enter__.return_value
            response = http.get.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [json.dumps({"code": 200, "data": {"items": [
                {"note": {"note_id": "f71f980dde31111111111111", "type": "video", "video_info_v2": {
                    "media": {"stream": {"h264": [{"master_url": "//sns-video.xhscdn.com/source.mp4"}]}},
                }}},
            ]}}).encode()]
            self.assertEqual(resolve(note_url, "fixture-key"), "https://sns-video.xhscdn.com/source.mp4")
            response.iter_content.return_value = [json.dumps({"code": 200, "data": {"aweme_details": [
                {**photo_post, "images": [], "video": {"play_addr_h264": "https://v.douyinvod.com/main.mp4"}},
                {**photo_post, "aweme_id": "98765"},
            ]}}).encode()]
            self.assertEqual(resolve(douyin_url, "fixture-key"), "https://v.douyinvod.com/main.mp4")
            response.iter_content.return_value = [json.dumps({"code": 200, "data": {"aweme_detail": photo_post}}).encode()]
            with self.assertRaisesRegex(ValueError, "单条视频"):
                resolve(douyin_url, "fixture-key")
    def test_existing_http_share_text_keeps_query_on_https(self):
        self.assertEqual(share_address("打开 http://xhslink.cn/o/abc?from=app#tip，看看视频"),
                         "https://xhslink.cn/o/abc?from=app")
        with self.assertRaises(ValueError):
            share_address("http://example.org/unknown")

    def test_three_character_views_are_the_same_identity_in_payload(self):
        refs = self.spec["references"]
        refs.update(garment={"url": "https://media.example.org/garment.png"},
                    character_side={"asset_id": "asset-side"})
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 400)
        refs["character"] = {"asset_id": "asset://asset-front"}
        refs["character_three_quarter"] = {"asset_id": "asset-side"}
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 400)
        refs["character_three_quarter"] = {"asset_id": "asset-angle"}
        job = self.submit()
        self.worker.tick()
        self.assertEqual(self.store.get(job)["state"], "provider_queued")
        content = self.ark.receipts[0]["content"]
        self.assertIn("图片2、图片3、图片4均为同一位目标人物", content[0]["text"])
        self.assertEqual([item["image_url"]["url"] for item in content[3:]],
                         ["asset://asset-front", "asset://asset-side", "asset://asset-angle"])

    def test_runninghub_white_model_archives_and_feeds_seedance_after_restart(self):
        self.ark.ready = False
        runninghub = Mock(spec=RunningHub, ready=True)
        runninghub.upload_video.return_value = 'uploaded.mp4'
        runninghub.create.return_value = '2100619095136890882'
        runninghub.query.return_value = {'status': 'succeeded', 'content': {'video_url': 'https://cdn.runninghub.cn/model.mp4'}}
        runninghub.download.side_effect = lambda _, destination: destination.write_bytes(self.clip)
        self.worker.runninghub = runninghub
        video = self.upload('video', self.clip, '源视频.mp4').json
        payload = {'video': {'upload_id': video['id']}, 'request_id': str(uuid4()), 'title': '源视频转白模'}
        white_url = '/api/white-model/jobs'
        response = self.client.post(white_url, json=payload)
        self.assertEqual(response.status_code, 202, response.json)
        self.assertTrue(response.json['white_model'])
        ident = response.json['id']
        self.assertEqual(self.client.post(white_url, json=payload).json['id'], ident)
        self.assertFalse(self.worker.tick('seedance'))
        self.assertTrue(self.worker.tick(WHITE_MODEL))
        runninghub.create.assert_called_once_with('uploaded.mp4')
        restored = Worker(self.store, self.ark, None, poll_seconds=0, runninghub=runninghub)
        restored.recover()
        restored.tick(WHITE_MODEL)
        restored.tick(WHITE_MODEL)
        after = self.client.get(f'/api/jobs/{ident}').json
        self.assertEqual(after['state'], 'succeeded')
        self.assertEqual(after['task_id'], '2100619095136890882')
        with self.client.get(after['download_url']) as download:
            self.assertEqual(download.data, self.clip)
        self.ark.ready = True
        self.worker.storage = Mock()
        self.worker.storage.stage.return_value = 'https://media.example.org/model.mp4'
        self.spec['references']['video'] = {'white_job_id': ident}
        seedance_job = self.submit()
        self.assertFalse(self.worker.tick(WHITE_MODEL))
        self.worker.tick('seedance')
        self.worker.storage.stage.assert_called_once_with(self.store.output(ident), 'video/mp4')
        self.assertEqual(self.store.get(seedance_job)['state'], 'provider_queued')

    def test_runninghub_ambiguous_submission_is_not_replayed(self):
        self.worker.runninghub = Mock(spec=RunningHub, ready=True)
        self.worker.runninghub.create.side_effect = ArkError('连接超时', uncertain=True)
        uploaded = self.upload('video', self.clip, '源视频.mp4').json
        payload = {'video': {'upload_id': uploaded['id']}, 'request_id': str(uuid4())}
        job = self.client.post('/api/white-model/jobs', json=payload).json
        self.assertTrue(self.worker.tick(WHITE_MODEL))
        self.assertEqual(self.store.get(job['id'])['state'], 'submit_unknown')
        self.worker.recover()
        self.assertFalse(self.worker.tick(WHITE_MODEL))
        self.worker.runninghub.create.assert_called_once()
        invalid = self.client.post('/api/white-model/jobs', json={**payload, 'video': {'url': 'https://media.example.org/a.mp4'}})
        self.assertEqual(invalid.status_code, 400)

    def test_runninghub_wire_uses_existing_mira_application_and_input_field(self):
        http = Mock()
        with patch.dict('os.environ', {'JINYAN_RUNNINGHUB_WHITE_APP_ID': '2100619095136890881',
                                      'JINYAN_RUNNINGHUB_WHITE_NODE_ID': '85', 'JINYAN_RUNNINGHUB_WHITE_VIDEO_FIELD': 'file'}):
            client = RunningHub('fixture-key', http=http)
        response = http.post.return_value
        response.status_code = 200
        response.json.side_effect = [
            {'code': 0, 'data': {'fileName': 'runninghub/input.mp4'}},
            {'taskId': '2100619095136890882'},
            {'taskId': '2100619095136890882', 'status': 'SUCCESS', 'results': [
                {'url': 'https://rh-images-1252422369.cos.ap-beijing.myqcloud.com/poster.png'},
                {'url': 'https://rh-images-1252422369.cos.ap-beijing.myqcloud.com/white.mp4'}]},
        ]
        path = Path(self.temp.name) / 'fixture.mp4'
        path.write_bytes(self.clip)
        uploaded = client.upload_video(path, 'video/mp4')
        self.assertTrue(http.post.call_args.args[0].endswith('/media/upload/binary'))
        self.assertIn(b'name="file"', b''.join(http.post.call_args.kwargs['data']))
        task_id = client.create(uploaded)
        self.assertTrue(http.post.call_args.args[0].endswith('/run/ai-app/2100619095136890881'))
        self.assertEqual(http.post.call_args.kwargs['json']['nodeInfoList'], [
            {'nodeId': '85', 'fieldName': 'file', 'fieldValue': 'runninghub/input.mp4', 'description': 'file'}])
        result = client.query(task_id)
        self.assertTrue(http.post.call_args.args[0].endswith('/query'))
        self.assertEqual(result['status'], 'succeeded')
        self.assertTrue(result['content']['video_url'].endswith('/white.mp4'))

    def test_image_preparation_sends_correct_inputs_and_returns_image(self):
        self.ark.key = "fixture-key"
        with patch.dict("os.environ", {"JINYAN_SEEDREAM_MODEL": "fixture-seedream"}):
            client = create_app(self.worker, accounts=False).test_client()
        provider_reply = {"data": [{"b64_json": b64encode(self.image).decode()}]}
        with patch.object(Ark, "request", return_value=provider_reply) as send:
            for action in ("flat-lay", "try-on", "scene-cleanup"):
                form = {"file": (BytesIO(self.image), "reference.png")}
                if action == "try-on":
                    form.update(body=(BytesIO(self.image), "body.png"), height="170", weight="54")
                reply = client.post(f"/api/images/prepare/{action}", data=form)
                self.assertEqual(reply.status_code, 200, reply.json)
                self.assertEqual(Image.open(BytesIO(reply.data)).format, "JPEG")
                method, route, payload = send.call_args.args
                self.assertEqual((method, route, payload["model"]), ("POST", "/images/generations", "fixture-seedream"))
                if action == "try-on":
                    self.assertEqual(len(payload["image"]), 2)
                    self.assertIn("170 cm、体重 54 kg", payload["prompt"])
                else:
                    self.assertTrue(payload["image"].startswith("data:image/png;base64,"))
            self.assertEqual(send.call_count, 3)

    def test_relay_generation_uploads_references_and_archives_through_original_channel(self):
        legacy = self.submit()
        self.worker.tick()
        self.assertEqual(self.store.get(legacy)["provider"], "ark")
        self.ark.ready = False
        transport = Mock()
        transport.request.side_effect = [
            Mock(status_code=200, json=Mock(return_value={"data": {"url": "https://files.toapis.cn/input.mp4"}})),
            Mock(status_code=200, json=Mock(return_value={"data": {"url": "https://files.toapis.cn/outfit.png"}})),
            Mock(status_code=201, json=Mock(return_value={"id": "tsk_vid_new"})),
            Mock(status_code=200, json=Mock(return_value={"status": "in_progress"})),
            *[Mock(status_code=200, json=Mock(return_value={
                "status": "completed", "result": {"data": [{"url": "https://files.toapis.cn/final.mp4"}]},
            })) for _ in range(2)],
        ]
        download = MagicMock()
        download.__enter__.return_value.status_code = 200
        result = self.make_result("854x480", 12)
        download.__enter__.return_value.iter_content.return_value = [result]
        transport.get.return_value = download
        self.worker.relay = ToApis("test-key", transport)
        self.assertTrue(self.client.get("/api/config").json["local_video_ready"])
        self.assertEqual(self.client.post("/api/config/ark", json={"key": "anotherkey"}).status_code, 409)
        self.spec.update(request_id=str(uuid4()), duration=12, resolution="480p", ratio="16:9")
        self.spec["references"] = {
            "video": {"upload_id": self.upload("video", self.clip, "ref.mp4").json["id"]},
            "garment": {"upload_id": self.upload("image", self.image, "outfit.png").json["id"]},
            "character": {"url": "https://media.example.org/person.png", "real_avatar_group_id": "group_123"},
        }
        job = self.submit()
        self.worker.tick()
        payload = transport.request.call_args_list[2].kwargs["json"]
        self.assertEqual(payload["model"], "seedance-2-5")
        self.assertEqual((payload["duration"], payload["resolution"], payload["aspect_ratio"]), (12, "480p", "16:9"))
        self.assertIn("16:9 画幅", payload["prompt"])
        self.assertEqual(payload["client_business_id"], self.spec["request_id"])
        self.assertEqual(payload["video_with_roles"][0]["role"], "reference_video")
        self.assertEqual(payload["image_with_roles"][1]["real_avatar_group_id"], "group_123")
        self.assertEqual(self.store.get(job)["provider"], "toapis")
        self.assertEqual(self.store.get(legacy)["state"], "provider_queued")
        self.worker.tick()
        self.assertEqual(self.store.get(job)["state"], "running")
        self.worker.tick()
        self.worker.tick()
        self.assertEqual(self.store.get(job)["state"], "succeeded")
        self.assertEqual(self.store.output(job).read_bytes(), result)
        self.assertEqual(transport.request.call_count, 5)
        self.assertNotIn("headers", transport.get.call_args.kwargs)

    def test_relay_reconciles_by_business_id_without_submitting_again(self):
        transport = Mock()
        relay = ToApis("test-key", transport)
        self.worker.relay = relay
        self.spec["model"] = "seedance-2.0"
        transport.request.side_effect = [
            requests.Timeout(),
            Mock(status_code=200, json=Mock(return_value={
                "id": "tsk_vid_original", "client_business_id": self.spec["request_id"],
                "model": "seedance-2", "status": "queued", "created_at": time.time(),
            })),
        ]
        job = self.submit()
        self.worker.tick()
        self.assertEqual(self.store.get(job)["state"], "submit_unknown")
        self.assertFalse(self.worker.tick())
        result = self.client.post(f"/api/jobs/{job}/reconcile", json={})
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(result.json["task_id"], "tsk_vid_original")
        self.assertEqual(transport.request.call_args.args,
                         ("GET", relay.base_url + relay.task_path + "/" + self.spec["request_id"]))

    def test_body_profile_is_saved_and_reaches_seedance_and_try_on(self):
        body = {"height": 168, "weight": 49, "preset_id": "hourglass",
                "shoulder": 0.3, "bust": 0.78, "waist": 0.24, "hip": 0.8}
        self.spec["body"] = body
        self.spec["references"]["garment"] = {"url": "https://media.example.org/fitting.jpg"}
        self.spec["garment_fitting"] = True
        job = self.submit()
        saved = json.loads(self.store.get(job)["spec"])
        self.assertEqual(saved["body"], body)
        self.worker.tick()
        video_prompt = self.ark.receipts[0]["content"][0]["text"]
        self.assertIn("参考服装款式、贴合和目标人物体型轮廓", video_prompt)

        self.ark.key = "fixture-key"
        with patch.dict("os.environ", {"JINYAN_SEEDREAM_MODEL": "fixture-seedream"}):
            client = create_app(self.worker, accounts=False).test_client()
        result = {"data": [{"b64_json": b64encode(self.image).decode()}]}
        with patch.object(Ark, "request", return_value=result) as send:
            with client.post("/api/images/prepare/try-on", data={
                "file": (BytesIO(self.image), "garment.png"), "body": (BytesIO(self.image), "body.png"),
                "profile": json.dumps(body),
            }) as reply:
                self.assertEqual(reply.status_code, 200)
            image_payload = send.call_args.args[2]
            self.assertEqual(len(image_payload["image"]), 2)
        for prompt in (video_prompt, image_payload["prompt"]):
            for cue in ("身高 168 cm、体重 49 kg", "沙漏 S 型体型", "肩宽偏窄（相对值 30%）",
                        "胸部轮廓偏饱满（相对值 78%）", "腰部轮廓偏纤细（相对值 24%）",
                        "臀部轮廓偏圆润（相对值 80%）"):
                self.assertIn(cue, prompt)

    def test_body_profile_invalid_controls_do_not_create_a_job(self):
        for field, invalid in (("shoulder", True), ("hip", 1.01), ("bust", "0.7"), ("preset_id", ["pear"])):
            with self.subTest(field=field):
                self.spec["body"] = {"height": 168, "weight": 49, field: invalid}
                self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 400)
        self.assertEqual(self.client.get("/api/jobs").json["jobs"], [])

    def test_workspace_routes_and_filtered_history(self):
        for url in ("/", "/trending", "/atlas", "/history", "/scenes", "/people"):
            with self.client.get(url) as response:
                self.assertEqual(response.status_code, 200, url)
                self.assertIn(b"workspace.js", response.data)
        with self.client.get("/atlas.js") as response:
            self.assertEqual(response.status_code, 200)
        self.spec["title"] = "雪地巷口"
        first = self.submit()
        self.store.update(first, "succeeded", task_id="cgt-snow-test")
        self.spec["request_id"] = str(uuid4())
        self.spec["title"] = "室内暖灯"
        last = self.submit()
        self.store.update(last, "submit_unknown")
        self.assertEqual([row["id"] for row in self.client.get("/api/jobs?status=attention").json["jobs"]], [last])
        self.assertEqual([row["id"] for row in self.client.get("/api/jobs?q=雪地").json["jobs"]], [first])
        self.assertEqual([row["id"] for row in self.client.get("/api/jobs?q=cgt-snow").json["jobs"]], [first])
        self.assertEqual(self.client.get("/api/jobs?status=invalid").status_code, 400)

    def test_scene_folders_and_edits_preserve_the_original_reference(self):
        response = self.client.post("/api/scenes/folders", json={"name": "雪景"})
        self.assertEqual(response.status_code, 201)
        folder = response.json
        self.assertEqual(self.client.post("/api/scenes/folders", json={"name": "雪景"}).status_code, 409)
        child = self.client.post("/api/scenes/folders", json={"name": "酒店", "parent_id": folder["id"]})
        self.assertEqual(child.status_code, 201)

        uploaded = self.client.post("/api/scenes", data={
            "file": (BytesIO(self.image), "雪地.png"), "folder_id": child.json["id"],
        })
        self.assertEqual(uploaded.status_code, 201)
        scene = uploaded.json
        self.assertEqual(scene["folder_id"], child.json["id"])
        edit_url = "/api/scenes/" + scene["id"]
        details = {"name": "雪夜酒店", "description": "暖光窗边", "folder_id": folder["id"], "revision": scene["revision"]}
        updated = self.client.put(edit_url, json=details)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json["image_url"], scene["image_url"])
        self.assertEqual(updated.json["folder_id"], folder["id"])
        self.assertEqual(self.client.put(edit_url, json=details).status_code, 409)
        with self.client.get(scene["image_url"]) as image:
            self.assertEqual(image.data, self.image)

        reopened = create_app(Worker(Store(self.store.root), self.ark, None), accounts=False).test_client()
        library = reopened.get("/api/scenes").json
        self.assertEqual(library["items"], [updated.json])
        self.assertEqual({item["id"] for item in library["folders"]}, {folder["id"], child.json["id"]})
        self.assertEqual(reopened.post("/api/scenes", data={
            "file": (BytesIO(self.image), "未知.png"), "folder_id": "0" * 32,
        }).status_code, 404)
        self.assertEqual(reopened.get("/api/scenes").json["items"], [updated.json])

    def test_scene_library_persists_and_binds_original_image(self):
        response = self.client.post("/api/scenes", data={"file": (BytesIO(self.image), "雪地.png")})
        self.assertEqual(response.status_code, 201, response.json)
        scene = response.json
        self.assertEqual(scene["name"], "雪地")
        self.assertEqual(self.client.get("/api/scenes").json["items"], [scene])
        with self.client.get(scene["image_url"]) as image:
            self.assertEqual(image.data, self.image)
            self.assertEqual(image.mimetype, "image/png")
        reopened = create_app(Worker(Store(self.store.root), self.ark, None), accounts=False).test_client()
        self.assertEqual(reopened.get("/api/scenes").json["items"], [scene])
        self.spec["references"]["scene"] = {"upload_id": scene["id"]}
        self.submit()
        self.worker.tick()
        data_url = self.ark.receipts[0]["content"][-1]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/png;base64,"))
        self.assertEqual(self.upload("image", self.image, "ordinary.png").status_code, 201)
        self.assertEqual(len(self.client.get("/api/scenes").json["items"]), 1)

    def test_storage_config_checks_bucket_and_never_exposes_credentials(self):
        endpoint = "/api/config/tos"
        payload = {"bucket": "jinyan-test", "access": "dummy-access-123", "secret": "dummy-secret-123", "token": "dummy-token"}
        with patch("jinyan_backend.api.TosStorage.configure") as setup:
            storage = setup.return_value
            storage.check_bucket.side_effect = ValueError("bucket unavailable")
            self.assertEqual(self.client.post(endpoint, json=payload).status_code, 400)
            self.assertFalse(self.client.get("/api/config").json["local_video_ready"])
            storage.check_bucket.side_effect = None
            response = self.client.post(endpoint, json=payload)
            self.assertEqual(response.status_code, 200, response.json)
            self.assertTrue(response.json["local_video_ready"])
            for name in ("access", "secret", "token"):
                self.assertNotIn(payload[name], response.get_data(as_text=True))
            setup.assert_called_with(
                payload["bucket"], payload["access"], payload["secret"], token=payload["token"], region="cn-beijing",
            )
            self.assertEqual(self.client.post(endpoint, json=payload).status_code, 409)
            self.assertEqual(setup.call_count, 2)

    def test_shanghai_bucket_uses_the_public_endpoint_and_reference_prefix(self):
        with patch("tos.TosClientV2") as create_client:
            storage = TosStorage.configure("existing-bucket", "dummy-access", "dummy-secret", region="cn-shanghai")
            self.assertEqual(create_client.call_args.args[2:], ("tos-cn-shanghai.volces.com", "cn-shanghai"))
            self.assertEqual(create_client.call_count, 1)
            self.assertIs(storage.client, storage.signer)
            clip = Path(self.temp.name) / "smoke.mp4"
            clip.write_bytes(self.clip)
            storage.check_bucket()
            storage.stage(clip, "video/mp4")
            storage.client.head_bucket.assert_called_once_with("existing-bucket")
            self.assertEqual(storage.client.put_object.call_args.args[:2],
                             ("existing-bucket", "jinyan/references/smoke.mp4"))
            self.assertEqual(storage.signer.pre_signed_url.call_args.args[1:],
                             ("existing-bucket", "jinyan/references/smoke.mp4"))
            with self.assertRaisesRegex(MediaError, "公网签名"):
                TosStorage.configure("existing-bucket", "dummy-access", "dummy-secret", region="cn-shanghai", internal=True)

    def test_storage_form_passes_the_selected_region(self):
        result = self.client.post("/api/config/tos", json={
            "bucket": "existing-bucket", "access": "dummy-access", "secret": "dummy-secret", "region": "cn-wrong",
        })
        self.assertEqual(result.status_code, 400)
        self.assertIn("TOS 地域", result.json["error"])
        self.assertFalse(self.client.get("/api/config").json["local_video_ready"])
        with patch("tos.TosClientV2") as create_client:
            result = self.client.post("/api/config/tos", json={
                "bucket": "existing-bucket", "access": "dummy-access", "secret": "dummy-secret", "region": "cn-shanghai",
            })
            self.assertEqual(result.status_code, 200, result.json)
            self.assertTrue(result.json["local_video_ready"])
            self.assertEqual(create_client.call_args.args[2:], ("tos-cn-shanghai.volces.com", "cn-shanghai"))

    def test_history_cursor_avoids_duplicates_when_new_job_arrives(self):
        for index in range(53):
            self.store.create(str(uuid4()), {**self.spec, "title": f"测试 {index}"})
        result = self.client.get("/api/jobs").json
        self.assertEqual(len(result["jobs"]), 50)
        self.store.create(str(uuid4()), {**self.spec, "title": "新任务"})
        rest = self.client.get("/api/jobs", query_string={"before": result["next_cursor"]}).json
        self.assertEqual(len(rest["jobs"]), 3)
        self.assertTrue(set(x["id"] for x in result["jobs"]).isdisjoint(x["id"] for x in rest["jobs"]))
        self.assertIsNone(rest["next_cursor"])

    def test_optional_creation_brief_reaches_provider(self):
        self.spec["brief"] = "低机位慢推，光线由冷蓝转暖"
        job = self.submit()
        self.worker.tick()
        self.assertIn(self.spec["brief"], self.ark.receipts[0]["content"][0]["text"])
        self.assertEqual(self.store.get(job)["state"], "provider_queued")

    def test_uploaded_pose_is_an_opening_reference_with_other_images(self):
        uploaded = self.upload("image", self.image, "开场姿势.png")
        self.assertEqual(uploaded.status_code, 201, uploaded.json)
        self.spec["pose"] = ""
        self.spec["references"].update({
            "pose": {"upload_id": uploaded.json["id"]},
            "garment": {"url": "https://media.example.org/garment.png"},
            "character": {"asset_id": "asset-portrait001"},
            "scene": {"url": "https://media.example.org/scene.png"},
        })
        job = self.submit()
        self.worker.tick()
        content = self.ark.receipts[0]["content"]
        self.assertEqual(self.store.get(job)["state"], "provider_queued")
        self.assertEqual([item["role"] for item in content[1:]], ["reference_video"] + ["reference_image"] * 4)
        self.assertIn("参考视频1的运镜", content[0]["text"])
        self.assertIn("图片1仅参考穿搭", content[0]["text"])
        self.assertIn("图片4仅用于开场的身体朝向和四肢位置", content[0]["text"])
        header, encoded = content[-1]["image_url"]["url"].split(",", 1)
        self.assertEqual(header, "data:image/png;base64")
        self.assertEqual(b64decode(encoded), self.image)

    def test_dynamic_start_and_end_images_keep_the_reference_video(self):
        end = BytesIO()
        Image.new("RGB", (320, 400), "blue").save(end, "PNG")
        start_upload = self.upload("image", self.image, "起始.png")
        end_upload = self.upload("image", end.getvalue(), "结束.png")
        self.spec["pose"] = ""
        self.spec["references"].update({
            "pose": {"upload_id": start_upload.json["id"]},
            "pose_end": {"upload_id": end_upload.json["id"]},
        })
        job = self.submit()
        self.worker.tick()
        content = self.ark.receipts[0]["content"]
        self.assertEqual(self.store.get(job)["state"], "provider_queued")
        self.assertEqual([item["role"] for item in content[1:]], ["reference_video", "reference_image", "reference_image"])
        self.assertIn("图片1仅用于开场", content[0]["text"])
        self.assertIn("图片2仅用于结束", content[0]["text"])
        images = [b64decode(item["image_url"]["url"].split(",", 1)[1]) for item in content[2:]]
        self.assertEqual(images, [self.image, end.getvalue()])

    def test_end_pose_image_can_use_a_builtin_opening_description(self):
        end = self.upload("image", self.image, "结束.png")
        self.spec["pose"] = "起始姿势为转身"
        self.spec["references"]["pose_end"] = {"upload_id": end.json["id"]}
        self.submit()
        self.worker.tick()
        content = self.ark.receipts[0]["content"]
        self.assertIn("起始姿势为转身", content[0]["text"])
        self.assertIn("图片1仅用于结束", content[0]["text"])
        self.assertEqual(content[-1]["role"], "reference_image")

    def test_pose_requires_an_uploaded_image(self):
        video = self.upload("video", self.clip, "不是图片.mp4")
        self.assertEqual(video.status_code, 201, video.json)
        cases = (
            ({"url": "https://media.example.org/pose.png"}, "请上传图片"),
            ({"upload_id": video.json["id"]}, "类型不匹配"),
        )
        for field in ("pose", "pose_end"):
            for ref, error in cases:
                with self.subTest(field=field, ref=ref):
                    self.spec["references"][field] = ref
                    response = self.client.post("/api/jobs", json=self.spec)
                    self.assertEqual(response.status_code, 400, response.json)
                    self.assertIn(error, response.json["error"])
            del self.spec["references"][field]
        self.assertFalse(self.ark.receipts)

    def test_atlas_portrait_description_reaches_provider_as_text(self):
        self.spec["character"] = "短发，自然妆感"
        job = self.submit()
        self.worker.tick()
        content = self.ark.receipts[0]["content"]
        self.assertEqual(self.store.get(job)["state"], "provider_queued")
        self.assertIn("短发，自然妆感", content[0]["text"])
        self.assertEqual([item["type"] for item in content], ["text", "video_url"])

    def test_atlas_portrait_image_requires_description_or_ark_asset(self):
        self.spec["references"]["portrait"] = {"atlas_id": "f71f980dde3"}
        response = self.client.post("/api/jobs", json=self.spec)
        self.assertEqual(response.status_code, 400)
        self.assertIn("图鉴人像请使用人物描述", response.json["error"])
        self.assertFalse(self.ark.receipts)

    def test_legacy_unsubmitted_atlas_portrait_is_not_sent_to_ark(self):
        job = self.store.create("legacy-test", {
            **self.spec, "character": "",
            "references": {
                **self.spec["references"],
                "portrait": {"url": "https://ai-portrait-gallery.pages.dev/img/full/f71f980dde3.png"},
            },
        })
        self.worker.tick()
        updated = self.store.get(job["id"])
        self.assertEqual(updated["state"], "failed")
        self.assertIn("旧版图鉴人像图片", updated["error"])
        self.assertFalse(self.ark.receipts)

    def test_output_options_validate_and_preserve_legacy_request_replay(self):
        config = self.client.get("/api/config").json
        self.assertEqual(config["video_options"]["durations"]["seedance-2.0"], {"min": 4, "max": 15})
        self.assertEqual(config["video_options"]["durations"]["seedance-2.5"], {"min": 4, "max": 30})
        for options in ({"duration": 31}, {"duration": 3}, {"duration": True}, {"duration": 5.0},
                        {"model": "seedance-2.0", "duration": 16}, {"resolution": None}, {"ratio": "2:1"}):
            with self.subTest(options=options):
                self.assertEqual(self.client.post("/api/jobs", json={**self.spec, **options}).status_code, 400)
        job = self.submit()
        self.spec.update(resolution="720p", ratio="9:16")
        self.assertEqual(self.submit(), job)
        self.assertNotIn("resolution", json.loads(self.store.get(job)["spec"]))
        result = self.client.get("/api/jobs").json["jobs"][0]
        self.assertEqual((result["resolution"], result["ratio"]), ("720p", "9:16"))
        self.spec["resolution"] = "1080p"
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 409)

    def test_real_lifecycle_archive_and_restart(self):
        self.spec.update(duration=17, resolution="1080p", ratio="1:1")
        result = self.make_result("1440x1440", 17)
        self.ark.clip = result
        uploaded = self.upload("image", self.image, "搭配.png")
        self.assertEqual(uploaded.status_code, 201, uploaded.json)
        self.spec["references"]["garment"] = {"upload_id": uploaded.json["id"]}
        self.spec["references"]["character"] = {"asset_id": "asset-portrait001"}
        job_id = self.submit()
        self.assertEqual(self.submit(), job_id)
        self.worker.tick()
        self.assertEqual(len(self.ark.receipts), 1)
        payload = self.ark.receipts[0]
        self.assertEqual(payload["model"], "doubao-seedance-2-5-260628")
        self.assertEqual((payload["duration"], payload["resolution"], payload["ratio"]), (17, "1080p", "1:1"))
        self.assertEqual(payload["omni_reference_task_type"], "reference")
        self.assertEqual(payload["output_format"], "mp4")
        self.assertFalse(payload["generate_audio"])
        self.assertEqual(payload["content"][1]["role"], "reference_video")
        self.assertIn("1:1 画幅", payload["content"][0]["text"])
        self.assertIn("转身", payload["content"][0]["text"])
        self.assertIn("胶片颗粒", payload["content"][0]["text"])
        self.assertTrue(payload["content"][2]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(payload["content"][3]["image_url"]["url"], "asset://asset-portrait001")

        self.worker.tick()
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}").json["state"], "provider_queued")
        self.ark.status = "running"
        self.worker.tick()
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}").json["state"], "running")
        self.ark.status = "succeeded"
        self.worker.tick()
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}").json["state"], "downloading")
        self.worker.tick()
        api = create_app(Worker(Store(self.store.root), self.ark, None, poll_seconds=0), accounts=False).test_client()
        job = api.get("/api/jobs").json["jobs"][0]
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(job["progress"], 100)
        self.assertEqual((job["duration"], job["resolution"], job["ratio"]), (17, "1080p", "1:1"))
        self.assertEqual((job["result_metadata"]["width"], job["result_metadata"]["height"]), (1440, 1440))
        with api.get(job["download_url"]) as response:
            self.assertEqual(response.data, result)
            self.assertIn("attachment", response.headers["Content-Disposition"])
        with api.get(job["video_url"], headers={"Range": "bytes=0-15"}) as response:
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.data, result[:16])

    def test_same_request_concurrently_creates_one_job(self):
        def submit(_):
            with self.app.test_client() as client:
                reply = client.post("/api/jobs", json=self.spec)
                return reply.status_code, reply.json["id"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(submit, range(8)))
        self.assertEqual(len(set(receipts)), 1)
        self.assertEqual(len(self.client.get("/api/jobs").json["jobs"]), 1)
        self.spec["duration"] = 15
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 409)

    def test_unknown_submit_is_never_replayed(self):
        job_id = self.submit()
        self.ark.error = ArkError("提交响应超时", uncertain=True)
        self.worker.tick()
        self.worker.recover()
        self.assertFalse(self.worker.tick())
        self.assertEqual(self.submit(), job_id)
        self.assertEqual(len(self.ark.receipts), 1)
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}").json["state"], "submit_unknown")

    def test_verify_and_attach_existing_id_without_replaying_create(self):
        job_id = self.submit()
        self.ark.error = ArkError("提交响应超时", uncertain=True)
        self.worker.tick()
        remote = dict(id="cgt-existing-012", model="wrong-model", status="succeeded",
                      created_at=int(self.store.get(job_id)["created_at"]),
                      content={"video_url": "https://files.volces.com/result.mp4"})
        self.ark.query = Mock(return_value=remote)
        path = f"/api/jobs/{job_id}/reconcile"
        payload = {"task_id": "cgt-existing-012"}
        self.assertEqual(self.client.post(path, json=payload).status_code, 409)
        self.assertEqual(self.store.get(job_id)["state"], "submit_unknown")
        remote.update(model="doubao-seedance-2-5-260628")
        reply = self.client.post(path, json=payload)
        self.assertEqual(reply.status_code, 200, reply.json)
        self.assertEqual(reply.json["task_id"], payload["task_id"])
        self.assertEqual(reply.json["state"], "provider_queued")
        self.assertEqual(self.client.post(path, json=payload).status_code, 200)
        self.worker.tick()
        self.worker.tick()
        self.spec["request_id"] = str(uuid4())
        second_id = self.submit()
        self.worker.tick()
        self.assertEqual(self.client.post(f"/api/jobs/{second_id}/reconcile", json=payload).status_code, 409)
        self.assertFalse(self.worker.tick())
        self.assertEqual(len(self.ark.receipts), 2)
        self.assertEqual(self.store.get(job_id)["state"], "succeeded")

    def test_cancel_unsent_and_retry_download_only(self):
        job_id = self.submit()
        cancelled = self.client.post(f"/api/jobs/{job_id}/cancel")
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.json["state"], "cancelled")
        self.assertFalse(self.worker.tick())

        self.spec["request_id"] = str(uuid4())
        job_id = self.submit()
        self.worker.tick()
        self.assertEqual(self.client.post(f"/api/jobs/{job_id}/cancel").status_code, 409)
        self.ark.status = "succeeded"
        self.worker.tick()
        self.ark.fail_download = True
        for _ in range(8):
            self.worker.tick()
        self.assertEqual(self.store.get(job_id)["state"], "archive_failed")
        self.ark.fail_download = False
        self.assertEqual(self.client.post(f"/api/jobs/{job_id}/resume").status_code, 200)
        self.worker.tick()
        self.assertEqual(self.store.get(job_id)["state"], "succeeded")
        self.assertEqual(len(self.ark.receipts), 1)

    def test_provider_auth_errors_pause_after_bounded_retries_and_keep_receipt(self):
        job_id = self.submit()
        self.worker.tick()
        with patch.object(self.ark, "query", side_effect=ArkError("鉴权失败", status=403)):
            for _ in range(8):
                with self.store.connection() as db:
                    db.execute("UPDATE jobs SET next_at=0 WHERE id=?", (job_id,))
                self.assertTrue(self.worker.tick())
        item = self.store.get(job_id)
        self.assertEqual((item["state"], item["task_id"]), ("query_failed", "cgt-test-001"))
        self.assertEqual(len(self.ark.receipts), 1)
        self.assertEqual(self.client.post(f"/api/jobs/{job_id}/resume").status_code, 200)
        self.ark.status = "succeeded"
        self.worker.tick()
        self.worker.tick()
        self.assertEqual(self.store.get(job_id)["state"], "succeeded")
        self.assertEqual(len(self.ark.receipts), 1)

    def test_restart_resumes_safe_states(self):
        job_id = self.submit()
        self.store.update(job_id, "preparing")
        self.worker.recover()
        self.assertTrue(self.worker.tick())
        self.assertEqual(len(self.ark.receipts), 1)
        self.store.update(job_id, "submitting")
        self.worker.recover()
        self.assertFalse(self.worker.tick())
        self.assertEqual(self.store.get(job_id)["state"], "submit_unknown")

    def test_keyless_restart_preserves_paid_jobs(self):
        job_id = self.submit()
        self.worker.tick()
        self.ark.ready = False
        restarted = Worker(Store(self.store.root), self.ark, None, poll_seconds=0)
        restarted.recover()
        self.assertFalse(restarted.tick())
        self.assertEqual(self.submit(), job_id)
        self.assertEqual(self.store.get(job_id)["state"], "provider_queued")
        self.assertEqual(self.store.get(job_id)["task_id"], "cgt-test-001")
        self.ark.ready = True
        self.ark.status = "succeeded"
        restarted.tick()
        restarted.tick()
        self.assertEqual(self.store.get(job_id)["state"], "succeeded")
        self.assertEqual(len(self.ark.receipts), 1)

    def test_download_retry_keeps_receipt(self):
        job_id = self.submit()
        self.worker.tick()
        self.ark.status = "succeeded"
        self.worker.tick()
        self.ark.fail_download = True
        self.worker.tick()
        self.assertEqual(self.store.get(job_id)["state"], "downloading")
        self.assertIsNone(self.client.get(f"/api/jobs/{job_id}").json["download_url"])
        self.ark.fail_download = False
        self.worker.tick()
        self.assertEqual(self.store.get(job_id)["state"], "succeeded")
        self.assertEqual(len(self.ark.receipts), 1)

    def test_explicit_relay_throttle_persists_and_retries_original_request(self):
        http = Mock()
        throttled = Mock(status_code=429, headers={"Retry-After": "18"})
        throttled.json.return_value = {"error": {"code": "RateLimitExceeded"}}
        admitted = Mock(status_code=201)
        admitted.json.return_value = {"id": "tsk_relay_rate_1"}
        http.request.side_effect = [throttled, admitted]
        relay = ToApis("fixture-relay", http=http)
        self.worker.relay = relay
        job = self.submit()
        self.assertTrue(self.worker.tick("seedance", "submit"))
        record = self.client.get(f"/api/jobs/{job}").json
        self.assertEqual((record["state"], record["failure_code"]), ("queued", "RateLimitExceeded"))
        self.assertIsNone(record["task_id"])
        self.assertGreater(record["next_retry_at"] - record["updated_at"], 17)

        restored = Worker(self.store, self.ark, None, poll_seconds=0, relay=relay)
        self.spec["request_id"] = str(uuid4())
        self.submit()
        self.assertFalse(restored.tick("seedance", "submit"))
        with self.store.connection() as db:
            db.execute("UPDATE provider_submit_gates SET next_at=0")
            db.execute("UPDATE jobs SET next_at=0 WHERE id=?", (job,))
        self.assertTrue(restored.tick("seedance", "submit"))
        sent = [call.kwargs["json"]["client_business_id"] for call in http.request.call_args_list]
        self.assertEqual(len(set(sent)), 1)
        self.assertEqual(self.store.get(job)["task_id"], "tsk_relay_rate_1")

    def test_relay_query_429_defers_archive_without_consuming_a_retry(self):
        relay = Mock(spec=ToApis)
        relay.ready = True
        relay.query.side_effect = ArkError("离线测试限流", retryable=True, status=429, retry_after=12)
        self.worker.relay = relay
        self.worker.managed = True
        settings = self.store.control.settings()
        self.store.control.save_settings({"revision": settings["revision"], "toapis_unlimited_inflight": True})
        first = self.submit()
        self.spec["request_id"] = str(uuid4())
        second = self.submit()
        self.store.update(first, "running", task_id="tsk_relay_poll_1")
        self.store.update(second, "downloading", task_id="tsk_relay_archive_2")
        self.assertTrue(self.worker.tick("toapis", "poll"))
        self.assertTrue(self.worker.tick("toapis", "archive"))
        self.assertEqual(relay.query.call_count, 1)
        deferred = self.store.get(second)
        self.assertEqual((deferred["state"], deferred["attempts"]), ("downloading", 0))
        self.assertGreater(deferred["next_at"] - deferred["updated_at"], 10)

    def test_provider_poll_and_media_archive_use_independent_lanes(self):
        from threading import Event, Thread

        first = self.submit()
        self.worker.tick("seedance", "submit")
        self.ark.status = "succeeded"
        self.worker.tick("seedance", "poll")
        self.assertEqual(self.store.get(first)["state"], "downloading")
        self.spec["request_id"] = str(uuid4())
        second = self.submit()
        now_in_archive, release = Event(), Event()
        original = self.ark.download

        def slow_download(url, target):
            now_in_archive.set()
            if not release.wait(10):
                raise RuntimeError("archive was not released")
            original(url, target)

        with patch.object(self.ark, "download", side_effect=slow_download), patch.object(
            self.ark, "create", return_value="cgt-test-002"
        ):
            thread = Thread(target=self.worker.tick, args=("seedance", "archive"))
            thread.start()
            try:
                self.assertTrue(now_in_archive.wait(5))
                self.assertTrue(self.worker.tick("seedance", "submit"))
                self.assertEqual(self.store.get(second)["state"], "provider_queued")
            finally:
                release.set()
                thread.join(timeout=12)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.store.get(first)["state"], "succeeded")

    def test_archive_falls_back_when_primary_is_invalid_and_keeps_receipt(self):
        job = self.submit()
        self.worker.tick()
        self.ark.status = "succeeded"
        primary = "https://files.volces.com/primary.mp4"
        fallback = "https://files.volces.com/fallback.mp4"
        shell = {"status": "succeeded", "content": {"video_url": primary, "fallback_url": fallback}}

        def download(url, target):
            target.write_bytes(b"bad archive" if url == primary else self.clip)

        with patch.object(self.ark, "query", return_value=shell), patch.object(
            self.ark, "download", side_effect=download
        ) as downloader:
            self.worker.tick("seedance", "poll")
            self.worker.tick("seedance", "archive")
        self.assertEqual([call.args[0] for call in downloader.call_args_list], [primary, fallback])
        self.assertEqual(self.store.get(job)["state"], "succeeded")
        self.assertEqual(self.store.get(job)["task_id"], "cgt-test-001")

    def test_short_vendor_result_is_not_delivered(self):
        source = Path(self.temp.name) / "short-test-source.mp4"
        shortened = Path(self.temp.name) / "short-test-output.mp4"
        source.write_bytes(self.clip)
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-t", "1", "-c", "copy", str(shortened)],
            check=True, capture_output=True,
        )
        job = self.submit()
        self.worker.tick()
        self.ark.status = "succeeded"
        self.worker.tick()
        self.ark.clip = shortened.read_bytes()
        self.worker.tick("seedance", "archive")
        record = self.client.get(f"/api/jobs/{job}").json
        self.assertEqual(record["state"], "downloading")
        self.assertIsNone(record["video_url"])
        self.assertIn("时长", record["error"])
        self.assertFalse(self.store.output(job).is_file())

    def test_timeout_keeps_polling_original_receipt_without_overwriting_manual_changes(self):
        job = self.submit()
        self.worker.tick()
        with self.store.connection() as db:
            db.execute("UPDATE jobs SET config=?,provider_started_at=? WHERE id=?",
                       ('{"provider_wait_minutes":1}', time.time() - 70, job))
        self.worker.tick()
        paused = self.store.get(job)
        self.assertEqual(paused["state"], "query_failed")
        self.assertGreater(paused["background_poll_until"], time.time())
        self.assertFalse(self.worker.tick())
        self.assertTrue(self.store.transition(job, "query_failed", "provider_queued"))
        outcome = self.worker.update_job(paused, "failed", error="stale result")
        self.assertFalse(outcome)
        with self.store.connection() as db:
            db.execute("UPDATE jobs SET state='query_failed',background_poll_until=?,next_at=0 WHERE id=?",
                       (time.time() + 60, job))
        self.ark.status = "succeeded"
        self.worker.tick()
        self.worker.tick()
        self.assertEqual(self.store.get(job)["state"], "succeeded")
        self.assertEqual(len(self.ark.receipts), 1)

    def test_same_upload_is_reused_but_scene_registration_remains_separate(self):
        first = self.upload("image", self.image, "same.png")
        second = self.upload("image", self.image, "same.png")
        self.assertEqual(first.json["id"], second.json["id"])
        scene = self.client.post(
            "/api/scenes", data={"file": (BytesIO(self.image), "same.png")}, content_type="multipart/form-data",
        )
        self.assertNotEqual(scene.json["id"], first.json["id"])
        preview = self.client.get(scene.json["thumbnail_url"])
        self.assertEqual(preview.mimetype, "image/jpeg")
        with Image.open(BytesIO(preview.data)) as thumbnail:
            self.assertLessEqual(max(thumbnail.size), 320)
        cached = self.client.get(scene.json["thumbnail_url"], headers={"If-None-Match": preview.headers["ETag"]})
        self.assertEqual(cached.status_code, 304)
        original = self.client.get(scene.json["image_url"])
        self.assertEqual(original.data, self.image)
        original.close()

    def test_validation_missing_key_and_cross_origin(self):
        self.assertEqual(self.client.post("/api/jobs", json=self.spec, headers={"Origin": "https://other.example"}).status_code, 403)
        self.assertEqual(self.client.get("/api/config", headers={"Host": "other.example"}).status_code, 400)
        self.assertEqual(self.client.get("/api/jobs", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(self.client.get("/api/config").json["generation_ready"], True)
        self.assertEqual(self.client.get("/.git").status_code, 404)
        self.spec["references"]["video"] = {"url": "https://127.0.0.1/test.mp4"}
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 400)
        self.spec["references"]["video"] = {"url": "https://www.xiaohongshu.com/explore/123456"}
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 400)
        self.spec["references"]["video"] = {"asset_id": "asset-abc"}
        self.ark.ready = False
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 503)
        self.assertEqual(self.client.get("/api/jobs").json["jobs"], [])
        self.assertEqual(self.upload("image", b"<script>bad</script>", "fake.png").status_code, 400)

    def test_session_key_registration_requires_read_only_auth_and_never_returns_key(self):
        http = Mock()
        ark = Ark("", http=http)
        client = create_app(Worker(self.store, ark, None), accounts=False).test_client()
        key = "dummy-test-key-for-jinyan-only"
        http.request.return_value.status_code = 401
        self.assertEqual(client.post("/api/config/ark", json={"key": key}).status_code, 401)
        self.assertFalse(ark.ready)
        http.request.return_value.status_code = 200
        http.request.return_value.json.return_value = {"items": []}
        reply = client.post("/api/config/ark", json={"key": key})
        self.assertEqual(reply.status_code, 200)
        self.assertTrue(reply.json["generation_ready"])
        self.assertNotIn(key, reply.get_data(as_text=True))
        self.assertEqual(http.request.call_args.args[0], "GET")
        self.assertIn("/contents/generations/tasks?", http.request.call_args.args[1])
        self.assertEqual(client.post("/api/config/ark", json={"key": "other-test-key"}).status_code, 409)
        self.assertEqual(http.request.call_count, 2)
        self.assertNotIn(key, client.get("/api/config").get_data(as_text=True))
        self.assertNotIn(key.encode(), (self.store.root / "jinyan.sqlite3").read_bytes())

    def test_local_video_requires_private_storage_and_is_probed(self):
        self.assertEqual(self.upload("video", b"xxftypinvalid", "bad.mp4").status_code, 400)
        uploaded = self.upload("video", self.clip, "test.mp4")
        self.assertEqual(uploaded.status_code, 201, uploaded.json)
        self.assertLess(uploaded.json["size"], MIB)
        self.spec["references"]["video"] = {"upload_id": uploaded.json["id"]}
        self.assertEqual(self.client.post("/api/jobs", json=self.spec).status_code, 503)
        storage = Mock()
        storage.stage.return_value = "https://test.tos-cn-beijing.volces.com/input.mp4?sig=opaque"
        self.worker.storage = storage
        self.submit()
        self.worker.tick()
        self.assertEqual(self.ark.receipts[0]["content"][1]["video_url"]["url"], storage.stage.return_value)
        self.assertEqual(storage.stage.call_count, 1)


class ArkTests(unittest.TestCase):
    def test_privacy_rejection_explains_the_available_portrait_asset_path(self):
        http = Mock()
        http.request.return_value.status_code = 400
        http.request.return_value.json.return_value = {"error": {"code": "InputImageSensitiveContentDetected.PrivacyInformation"}}
        with self.assertRaises(ArkError) as error:
            Ark("dummy-test-only", http=http).create({})
        self.assertIn("方舟可信或已授权的素材 ID", str(error.exception))
        self.assertFalse(error.exception.uncertain)

    def test_ark_http_status_classification_and_key_isolation(self):
        http = Mock()
        ark = Ark("dummy-test-only", http=http)
        http.request.return_value.status_code = 429
        http.request.return_value.json.return_value = {"error": {"code": "RateLimitExceeded", "message": "secret=value"}}
        with self.assertRaises(ArkError) as error:
            ark.create({})
        self.assertFalse(error.exception.uncertain)
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(http.request.call_args.kwargs["headers"]["Authorization"], "Bearer dummy-test-only")
        http.request.side_effect = requests.ReadTimeout("urlWithKey")
        with self.assertRaises(ArkError) as timeout:
            ark.create({})
        self.assertTrue(timeout.exception.uncertain)
        self.assertNotIn("urlWithKey", str(timeout.exception))
        self.assertEqual(http.request.call_count, 2)
        self.assertFalse(http.request.call_args.kwargs["allow_redirects"])

    def test_download_has_no_bearer_and_checks_response_body(self):
        http = MagicMock()
        http.get.return_value.__enter__.return_value.status_code = 200
        http.get.return_value.__enter__.return_value.iter_content.return_value = [b"<html>denied</html>"]
        ark = Ark("dummy-test-only", http=http)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ArkError):
                ark.download("https://result.tos-cn-beijing.volces.com/result.mp4?token=secret", Path(directory) / "temp.mp4")
        self.assertNotIn("headers", http.get.call_args.kwargs)
        self.assertFalse(http.get.call_args.kwargs["allow_redirects"])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ArkError):
                ark.download("https://127.0.0.1/result.mp4", Path(directory) / "temp.mp4")
        self.assertEqual(http.get.call_count, 1)

    def test_20_model_wire_format(self):
        payload = create_payload(
            {"model": "seedance-2.0", "duration": 15, "audio": True, "grain": False},
            {"video": "asset://asset-clip", "scene": "https://example.org/still.png"},
        )
        self.assertEqual(payload["model"], "doubao-seedance-2-0-260128")
        self.assertTrue(payload["generate_audio"])
        self.assertNotIn("omni_reference_task_type", payload)
        self.assertEqual(payload["content"][1]["role"], "reference_video")
        self.assertEqual(payload["content"][2]["role"], "reference_image")
        self.assertIn("参考图1仅参考场景背景", payload["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
