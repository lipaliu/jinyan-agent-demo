"""Validate local media and stage video in a private TOS bucket."""
import base64
from collections import OrderedDict
import hashlib
from fractions import Fraction
from io import BytesIO
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
from time import monotonic
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from .video_options import matches_output_size


MIB = 1024 * 1024
IMAGE_LIMIT = 8 * MIB
VIDEO_LIMIT = 200 * MIB
RESULT_LIMIT = 512 * MIB
IMAGE_TYPES = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"), "WEBP": ("webp", "image/webp")}
VIDEO_CODECS = {"h264", "hevc"}
REFERENCE_DURATIONS = {"seedance-2.0": 15, "seedance-2.5": 30}
PRIVATE_TOS_ENDPOINT = "tos-cn-beijing.ivolces.com"
DEFAULT_TOS_REGION = "cn-beijing"
TOS_REGIONS = {DEFAULT_TOS_REGION, "cn-shanghai"}


class MediaError(ValueError):
    pass


def reserve_space(root, extra_bytes):
    total, _, free = shutil.disk_usage(root)
    if free - extra_bytes < max(5 * 1024 * MIB, total // 10):
        raise MediaError("磁盘剩余空间不足，无法安全保存素材或成片。")


def probe_video(path):
    try:
        completed = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True, capture_output=True, timeout=15
        )
        info = json.loads(completed.stdout)
        stream = next(s for s in info["streams"] if s["codec_type"] == "video" and s.get("disposition", {}).get("attached_pic", 0) == 0)
        metadata = {
            "duration": float(info["format"]["duration"]),
            "video_duration": float(stream["duration"] if stream.get("duration") not in (None, "N/A") else info["format"]["duration"]),
            "codec": stream["codec_name"],
            "width": int(stream["width"]),
            "height": int(stream["height"]),
            "fps": float(Fraction(stream["avg_frame_rate"])),
            "has_audio": any(track.get("codec_type") == "audio" for track in info["streams"]),
        }
    except FileNotFoundError:
        raise MediaError("缺少 ffprobe，无法核验视频文件。") from None
    except (subprocess.SubprocessError, ValueError, KeyError, TypeError, StopIteration, ZeroDivisionError):
        raise MediaError("无法读取视频，请重新导出 MP4 或 MOV。") from None
    if not math.isfinite(metadata["duration"]) or metadata["duration"] <= 0:
        raise MediaError("视频时长无效。")
    return metadata


def model_video_constraints(metadata, model):
    width, height = metadata["width"], metadata["height"]
    max_seconds = REFERENCE_DURATIONS[model]
    max_pixels = 8_295_044 if model == "seedance-2.0" else 8_847_360
    if not 2 <= metadata["duration"] <= max_seconds:
        raise MediaError(f"该模型的参考视频时长须为 2 至 {max_seconds} 秒。")
    if not (300 <= width <= 6000 and 300 <= height <= 6000
            and 0.4 <= width / height <= 2.5 and 407_696 <= width * height <= max_pixels):
        raise MediaError("参考视频的尺寸超出 Seedance 支持范围，请使用 720p 或 1080p 等合规尺寸。")
    if not 24 <= metadata["fps"] <= 60 or metadata["codec"] not in VIDEO_CODECS:
        raise MediaError("参考视频须使用 H.264 或 H.265 编码，帧率 24 至 60 fps。")


def video_container(path):
    with path.open("rb") as stream:
        header = stream.read(16)
    if len(header) < 16 or header[4:8] != b"ftyp" or int.from_bytes(header[:4], "big") < 16:
        raise MediaError("文件内容不符合 MP4 或 MOV 格式。")
    return ("mov", "video/quicktime") if header[8:12] == b"qt  " else ("mp4", "video/mp4")


def verify_result(path, *, duration=None, model=None, resolution=None, ratio=None, audio=None):
    if video_container(path)[0] != "mp4":
        raise MediaError("成片容器须为 MP4。")
    metadata = probe_video(path)
    if duration is not None:
        actual = metadata["video_duration"]
        if not math.isfinite(actual) or abs(actual - duration) > 0.5:
            raise MediaError(f"成片视频流时长 {actual:.2f} 秒，与请求的 {duration} 秒不符。")
    if resolution and ratio and not matches_output_size(metadata["width"], metadata["height"], model, resolution, ratio):
        raise MediaError(f"成片尺寸 {metadata['width']}×{metadata['height']} 与请求的 {resolution}、{ratio} 不符。")
    if audio is not None and audio != metadata["has_audio"]:
        raise MediaError("成片音轨与请求的声音设置不符。")
    try:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "2",
             "-i", str(path), "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-"],
            check=True, capture_output=True, timeout=180 if resolution == "4k" else 60,
        )
    except FileNotFoundError:
        raise MediaError("缺少 FFmpeg，无法完整校验成片。") from None
    except subprocess.SubprocessError:
        raise MediaError("成片存在无法解码的音视频数据。") from None
    return metadata


def inspect_image(path):
    try:
        with Image.open(path) as image:
            if image.format not in IMAGE_TYPES or getattr(image, "is_animated", False):
                raise MediaError("请选择静态 PNG、JPEG 或 WebP 图片。")
            width, height = image.size
            if not (300 <= width <= 6000 and 300 <= height <= 6000 and 0.4 <= width / height <= 2.5):
                raise MediaError("图片每边须为 300 至 6000 像素，宽高比须为 0.4 至 2.5。")
            extension, mime = IMAGE_TYPES[image.format]
            image.verify()
    except (Image.DecompressionBombError, OSError, SyntaxError, UnidentifiedImageError):
        raise MediaError("无法读取图片文件。") from None
    return extension, mime, {"width": width, "height": height}


def save_upload(store, kind, upload, *, scene=False, owner=None, scene_folder=None):
    media_id = uuid4().hex
    part = store.uploads / (media_id + ".part")
    target = None
    limit = IMAGE_LIMIT if kind == "image" else VIDEO_LIMIT
    reserve_space(store.root, limit)
    size = 0
    digest = hashlib.sha256()
    try:
        with part.open("xb") as stream:
            while chunk := upload.stream.read(MIB):
                size += len(chunk)
                if size > limit:
                    raise MediaError(f"素材超过 {limit // MIB} MiB 限制。")
                digest.update(chunk)
                stream.write(chunk)
        if kind == "image":
            extension, mime, metadata = inspect_image(part)
        else:
            extension, mime = video_container(part)
            metadata = probe_video(part)
            model_video_constraints(metadata, "seedance-2.5")
        filename = f"{media_id}.{extension}"
        target = store.uploads / filename
        part.replace(target)
        asset = {
            "id": media_id, "kind": kind, "name": Path(upload.filename or "").name[:160],
            "filename": filename, "mime": mime, "size": size, "metadata": metadata, "sha256": digest.hexdigest(),
        }
        saved_id = store.add_asset(asset, scene=scene, owner=owner, scene_folder=scene_folder)
        if saved_id != media_id:
            target.unlink(missing_ok=True)
            return store.asset(saved_id)
        return asset
    except Exception:
        if target is not None:
            target.unlink(missing_ok=True)
        raise
    finally:
        part.unlink(missing_ok=True)


def image_reference(path, mime):
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{data}"


def uploaded_image_reference(upload):
    encoded = upload.stream.read(IMAGE_LIMIT + 1)
    if len(encoded) > IMAGE_LIMIT:
        raise MediaError("参考图超过 8 MiB。")
    _, mime, _ = inspect_image(BytesIO(encoded))
    return f"data:{mime};base64,{base64.b64encode(encoded).decode('ascii')}"


class TosStorage:
    def __init__(self, client, signer, bucket):
        self.client = client
        self.signer = signer
        self.bucket = bucket
        self.staged_objects = OrderedDict()

    @classmethod
    def from_env(cls):
        access, secret, bucket = (os.getenv("JINYAN_TOS_" + key, "").strip() for key in ("AK", "SK", "BUCKET"))
        if not all((access, secret, bucket)):
            return None
        return cls.configure(
            bucket, access, secret, token=os.getenv("JINYAN_TOS_TOKEN") or None,
            region=os.getenv("JINYAN_TOS_REGION", DEFAULT_TOS_REGION).strip(),
            internal=os.getenv("JINYAN_TOS_INTERNAL") == "1",
        )

    @classmethod
    def configure(cls, bucket, access, secret, *, token=None, region=DEFAULT_TOS_REGION, internal=False):
        import tos

        if region not in TOS_REGIONS:
            raise MediaError("TOS 地域请选择华北 2（北京）或华东 2（上海）。")
        if internal and region != DEFAULT_TOS_REGION:
            raise MediaError("方舟的 TOS 内网签名只支持华北 2（北京），上海桶请使用公网签名。")
        options = dict(security_token=token, max_retry_count=1, connection_time=6, socket_timeout=20)
        client = tos.TosClientV2(access, secret, f"tos-{region}.volces.com", region, **options)
        signer = tos.TosClientV2(access, secret, PRIVATE_TOS_ENDPOINT, region, **options) if internal else client
        storage = cls(client, signer, bucket)
        storage.region = region
        return storage

    def check_bucket(self):
        import tos

        try:
            self.client.head_bucket(self.bucket)
        except tos.exceptions.TosServerError as error:
            messages = {
                403: "TOS 拒绝访问。请核对 AK/SK 和私有桶的 HeadBucket 权限。",
                404: "未找到 TOS 桶，请核对桶名和地域。",
            }
            raise MediaError(messages.get(error.status_code, f"TOS 校验失败（HTTP {error.status_code}）。")) from None
        except tos.exceptions.TosError:
            raise MediaError("无法连接 TOS，请核对桶的地域并稍后重试。") from None

    def lifecycle_report(self, signed_seconds):
        import tos

        target = "jinyan/references/"
        minimum_days = math.ceil(signed_seconds / 86400) + 1
        try:
            rules = self.client.get_bucket_lifecycle(self.bucket).rules
        except tos.exceptions.TosServerError as error:
            return {"status": "missing" if error.status_code == 404 else "unverified",
                    "http_status": error.status_code, "minimum_days": minimum_days, "rules": []}
        except tos.exceptions.TosError:
            return {"status": "unverified", "minimum_days": minimum_days, "rules": []}
        report, covers, unsafe = [], False, False
        for rule in rules:
            prefix = rule.prefix or ""
            if getattr(rule.status, "value", rule.status) != "Enabled" or not (target.startswith(prefix) or prefix.startswith(target)):
                continue
            if not rule.expiration:
                continue
            days = rule.expiration.days
            conditional = bool(rule.tags or rule.filter)
            safe = type(days) is int and days >= minimum_days and not rule.expiration.date
            covers |= safe and not conditional and target.startswith(prefix)
            unsafe |= not safe
            report.append({"prefix": prefix, "days": days, "conditional": conditional, "safe": safe})
        return {"status": "conflict" if unsafe else "verified" if covers else "missing",
                "minimum_days": minimum_days, "rules": report}

    def stage(self, path, mime, *, expires=86400):
        import tos

        key = f"jinyan/references/{path.name}"
        try:
            stat = path.stat()
            identity = (stat.st_size, stat.st_mtime_ns)
            cached = self.staged_objects.get(key)
            if not cached or cached[0] != identity or cached[1] < monotonic():
                with path.open("rb") as stream:
                    self.client.put_object(self.bucket, key, content=stream, content_type=mime)
                self.staged_objects[key] = (identity, monotonic() + 600)
            self.staged_objects.move_to_end(key)
            if len(self.staged_objects) > 256:
                self.staged_objects.popitem(last=False)
            signed = self.signer.pre_signed_url(
                tos.HttpMethodType.Http_Method_Get, self.bucket, key, expires=expires
            ).signed_url
        except tos.exceptions.TosServerError as error:
            raise MediaError(f"参考视频上传到 TOS 失败（HTTP {error.status_code}），请核对对象写入与读取权限。") from None
        except (tos.exceptions.TosError, OSError):
            raise MediaError("参考视频上传到 TOS 失败，请检查网络或本地素材。") from None
        return signed
