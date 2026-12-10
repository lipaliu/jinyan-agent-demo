"""ToAPIs Seedance generation, media uploads and task queries."""
import json
import re
from urllib.parse import quote

from .media import MediaError, probe_video
from .seedance import IMAGE_REFERENCE_FIELDS, Ark, ArkError, create_payload, public_https


MODELS = {"seedance-2.0": "seedance-2", "seedance-2.5": "seedance-2-5"}
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")
VIDEO_UPLOAD_LIMIT = 50_000_000
REFERENCE_SECONDS_LIMIT = 15
UNSUPPORTED_ASSET = "ToAPIs 不接受方舟素材 ID，请使用上传文件或公网 HTTPS 直链。"


class ToApis(Ark):
    base_url = "https://api.toapis.cn/v1"
    task_path = "/videos/generations"
    name = "ToAPIs 中转"
    download_domains = (".toapis.com", ".toapis.cn", ".volces.com", ".volcengine.com")

    def check_key(self, key=None):
        data = self.request("GET", "/models", key=key).get("data")
        available = {item.get("id") for item in data if isinstance(item, dict)} if isinstance(data, list) else set()
        if not set(MODELS.values()) <= available:
            raise ArkError("金颜的 ToAPIs Key 需要同时开放 Seedance 2.0 和 2.5。")

    def upload(self, path, mime):
        kind = "videos" if mime.startswith("video/") else "images"
        with path.open("rb") as stream:
            result = self.request("POST", f"/uploads/{kind}", files={"file": (path.name, stream, mime)})
        data = result.get("data")
        url = data.get("url") if isinstance(data, dict) else None
        try:
            public_https(url)
        except ValueError:
            raise ArkError("ToAPIs 未返回可用的参考素材地址。") from None
        return url

    def create(self, payload):
        task_id = self.request("POST", self.task_path, payload).get("id")
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ArkError("ToAPIs 未返回可以查询的任务单号。", uncertain=True, incident="failure")
        return task_id

    def query(self, task_id):
        if not TASK_ID.fullmatch(task_id):
            raise ArkError("ToAPIs 任务单号格式无效。")
        data = self.request("GET", self.task_path + "/" + quote(task_id, safe=""))
        state = data.get("status")
        if state == "in_progress":
            data["status"] = "running"
        elif state == "completed":
            data["status"] = "succeeded"
            result = data.get("result")
            items = result.get("data") if isinstance(result, dict) else None
            if isinstance(items, list) and items and isinstance(items[0], dict):
                data["content"] = {"video_url": items[0].get("url"), "fallback_url": items[0].get("fallback_url")}
        return data


def check_references(store, spec):
    for role, reference in spec["references"].items():
        if "asset_id" in reference:
            raise MediaError(UNSUPPORTED_ASSET)
        if len(reference.get("url", "").encode("utf-8")) > 2048:
            raise MediaError("ToAPIs 参考素材直链不得超过 2048 字节。")
        if role == "video" and "upload_id" in reference:
            uploaded = store.asset(reference["upload_id"])
            if not uploaded:
                raise MediaError("本地参考视频记录已丢失，请重新上传。")
            check_local_video(uploaded["size"], uploaded["metadata"])
        if "white_job_id" in reference:
            path = store.output(reference["white_job_id"])
            if not path.is_file():
                raise MediaError("白模参考视频已不可用。")
            job = store.get(reference["white_job_id"])
            metadata = json.loads(job["result_metadata"]) if job and job.get("result_metadata") else probe_video(path)
            check_local_video(path.stat().st_size, metadata)


def check_local_video(size, metadata):
    if size > VIDEO_UPLOAD_LIMIT or not 2 <= metadata["duration"] <= REFERENCE_SECONDS_LIMIT:
        raise MediaError("ToAPIs 本地参考视频与白模须为 2–15 秒且不超过 50 MB。")


def create_relay_payload(spec, references, request_id, *, prompt=""):
    common = create_payload(spec, references, prompt=prompt)
    prompt = common["content"][0]["text"].replace("参考图", "图片")
    payload = {
        "model": MODELS[spec["model"]],
        "client_business_id": request_id,
        "prompt": "仅参考视频1的运镜与节奏。 " + prompt,
        "duration": common["duration"],
        "aspect_ratio": common["ratio"],
        "resolution": common["resolution"],
        "generate_audio": common["generate_audio"],
        "video_with_roles": [],
        "image_with_roles": [],
    }
    for role in ("video", *IMAGE_REFERENCE_FIELDS):
        if role not in references:
            continue
        kind = "video" if role == "video" else "image"
        item = {"url": references[role], "role": f"reference_{kind}"}
        if group := spec["references"][role].get("real_avatar_group_id"):
            item["real_avatar_group_id"] = group
        payload[f"{kind}_with_roles"].append(item)
    if not payload["image_with_roles"]:
        del payload["image_with_roles"]
    if spec["model"] == "seedance-2.5":
        payload.update(output_format="mp4", watermark=False)
    return payload
