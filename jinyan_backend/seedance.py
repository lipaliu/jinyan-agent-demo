"""Client for the official Beijing Ark video task API."""
import ipaddress
from base64 import b64decode
from io import BytesIO
import re
from email.utils import parsedate_to_datetime
import threading
import time
from urllib.parse import quote, urlsplit

import requests
from PIL import Image, ImageOps
from urllib3.exceptions import TimeoutError as HttpTimeout

from .body_profile import describe_body
from .media import IMAGE_LIMIT, MIB, MediaError, RESULT_LIMIT, inspect_image, video_container
from .video_options import DEFAULT_RATIO, DEFAULT_RESOLUTION


ARK_URL = "https://ark.cn-beijing.volces.com/api/v3"
TASKS = "/contents/generations/tasks"
MODELS = {
    "seedance-2.0": "doubao-seedance-2-0-260128",
    "seedance-2.5": "doubao-seedance-2-5-260628",
}
TASK_ID = re.compile(r"cgt-[A-Za-z0-9_-]{3,120}")
CHARACTER_IMAGE_FIELDS = ("character", "character_side", "character_three_quarter")
IMAGE_REFERENCE_FIELDS = ("garment", *CHARACTER_IMAGE_FIELDS, "scene", "pose", "pose_end")
PORTRAIT_ASSET_HINT = "请检查参考图片和视频是否含有人脸，指定人像时请使用方舟可信或已授权的素材 ID。"


def is_portrait_error(code):
    return isinstance(code, str) and any(term in code.lower() for term in ("realperson", "portrait", "face", "privacyinformation"))


class ArkError(RuntimeError):
    def __init__(self, message, *, retryable=False, uncertain=False, status=None, retry_after=None, code=None, incident=None):
        super().__init__(message)
        self.retryable = retryable
        self.uncertain = uncertain
        self.status = status
        self.retry_after = retry_after
        self.code = code
        if incident is None and status in (408, 504):
            incident = "timeout"
        if incident is None and status and 500 <= status <= 599:
            incident = "failure"
        self.incident = incident


def transport_incident(error):
    timed_out = isinstance(error, requests.Timeout) or any(isinstance(cause, HttpTimeout) for cause in error.args)
    return "timeout" if timed_out else "failure"


def public_https(value):
    if not isinstance(value, str) or len(value) > 4096 or re.search(r"[\s\\]", value):
        raise ValueError("请输入有效的 HTTPS 素材地址。")
    parts = urlsplit(value)
    host = (parts.hostname or "").rstrip(".").lower()
    if (parts.scheme != "https" or not host or "." not in host or parts.username is not None
            or parts.port not in (None, 443) or parts.fragment or host.endswith((".localhost", ".local", ".internal"))):
        raise ValueError("请输入公网 HTTPS 素材地址。")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*[a-z0-9]", host) or not any(c.isalpha() for c in host):
            raise ValueError("素材地址域名无效。") from None
    else:
        if not ip.is_global:
            raise ValueError("素材地址需要能被火山方舟公开访问。")
    return parts


def create_payload(spec, references, *, prompt=""):
    video = references["video"]
    has_start = "pose" in references
    has_end = "pose_end" in references
    motion = "仅参考视频中的运镜、动作节奏与剪辑时机，保留主体动作的连续性。"
    if has_end:
        motion = "参考视频1的运镜、动作节奏与剪辑时机，动作自然衔接并在视频结束时落到指定姿态。"
    elif has_start:
        motion = "参考视频1的运镜、动作节奏与剪辑时机，从指定开场姿态自然过渡到后续动作。"
    ratio = spec.get("ratio", DEFAULT_RATIO)
    framing = "由模型根据参考素材适配画幅。" if ratio == "adaptive" else f"按 {ratio} 画幅构图。"
    text = f"创作一支全新的时尚短片。{framing}{motion}避免复刻原片水印、文字、品牌标识和具体人物身份。"
    if prompt:
        text += f" 工作台创作规范：{prompt}。"
    if spec.get("brief"):
        text += f" 复刻要求：{spec['brief']}。"
    if spec.get("character"):
        text += f" 人物外观参考：{spec['character']}。"
    if spec.get("garment"):
        text += f" 穿搭参考：{spec['garment']}。"
    if spec.get("body"):
        text += f" 人物体型参考{describe_body(spec['body'])}。保持各镜头人物体型一致。"
    if spec.get("scene"):
        text += f" 场景：{spec['scene']}。"
    else:
        text += " 尽量延续参考视频的场景氛围。"
    if spec.get("pose"):
        label = "姿态补充要求" if has_start or has_end else "动作按以下方式调整"
        text += f" {label}：{spec['pose']}。"
    if spec.get("pose_guidance"):
        text += f" 具体动作参考：{spec['pose_guidance']}。"
    if spec.get("accessories"):
        text += f" 配饰：{'、'.join(spec['accessories'])}。"
    if spec.get("lock_hair"):
        text += " 保持目标人物的发型和颜色一致。"
    if spec["grain"]:
        text += " 画面加入轻微细腻的胶片颗粒感。"
    content = [
        {"type": "text", "text": ""},
        {"type": "video_url", "video_url": {"url": video}, "role": "reference_video"},
    ]
    garment_use = "参考服装款式、贴合和目标人物体型轮廓" if spec.get("garment_fitting") else "仅参考穿搭"
    image_uses = {
        "garment": garment_use,
        "scene": "仅参考场景背景",
        "pose": "仅用于开场的身体朝向和四肢位置，人物外观、穿搭与画面风格遵循其他参考和指令",
        "pose_end": "仅用于结束时的身体朝向和四肢位置，人物外观、穿搭与画面风格遵循其他参考和指令",
    }
    image_label = "图片" if has_start or has_end else "参考图"
    portrait_images = []
    for field in IMAGE_REFERENCE_FIELDS:
        if field in references:
            image_number = len(content) - 1
            if use := image_uses.get(field):
                text += f" {image_label}{image_number}{use}。"
            else:
                portrait_images.append(f"图片{image_number}")
            content.append({"type": "image_url", "image_url": {"url": references[field]}, "role": "reference_image"})
    if portrait_images:
        text += f" {'、'.join(portrait_images)}均为同一位目标人物。所有镜头使用此人，保持五官、脸型和肤色一致。"
    content[0]["text"] = text
    payload = {
        "model": MODELS[spec["model"]], "content": content, "duration": spec["duration"],
        "ratio": ratio, "resolution": spec.get("resolution", DEFAULT_RESOLUTION),
        "generate_audio": spec["audio"], "watermark": False,
    }
    if spec["model"] == "seedance-2.5":
        payload["omni_reference_task_type"] = "reference"
        payload["output_format"] = "mp4"
    return payload


def retry_after_seconds(response):
    value = response.headers.get("Retry-After")
    if not isinstance(value, str):
        return None
    try:
        return min(86400, max(0, int(value)))
    except ValueError:
        try:
            return min(86400, max(0, parsedate_to_datetime(value).timestamp() - time.time()))
        except (AttributeError, ValueError, OverflowError, TypeError):
            return None


class ProviderTransport:
    def __init__(self, http=None):
        self._injected_http = http
        self._sessions = threading.local()

    @property
    def http(self):
        if self._injected_http is not None:
            return self._injected_http
        if not hasattr(self._sessions, "session"):
            self._sessions.session = requests.Session()
            self._sessions.session.trust_env = False
        return self._sessions.session


class Ark(ProviderTransport):
    base_url = ARK_URL
    task_path = TASKS
    name = "方舟"
    download_domains = (".volces.com", ".volcengine.com")

    def __init__(self, key, http=None):
        super().__init__(http)
        self.key = key

    @property
    def ready(self):
        return bool(self.key)

    def request(self, method, path, payload=None, *, key=None, files=None):
        credential = self.key if key is None else key
        if not credential:
            raise ArkError(f"尚未配置金颜的{self.name} API Key。")
        create = method == "POST" and path == self.task_path
        body = {"json": payload} if files is None else {"files": files}
        try:
            response = self.http.request(
                method, self.base_url + path, **body,
                headers={"Authorization": f"Bearer {credential}", "Accept": "application/json"},
                timeout=(8, 35 if files is None else 90), allow_redirects=False
            )
        except requests.RequestException as error:
            raise ArkError(f"{self.name}请求连接或响应超时。", uncertain=create, retryable=not create,
                           incident=transport_incident(error)) from None
        status = response.status_code
        if status not in (200, 201, 202):
            if status in (401, 403):
                raise ArkError(f"{self.name}拒绝鉴权（HTTP {status}），请检查金颜 Key 和模型权限。", status=status)
            transient = status >= 500 or status == 408
            reason = f"{self.name}返回 HTTP {status}。"
            try:
                code = response.json().get("error", {}).get("code", "")
            except (ValueError, AttributeError):
                code = ""
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,80}", code):
                code = None
            if status == 429:
                exhausted = code in {"insufficient_user_balance", "token_quota_exceeded"}
                message = f"{self.name}余额或令牌额度不足。" if exhausted else f"{self.name}暂时限流（HTTP 429）。"
                raise ArkError(message, status=status, retryable=not exhausted, retry_after=retry_after_seconds(response), code=code)
            if code:
                reason += f" 错误代码 {code}。"
                if is_portrait_error(code):
                    reason += " " + PORTRAIT_ASSET_HINT
            raise ArkError(reason, uncertain=create and transient, retryable=not create and transient, status=status, code=code)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise ArkError(f"{self.name}返回格式异常。", uncertain=create, retryable=not create, incident="failure")
        return data

    def create(self, payload):
        task_id = self.request("POST", TASKS, payload).get("id")
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ArkError("方舟未返回可以查询的任务单号。", uncertain=True, incident="failure")
        return task_id

    def edit_reference_image(self, model, prompt, images):
        response = self.request("POST", "/images/generations", {
            "model": model, "prompt": prompt, "image": images if len(images) > 1 else images[0],
            "size": "2K", "response_format": "b64_json", "sequential_image_generation": "disabled",
        })
        try:
            encoded = response["data"][0]["b64_json"]
            if not isinstance(encoded, str) or len(encoded) > 32 * MIB:
                raise ValueError()
            original = b64decode(encoded, validate=True)
            inspect_image(BytesIO(original))
            result = BytesIO()
            with Image.open(BytesIO(original)) as image:
                ImageOps.exif_transpose(image).convert("RGB").save(result, "JPEG", quality=93, optimize=True)
            if result.tell() > IMAGE_LIMIT:
                raise ValueError()
        except (IndexError, KeyError, OSError, TypeError, ValueError):
            raise ArkError("方舟未返回可用的参考图，请检查服务记录。") from None
        result.seek(0)
        return result

    def query(self, task_id):
        if not TASK_ID.fullmatch(task_id):
            raise ArkError("方舟任务单号格式无效。")
        return self.request("GET", TASKS + "/" + quote(task_id, safe=""))

    def check_key(self, key=None):
        self.request("GET", TASKS + "?page_num=1&page_size=1", key=key)

    def register_key(self, key):
        self.check_key(key)
        self.key = key

    def download(self, url, target):
        try:
            parsed = public_https(url)
        except (ValueError, TypeError):
            raise ArkError(f"{self.name}成片下载地址无效。") from None
        if not parsed.hostname.endswith(self.download_domains):
            raise ArkError(f"{self.name}返回了未知的成片存储域名。")
        try:
            with self.http.get(url, stream=True, timeout=(8, 40), allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ArkError(f"成片下载返回 HTTP {response.status_code}。", retryable=True, status=response.status_code)
                with target.open("wb") as stream:
                    size = 0
                    for chunk in response.iter_content(MIB):
                        size += len(chunk)
                        if size > RESULT_LIMIT:
                            raise ArkError("成片超过本地归档大小限制。")
                        stream.write(chunk)
            extension, _ = video_container(target)
            if extension != "mp4":
                raise MediaError("成片格式不符合 MP4 约定。")
        except requests.RequestException as error:
            raise ArkError("成片下载中断。", retryable=True, incident=transport_incident(error)) from None
        except MediaError:
            raise ArkError("下载内容不是有效的 MP4 视频。", retryable=True) from None
