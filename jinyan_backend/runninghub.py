"""Mira's RunningHub video-to-white-model workflow."""
import os
import re
import time
from secrets import token_hex

import requests

from .links import MEDIA_HOSTS, under
from .media import MIB, RESULT_LIMIT, VIDEO_LIMIT, video_container
from .seedance import ArkError, ProviderTransport, public_https, retry_after_seconds, transport_incident


WHITE_MODEL = "runninghub-video-white-model"
RUNNINGHUB_TASK_ID = re.compile(r"[0-9]{12,32}")
BASE = "https://www.runninghub.cn/openapi/v2"
OUTPUT_HOSTS = ("runninghub.cn", "runninghub.ai")
RH_COS = re.compile(r"rh-(?:images|videos)-[0-9]+\.cos\.[a-z0-9-]+\.myqcloud\.com")


class VideoUpload:
    def __init__(self, path, mime):
        self.path = path
        self.boundary = token_hex(16)
        filename = "reference.mov" if mime == "video/quicktime" else "reference.mp4"
        self.prefix = (f'--{self.boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                       f'Content-Type: {mime}\r\n\r\n').encode("ascii")
        self.suffix = f"\r\n--{self.boundary}--\r\n".encode("ascii")

    def __len__(self):
        return len(self.prefix) + self.path.stat().st_size + len(self.suffix)

    def __iter__(self):
        yield self.prefix
        with self.path.open("rb") as source:
            while chunk := source.read(MIB):
                yield chunk
        yield self.suffix


class RunningHub(ProviderTransport):
    def __init__(self, key, *, http=None):
        super().__init__(http)
        self.key = key
        self.webapp = os.getenv("JINYAN_RUNNINGHUB_WHITE_APP_ID", "2100619095136890881").strip()
        self.video_node = os.getenv("JINYAN_RUNNINGHUB_WHITE_NODE_ID", "85").strip()
        self.field = os.getenv("JINYAN_RUNNINGHUB_WHITE_VIDEO_FIELD", "file").strip()
        instance = os.getenv("JINYAN_RUNNINGHUB_WHITE_INSTANCE_TYPE", "default").strip().lower()
        self.instance = instance if instance in {"default", "plus", "ultra"} else "default"
        self.use_personal_queue = os.getenv("JINYAN_RUNNINGHUB_WHITE_PERSONAL_QUEUE", "0") == "1"
        self.output_hosts = OUTPUT_HOSTS + tuple(
            host.strip().lower() for host in os.getenv("JINYAN_RUNNINGHUB_OUTPUT_HOSTS", "").split(",") if host.strip()
        )

    @property
    def ready(self):
        return bool(self.key and self.webapp.isdecimal() and self.video_node.isdecimal() and self.field)

    def request(self, path, *, submit=False, upload=None, payload=None):
        if not self.ready:
            raise ArkError("请先配置金颜的 RunningHub 白模 API Key 和工作流。")
        headers = {"Authorization": f"Bearer {self.key}", "Accept": "application/json"}
        if upload is not None:
            headers["Content-Type"] = "multipart/form-data; boundary=" + upload.boundary
        try:
            response = self.http.post(BASE + path, headers=headers, data=upload, json=payload,
                                      timeout=(8, 90 if not submit else 180), allow_redirects=False)
        except requests.RequestException as error:
            raise ArkError("RunningHub 请求超时或连接中断。", uncertain=submit, retryable=not submit,
                           incident=transport_incident(error)) from None
        status = response.status_code
        if status not in (200, 201, 202):
            temporary = status >= 500 or status in {408, 429}
            raise ArkError(f"RunningHub 返回 HTTP {status}。", status=status,
                           uncertain=submit and temporary and status != 429, retryable=status == 429 or not submit and temporary,
                           retry_after=retry_after_seconds(response) if status == 429 else None)
        try:
            raw = response.json()
        except ValueError:
            raw = None
        if not isinstance(raw, dict):
            raise ArkError("RunningHub 返回无法读取的响应。", uncertain=submit, retryable=not submit, incident="failure")
        data = raw.get("data")
        body = {**raw, **data} if isinstance(data, dict) else raw
        if raw.get("code") not in (None, 0, "0", 200, "200") or (submit and body.get("errorCode") not in (None, "", 0, "0")):
            code = str(body.get("errorCode") or raw.get("code"))
            diagnostic = f"（{code}）" if re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", code) else ""
            raise ArkError("RunningHub 拒绝了请求" + diagnostic + "。")
        return body

    def upload_video(self, path, mime):
        reply = self.request("/media/upload/binary", upload=VideoUpload(path, mime))
        name = reply.get("fileName") or reply.get("filename")
        if not isinstance(name, str) or not name or len(name) > 1024:
            raise ArkError("RunningHub 上传未返回有效素材编号。")
        return name

    def create(self, file_name):
        reply = self.request(f"/run/ai-app/{self.webapp}", submit=True, payload={
            "nodeInfoList": [{"nodeId": self.video_node, "fieldName": self.field,
                              "fieldValue": file_name, "description": "file"}],
            "instanceType": self.instance,
            "usePersonalQueue": "true" if self.use_personal_queue else "false",
        })
        receipt = str(reply.get("taskId") or reply.get("task_id") or "")
        if not RUNNINGHUB_TASK_ID.fullmatch(receipt):
            raise ArkError("RunningHub 未返回可查询的任务单号。", uncertain=True, incident="failure")
        return receipt

    def query(self, task_id):
        raw = self.request("/query", payload={"taskId": task_id})
        if str(raw.get("taskId") or raw.get("task_id") or "") != task_id:
            raise ArkError("RunningHub 返回的任务单号不匹配。", retryable=True)
        status = str(raw.get("status") or raw.get("taskStatus") or "").upper()
        phase = {"QUEUED": "queued", "QUEUING": "queued", "PENDING": "queued", "CREATE": "queued", "RUNNING": "running",
                 "SUCCESS": "succeeded", "SUCCEEDED": "succeeded", "FAILED": "failed",
                 "TIMEOUT": "timeout", "TIMED_OUT": "timed_out",
                 "CANCELED": "cancelled", "CANCELLED": "cancelled", "EXPIRED": "expired"}.get(status)
        result = {"id": task_id, "status": phase, "usage": raw.get("usage")}
        if phase == "failed":
            result["error"] = {"code": raw.get("errorCode")}
        outputs = raw.get("results") or raw.get("outputs") or []
        for entry in outputs if isinstance(outputs, list) else []:
            if isinstance(entry, dict) and (url := entry.get("url") or entry.get("fileUrl")):
                if isinstance(url, str) and (url.split("?", 1)[0].lower().endswith(".mp4")
                                             or str(entry.get("outputType") or entry.get("fileType")).lower() in {"mp4", "video", "video/mp4"}):
                    result["content"] = {"video_url": url}
                    break
        return result

    def fetch_source(self, url, target, *, limit=VIDEO_LIMIT):
        self._download(url, target, limit=limit, source=True)
        return video_container(target)[1]

    def download(self, url, target):
        self._download(url, target, limit=RESULT_LIMIT, source=False)
        if video_container(target)[0] != "mp4":
            raise ArkError("RunningHub 成片不是 MP4 格式。", retryable=True)

    def _download(self, url, target, *, limit, source):
        try:
            host = public_https(url).hostname.rstrip(".").lower()
        except ValueError:
            raise ArkError("视频下载地址无效。") from None
        allowed = under(host, MEDIA_HOSTS) if source else under(host, self.output_hosts) or RH_COS.fullmatch(host)
        if not allowed:
            raise ArkError("请下载原视频后上传转换。" if source else "RunningHub 返回了未配置的成片域名。")
        try:
            with self.http.get(url, stream=True, timeout=(8, 40), allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ArkError(f"视频读取返回 HTTP {response.status_code}。", retryable=True,
                                   status=None if source else response.status_code)
                with target.open("wb") as file:
                    size = 0
                    deadline = time.monotonic() + (45 if source else 180)
                    for chunk in response.iter_content(64 * 1024 if source else MIB):
                        if time.monotonic() > deadline:
                            raise ArkError("视频读取超过等待上限。", retryable=True, incident=None if source else "timeout")
                        size += len(chunk)
                        if size > limit:
                            raise ArkError("视频超过本地大小限制。")
                        file.write(chunk)
        except requests.RequestException as error:
            raise ArkError("视频下载中断。", retryable=True, incident=None if source else transport_incident(error)) from None
