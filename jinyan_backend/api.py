"""JinYan workbench HTTP API."""
from io import BytesIO
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import hashlib
import time
from tempfile import TemporaryDirectory
from datetime import datetime, timezone
from urllib.parse import parse_qs
from threading import Lock
from uuid import UUID, uuid4

from flask import Flask, abort, g, jsonify, redirect, request, send_file, send_from_directory
from PIL import Image, ImageOps
from werkzeug.exceptions import HTTPException

from .body_profile import describe_body, read_body_profile
from . import scenes as scene_library, wallet
from .image_jobs import ImageJobs
from .preview import VideoPreviews
from .links import MEDIA_HOSTS, LinkError, share_address, source, under
from .media import (
    DEFAULT_TOS_REGION, MIB, REFERENCE_DURATIONS, VIDEO_LIMIT, MediaError, TosStorage,
    model_video_constraints, probe_video, reserve_space, save_upload, uploaded_image_reference,
)
from .runninghub import RUNNINGHUB_TASK_ID, WHITE_MODEL
from .seedance import CHARACTER_IMAGE_FIELDS, MODELS, TASK_ID, Ark, ArkError, public_https
from .store import JOB_GROUPS, QueueFull, RequestConflict
from .control import DEFAULTS, SettingsConflict
from .console import COOKIE, register_console
from .wallet import InsufficientPoints
from .toapis import MODELS as RELAY_MODELS, TASK_ID as RELAY_TASK_ID, REFERENCE_SECONDS_LIMIT, VIDEO_UPLOAD_LIMIT, check_references
from .video_options import DEFAULT_RATIO, DEFAULT_RESOLUTION, capabilities, read_output_options
from .worker import view_job, view_job_for


STATIC = {
    "index.html", "app.js", "atlas.js", "generation.js", "workspace.js", "data.js", "mannequin3d.js", "styles.css",
    "console.css", "console.js", "admin-ui.js", "admin-directory.js", "management-nav.js", "management-nav.css",
    "white-model.js", "scene-library.js", "draft.js", "submission-recovery.js", "media-history.js",
    "pose-sketch.js", "lazy-mannequin.js", "creation-state.js",
}
VIEWS = {"trending", "atlas", "history", "scenes", "people"}
ADMIN_VIEWS = {"admin", "admin/settings", "admin/billing", "admin/logs", "admin/users", "admin/announcements", "admin/feedback"}
CONSOLE_VIEWS = {"login", "account"} | ADMIN_VIEWS
BUCKET_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
ASSET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,123}")
SOCIAL_SITES = ("xiaohongshu.com", "xhslink.com", "xhslink.cn", "douyin.com", "iesdouyin.com", "kuaishou.com", "gifshow.com", "tiktok.com", "bilibili.com")
POSE_IMAGE_FIELDS = {"pose", "pose_end"}
REFERENCE_FIELDS = {"video", "garment", "scene"} | POSE_IMAGE_FIELDS | set(CHARACTER_IMAGE_FIELDS)
PORTRAIT_REFERENCE_ERROR = "图鉴人像请使用人物描述。指定人像请填写方舟可信或已授权的人像素材 ID。"
IMAGE_EDIT_PROMPTS = {
    "flat-lay": "根据输入服装图制作一张真实的商品平铺图。仅把图中实际存在的上衣、裤裙、外套和配件分开，完整平铺在干净浅灰背景上，无重叠，无人物、人体、衣架和文字。保留原来的剪裁、颜色、材质和花纹；不要补造看不到的单品。",
    "scene-cleanup": "编辑这张场景照。只移除画面中的人物、倒影及其投影，合理补齐遮挡区域。遵循原图宽高比，保持相机机位、透视、光线、建筑、家具和画面其他物品，输出同一场景的无人空镜。",
}


def read_text(value, limit, name, *, required=False):
    if not isinstance(value, str):
        raise ValueError(f"{name}格式不正确。")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError(f"{name}不可为空或超过 {limit} 字。")
    return value


def validate_available_refs(store, model, refs, owner, channel):
    with store.connection() as db:
        for role, supplied in refs.items():
            ref = checked_ref(store, supplied, role, model, owner=owner)
            if ref.get("upload_id"):
                asset = store.asset(ref["upload_id"])
                if not (store.uploads / asset["filename"]).is_file():
                    raise ValueError(f"参考素材 {role} 的原文件已不可用。")
            if ref.get("white_job_id") and not store.output(ref["white_job_id"]).is_file():
                raise ValueError("原白模视频文件已经不可用。")
            grant = ref.get("asset_id") or ref.get("real_avatar_group_id")
            if owner and grant and not db.execute(
                "SELECT 1 FROM provider_asset_grants WHERE owner_id=? AND provider=? AND reference=?",
                (owner, channel, grant),
            ).fetchone():
                abort(403, "原供应商素材已无当前账号的授权。")
            if url := ref.get("url"):
                verified = wallet.verified_remote(db, owner, url) if role == "video" and owner else None
                if verified:
                    model_video_constraints(verified, model)
                    if channel == "toapis" and (verified["duration"] > REFERENCE_SECONDS_LIMIT or
                                                  verified.get("size", 0) > VIDEO_UPLOAD_LIMIT):
                        raise ValueError("ToAPIs 参考视频须在 15 秒和 50 MB 以内。")
                params = {name.lower(): values[0] for name, values in parse_qs(public_https(url).query).items()}
                for vendor in ("tos", "amz", "oss"):
                    stamp, seconds = (params.get(f"x-{vendor}-{key}", "") for key in ("date", "expires"))
                    if stamp and seconds.isdecimal() and len(seconds) <= 10:
                        try:
                            expiry = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).timestamp() + int(seconds)
                        except ValueError:
                            continue
                        if expiry <= time.time():
                            raise ValueError(f"参考素材 {role} 的签名链接已过期，请重新选择。")


def check_white_reference(store, ident, model):
    path = store.output(ident)
    if not path.is_file():
        raise ValueError("白模视频文件已经不可用。")
    job = store.get(ident)
    metadata = json.loads(job["result_metadata"]) if job.get("result_metadata") else probe_video(path)
    model_video_constraints(metadata, model)
    if not job.get("result_metadata"):
        with store.connection() as db:
            db.execute("UPDATE jobs SET result_metadata=? WHERE id=? AND result_metadata IS NULL", (json.dumps(metadata), ident))
    return metadata


def checked_ref(store, ref, role, model, *, owner=None):
    if not isinstance(ref, dict):
        raise ValueError("每项参考素材须提供一种来源。")
    if role in ("character", "video") and "real_avatar_group_id" in ref:
        group = read_text(ref["real_avatar_group_id"], 124, "ToAPIs 真人认证组 ID", required=True)
        if not ASSET_ID.fullmatch(group) or ref.keys() != {"url", "real_avatar_group_id"}:
            raise ValueError("请同时提供有效的 ToAPIs 真人认证组 ID 和素材直链。")
        return {**checked_ref(store, {"url": ref["url"]}, "scene" if role == "character" else role, model),
                "real_avatar_group_id": group}
    if len(ref) != 1:
        raise ValueError("每项参考素材须提供一种来源。")
    if role in POSE_IMAGE_FIELDS and "upload_id" not in ref:
        raise ValueError("姿势参考请上传图片。")
    if role in CHARACTER_IMAGE_FIELDS and "asset_id" not in ref:
        raise ValueError("人物图片请填写经授权的方舟素材 ID。")
    if role == "video" and "share_url" in ref:
        url = read_text(ref["share_url"], 1800, "分享链接", required=True)
        source(url)
        return {"share_url": url}
    if role == "video" and "white_job_id" in ref:
        job_id = read_text(ref["white_job_id"], 32, "白模任务编号", required=True)
        job = store.get(job_id) if re.fullmatch(r"[a-f0-9]{32}", job_id) else None
        if (not job or (owner is not None and job["owner_id"] != owner)
                or job["state"] != "succeeded" or json.loads(job["spec"])["model"] != WHITE_MODEL):
            raise ValueError("白模视频尚未完成或已经不可用。")
        return {"white_job_id": job_id}
    if "asset_id" in ref:
        asset_id = read_text(ref["asset_id"], 130, "方舟素材 ID", required=True).removeprefix("asset://")
        if not ASSET_ID.fullmatch(asset_id):
            raise ValueError("方舟素材 ID 格式不正确。")
        return {"asset_id": asset_id}
    if "url" in ref:
        url = read_text(ref["url"], 4096, "素材地址", required=True)
        parts = public_https(url)
        host = parts.hostname.rstrip(".")
        if any(host == site or host.endswith("." + site) for site in SOCIAL_SITES):
            raise ValueError("平台分享页无法直接提交，请提供视频文件直链、上传文件或填写方舟素材 ID。")
        return {"url": url}
    if "upload_id" not in ref:
        raise ValueError("参考素材来源不支持。")
    upload_id = read_text(ref["upload_id"], 32, "上传素材 ID", required=True)
    uploaded = store.asset(upload_id)
    if not uploaded or uploaded["kind"] != ("video" if role == "video" else "image"):
        raise ValueError("上传的参考素材不存在或类型不匹配。")
    if owner is not None and uploaded["owner_id"] != owner and not (role == "scene" and uploaded["shared"]):
        raise ValueError("找不到可用于此任务的参考素材。")
    if role == "video":
        model_video_constraints(uploaded["metadata"], model)
    return {"upload_id": upload_id}


def read_spec(store, body, *, owner=None):
    if not isinstance(body, dict):
        raise ValueError("请求需要 JSON 对象。")
    try:
        req_id = str(UUID(body.get("request_id", "")))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("请求单号格式不正确。") from None
    output = read_output_options(body)
    model = output["model"]
    refs = body.get("references")
    if not isinstance(refs, dict) or "video" not in refs:
        raise ValueError("请提供参考视频。")
    if "portrait" in refs:
        raise ValueError(PORTRAIT_REFERENCE_ERROR)
    if not refs.keys() <= REFERENCE_FIELDS:
        raise ValueError("参考素材类型不支持。")
    spec = {
        "model": model,
        "duration": output["duration"],
        "title": read_text(body.get("title", "视频复刻"), 160, "任务名称", required=True),
    }
    # Omit the original fixed settings so old request IDs can still be replayed.
    for name, default in (("resolution", DEFAULT_RESOLUTION), ("ratio", DEFAULT_RATIO)):
        if output[name] != default:
            spec[name] = output[name]
    for name, default in (("audio", False), ("grain", False), ("lock_hair", True)):
        value = body.get(name, default)
        if not isinstance(value, bool):
            raise ValueError("开关设置格式不正确。")
        spec[name] = value
    spec["references"] = {name: checked_ref(store, ref, name, model, owner=owner) for name, ref in refs.items()}
    people = [spec["references"][role].get("asset_id") for role in CHARACTER_IMAGE_FIELDS if role in refs]
    if people and "character" not in refs:
        raise ValueError("添加其他视角前，请先填写主要人像素材 ID。")
    if len(people) != len(set(people)):
        raise ValueError("各视角须使用同一人的不同素材 ID。")
    for name, limit, label in (("garment", 65, "穿搭"), ("character", 65, "人物"), ("scene", 65, "场景"), ("pose", 90, "姿势")):
        spec[name] = read_text(body.get(name, ""), limit, label)
    if brief := read_text(body.get("brief", ""), 120, "复刻要求"):
        spec["brief"] = brief
    if guidance := read_text(body.get("pose_guidance", ""), 320, "动作细节"):
        spec["pose_guidance"] = guidance
    if not spec["garment"] and "garment" not in refs:
        raise ValueError("请填写穿搭描述或提供参考素材。")
    if not spec["character"] and "character" not in refs:
        raise ValueError("请填写人物描述或提供参考素材。")
    if "body" in body:
        spec["body"] = read_body_profile(body["body"])
    garment_fitting = body.get("garment_fitting", False)
    if not isinstance(garment_fitting, bool):
        raise ValueError("试衣图标记格式不正确。")
    if garment_fitting:
        if "garment" not in refs or "body" not in spec:
            raise ValueError("体型试衣参考须同时提供试衣图和身材参数。")
        spec["garment_fitting"] = True
    accessories = body.get("accessories", [])
    if not isinstance(accessories, list) or len(accessories) > 9:
        raise ValueError("配饰选项格式不正确。")
    spec["accessories"] = [read_text(item, 18, "配饰", required=True) for item in accessories]
    return req_id, spec


def create_app(worker, *, worker_alive=None, worker_status=None, refresh_connections=None,
               accounts=True, secure_cookie=False, image_editor=None):
    static_dir = Path(__file__).resolve().parent.parent
    app = Flask(__name__, static_folder=None)
    app.config.update(
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
        MAX_CONTENT_LENGTH=VIDEO_LIMIT + MIB, MAX_FORM_PARTS=4, MAX_FORM_MEMORY_SIZE=128 * 1024,
    )
    store = worker.store
    credential_lock = worker.credentials_lock
    worker.managed = accounts
    if accounts:
        register_console(app, worker, secure_cookie=secure_cookie, worker_alive=worker_alive)
    else:
        with store.connection() as db:
            if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise ValueError("已启用账号的数据目录不能用于单人演示。")
        app.get("/api/account/session")(lambda: jsonify(enabled=False, user=None))
    image_edit_lock = Lock()
    reference_check_lock = Lock()
    image_model = os.getenv("JINYAN_SEEDREAM_MODEL", "").strip()
    image_jobs = ImageJobs(store)
    app.extensions["jinyan_image_jobs"] = image_jobs
    previews = VideoPreviews(store)
    app.extensions["jinyan_video_previews"] = previews
    app.extensions["jinyan_worker_status"] = worker_status

    def edit_image(model, prompt, images):
        if image_editor is not None:
            return image_editor(model, prompt, images)
        editor = Ark(worker.ark.key)
        with editor.http:
            return editor.edit_reference_image(model, prompt, images)

    def run_image_jobs(stop):
        while not stop.is_set():
            if image_model and worker.ark.ready and image_edit_lock.acquire(blocking=False):
                try:
                    if image_jobs.tick(edit_image):
                        continue
                except sqlite3.Error:
                    app.logger.warning("Image task queue temporarily unavailable")
                finally:
                    image_edit_lock.release()
            stop.wait(1)

    app.extensions["run_jinyan_image_jobs"] = run_image_jobs

    @app.before_request
    def local_only():
        g.user = None
        if not request.path.startswith("/api/"):
            return
        g.request_id = uuid4().hex
        g.request_started = time.monotonic()
        if request.remote_addr not in ("127.0.0.1", "::1"):
            abort(403, "金颜预览仅供本机使用。")
        origin = request.headers.get("Origin")
        if request.headers.get("Sec-Fetch-Site") == "cross-site" or (origin and origin != request.host_url.rstrip("/")):
            abort(403, "仅接受本站的 API 请求。")
        if refresh_connections and request.path not in ("/api/health", "/api/ready"):
            refresh_connections()
        if not accounts:
            return
        g.user = store.control.session(request.cookies.get(COOKIE))
        if request.path in ("/api/health", "/api/ready", "/api/account/session", "/api/account/login"):
            return
        if not g.user:
            abort(401, "请先登录金颜。")
        if request.path.startswith("/api/admin/") and g.user["role"] != "admin":
            abort(403, "需要管理员权限。")

    @app.after_request
    def response_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api/"):
            is_thumbnail = request.endpoint == "scene_image" and request.args.get("thumbnail") == "1"
            if not is_thumbnail or response.status_code not in (200, 304):
                response.headers["Cache-Control"] = "no-store"
            if ident := g.get("request_id"):
                response.headers["X-Request-Id"] = ident
                milliseconds = round((time.monotonic() - g.request_started) * 1000, 1)
                route = request.url_rule.rule if request.url_rule else "unknown"
                if response.status_code >= 400 or milliseconds >= 1000 or request.method == "POST" and route == "/api/jobs":
                    app.logger.log(logging.WARNING if response.status_code >= 500 else logging.INFO,
                                   "%s", json.dumps({"event": "http_request", "request_id": ident, "method": request.method,
                                                     "route": route, "status": response.status_code, "elapsed_ms": milliseconds}))
                if accounts and g.user and response.status_code >= 400:
                    try:
                        store.control.log(g.user["id"], "request", ident, f"{request.method} {route} {response.status_code}")
                    except sqlite3.Error:
                        app.logger.warning("Could not save the request record %s", ident)
        return response

    @app.errorhandler(HTTPException)
    def http_error(error):
        if not request.path.startswith("/api/"):
            return error
        message = "素材大小超出上传限制。" if error.code == 413 else error.description
        return jsonify(error=message), error.code

    @app.errorhandler(ValueError)
    def invalid(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(SettingsConflict)
    def conflict(error):
        return jsonify(error=str(error)), 409

    @app.errorhandler(QueueFull)
    def full(error):
        return jsonify(error=str(error)), 429

    @app.errorhandler(InsufficientPoints)
    def insufficient_points(error):
        return jsonify(error=str(error)), 402

    @app.get("/")
    @app.get("/<path:filename>")
    def frontend(filename="index.html"):
        if filename in CONSOLE_VIEWS:
            if not accounts:
                abort(404)
            user = store.control.session(request.cookies.get(COOKIE))
            if filename == "login" and user:
                return redirect("/")
            if filename != "login" and not user:
                return redirect("/login")
            if filename in ADMIN_VIEWS and user["role"] != "admin":
                abort(403)
            response = send_from_directory(static_dir, "console.html", max_age=0)
            response.headers["Cache-Control"] = "no-store"
            return response
        if accounts and (filename == "index.html" or filename in VIEWS) and not store.control.session(request.cookies.get(COOKIE)):
            return redirect("/login")
        if filename in VIEWS:
            filename = "index.html"
        if filename not in STATIC:
            abort(404)
        return send_from_directory(static_dir, filename, max_age=0)

    @app.get("/api/health")
    def health():
        return jsonify(status="ok")

    @app.get("/api/ready")
    def ready():
        if worker_alive is not None and not worker_alive():
            abort(503, "任务进程未启动。")
        if worker.stalled_workers():
            abort(503, "任务进程长时间没有更新。")
        try:
            with store.connection() as db:
                db.execute("SELECT id FROM jobs LIMIT 1").fetchone()
            heartbeat = worker_status() if worker_status else None
            if worker_status and heartbeat is None:
                abort(503, "当前版本的任务进程尚未就绪。")
        except sqlite3.Error:
            abort(503, "任务数据库暂不可读。")
        try:
            reserve_space(store.root, 0)
        except (OSError, MediaError):
            abort(503, "工作目录剩余空间不足或不可用。")
        report = dict(
            status="ready", generation_ready=worker.generation.ready, local_video_ready=worker.local_video_ready,
            white_model_ready=worker.runninghub.ready,
            business_ready=bool(worker.generation.ready and worker.local_video_ready),
        )
        if heartbeat:
            report.update(heartbeat, business_ready=bool(heartbeat["generation_ready"] and heartbeat["local_video_ready"]))
        if revision := app.config.get("RELEASE_REVISION"):
            report["revision"] = revision
        return jsonify(report)

    @app.get("/api/config")
    def config():
        relay = worker.generation_provider == "toapis"
        auxiliary_allowed = not g.user or g.user["account_type"] == "internal"
        result = dict(
            provider="ToAPIs 中转" if relay else "火山方舟",
            generation_provider="toapis" if relay else "ark", generation_ready=worker.generation.ready,
            local_video_ready=worker.local_video_ready, video_upload_limit=VIDEO_UPLOAD_LIMIT if relay else VIDEO_LIMIT,
            share_links_ready=worker.share_resolver.ready,
            image_edit_ready=bool(image_model and worker.ark.ready and auxiliary_allowed),
            white_model_ready=worker.runninghub.ready and auxiliary_allowed,
        )
        settings = store.control.settings() if accounts else {**DEFAULTS, "default_model": "seedance-2.0"}
        result.update({key: settings[key] for key in ("models", "default_model", "default_duration", "default_audio",
                                                      "default_resolution", "default_ratio", "paused")})
        result["video_options"] = capabilities()
        result["reference_video_options"] = {
            model: {"min": 2, "max": min(seconds, REFERENCE_SECONDS_LIMIT) if relay else seconds}
            for model, seconds in REFERENCE_DURATIONS.items()
        }
        if accounts:
            result.update(managed=True, share_links_ready=settings["links_enabled"] and worker.share_resolver.ready)
        return jsonify(result)

    @app.post("/api/images/prepare/<operation>")
    def prepare_image(operation):
        if g.user and g.user["account_type"] != "internal":
            abort(403, "素材图片处理仅对内部账号开放。")
        if accounts and store.control.settings()["paused"]:
            abort(503, "工作台已暂停接收新任务。")
        request.max_content_length = 17 * MIB
        if operation not in IMAGE_EDIT_PROMPTS and operation != "try-on":
            abort(404)
        if not image_model or not worker.ark.ready:
            abort(503, "管理员尚未启用 Seedream 素材处理。可直接使用原图继续复刻。")
        background = request.args.get("async") == "1"
        if not background and not image_edit_lock.acquire(blocking=False):
            abort(429, "有参考图正在处理，请稍后重试。")
        try:
            upload = request.files.get("file")
            if upload is None:
                abort(400, "请先选一张参考图。")
            captures = [upload]
            profile = None
            if operation == "try-on":
                mannequin = request.files.get("body")
                if mannequin is None:
                    abort(400, "请先生成有效的体型白模参考。")
                raw_profile = request.form.get("profile")
                if raw_profile is None:
                    raw_body = {key: request.form.get(key, type=int) for key in ("height", "weight")}
                else:
                    try:
                        raw_body = json.loads(raw_profile)
                    except json.JSONDecodeError:
                        abort(400, "身材参数格式不正确。")
                profile = read_body_profile(raw_body)
                captures.append(mannequin)
                prompt = (f"将图1里的服装穿在图2的无脸白模上。体型参考{describe_body(profile)}。"
                          "以图2的肩、胸、腰、臀和四肢比例为准，呈现图1服装的款式、材质、花纹以及贴合和垂坠。"
                          "生成全身试衣参考图，保留无脸模特、素色背景、无文字。")
            else:
                prompt = IMAGE_EDIT_PROMPTS[operation]
            if background:
                try:
                    ident = str(UUID(request.form.get("request_id", "")))
                except ValueError:
                    abort(400, "图片任务请求编号不正确。")
                owner = g.user["id"] if g.user else None
                assets = [save_upload(store, "image", upload, owner=owner)["id"] for upload in captures]
                try:
                    task = image_jobs.create(ident, owner, operation, {
                        "assets": assets, "profile": profile, "model": image_model, "prompt": prompt,
                    })
                except RequestConflict:
                    abort(409, "该图片任务请求编号已被使用。")
                return jsonify(task), 202
            result = edit_image(image_model, prompt, [uploaded_image_reference(upload) for upload in captures])
            return send_file(result, mimetype="image/jpeg", download_name="prepared-reference.jpg")
        except ArkError as error:
            message = str(error)
            if error.uncertain:
                message += " 此次请求可能已处理，请确认费用或等待后再试。"
            abort(502, message)
        finally:
            if not background:
                image_edit_lock.release()

    @app.get("/api/images/jobs")
    def latest_image_job():
        operation = request.args.get("operation")
        if operation not in (*IMAGE_EDIT_PROMPTS, "try-on"):
            abort(400, "不支持的图片处理方式。")
        return jsonify(job=image_jobs.for_owner(g.user["id"] if g.user else None, operation=operation))

    @app.get("/api/images/history")
    def image_job_history():
        operation = request.args.get("operation", "")
        state = request.args.get("state", "")
        offset = request.args.get("offset", 0, type=int)
        if operation and operation not in (*IMAGE_EDIT_PROMPTS, "try-on"):
            abort(400, "不支持的图片处理方式。")
        if state and state not in ("queued", "running", "succeeded", "failed", "uncertain"):
            abort(400, "不支持的图片任务状态。")
        if not 0 <= offset <= 100_000:
            abort(400, "图片任务列表偏移量无效。")
        before = None
        if cursor := request.args.get("before"):
            stamp, _, ident = cursor.partition("_")
            try:
                timestamp = float(stamp)
            except ValueError:
                abort(400, "图片任务列表游标无效。")
            if offset or not math.isfinite(timestamp) or not re.fullmatch(r"[a-f0-9]{32}", ident):
                abort(400, "图片任务列表游标无效。")
            before = (timestamp, ident)
        return jsonify(image_jobs.history(g.user["id"] if g.user else None, operation, state, offset, before))

    @app.get("/api/images/jobs/<ident>")
    def image_job(ident):
        job = image_jobs.for_owner(g.user["id"] if g.user else None, ident=ident)
        if not job:
            abort(404, "找不到该图片任务。")
        return jsonify(job)

    @app.get("/api/images/jobs/<ident>/result")
    def image_job_result(ident):
        job = image_jobs.for_owner(g.user["id"] if g.user else None, ident=ident)
        if not job or not job["result_url"] or not image_jobs.path(ident).is_file():
            abort(404, "找不到已归档的参考图。")
        return send_file(image_jobs.path(ident), mimetype="image/jpeg", conditional=True)

    @app.post("/api/links/resolve")
    def resolve_share_link():
        request.max_content_length = 16 * 1024
        body = request.get_json()
        message = read_text(body.get("url", "") if isinstance(body, dict) else "", 3000, "分享链接", required=True)
        share_url = share_address(message)
        if accounts and not store.control.settings()["links_enabled"]:
            abort(403, "链接解析未启用，请上传视频文件。")
        if not worker.share_resolver.ready:
            abort(503, "分享链接解析未配置，请上传视频或使用 HTTPS 视频文件直链。")
        try:
            url = worker.share_resolver(share_url)
            if g.user:
                store.control.log(g.user["id"], "link_resolved", "share")
            return jsonify(share_url=share_url, url=url)
        except LinkError as error:
            abort(502, str(error))

    @app.post("/api/config/ark")
    def register_ark_key():
        if accounts:
            abort(404)
        if worker.generation_provider == "toapis":
            abort(409, "新任务使用服务端配置的 ToAPIs 渠道。")
        request.max_content_length = 1024
        payload = request.get_json()
        key = payload.get("key") if isinstance(payload, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{12,256}", key.strip()):
            abort(400, "请填写完整的火山方舟 API Key。")
        with credential_lock:
            if worker.ark.ready:
                abort(409, "此进程已配置 Key。如需更换，请重启金颜后端。")
            try:
                worker.ark.register_key(key.strip())
            except ArkError as error:
                return jsonify(error=str(error)), error.status or 502
        return config()

    @app.post("/api/white-model/jobs")
    def create_white_model_job():
        if g.user and g.user["account_type"] != "internal":
            abort(403, "白模转换仅对内部账号开放。")
        owner = g.user["id"] if g.user else None
        request.max_content_length = 16 * 1024
        body = request.get_json()
        if not isinstance(body, dict):
            abort(400, "请选择一段参考视频。")
        try:
            req_id = str(UUID(body.get("request_id", "")))
        except (ValueError, AttributeError, TypeError):
            abort(400, "请求单号格式不正确。")
        ref = checked_ref(store, body.get("video"), "video", "seedance-2.5", owner=owner)
        if ref.keys() & {"asset_id", "white_job_id", "real_avatar_group_id"}:
            abort(400, "转白模请上传原始参考视频，或选择支持的分享链接。")
        if "url" in ref and not under(public_https(ref["url"]).hostname.rstrip("."), MEDIA_HOSTS):
            abort(400, "请先下载原视频，再上传文件转换白模。")
        metadata = store.asset(ref["upload_id"])["metadata"] if "upload_id" in ref else None
        spec = {"model": WHITE_MODEL, "title": read_text(body.get("title", "参考视频 · 白模"), 160, "任务名称", required=True),
                "duration": round(metadata["duration"], 1) if metadata else None, "references": {"video": ref}}
        try:
            with credential_lock:
                job = store.request_receipt(req_id, spec, owner=owner)
                if job is None:
                    settings = store.control.settings() if accounts else None
                    if settings and settings["paused"]:
                        abort(503, "工作台已暂停接收新任务。")
                    if not worker.runninghub.ready:
                        abort(503, "管理员尚未配置 RunningHub 白模。")
                    if "share_url" in ref and (not worker.share_resolver.ready or settings and not settings["links_enabled"]):
                        abort(503, "分享链接解析未配置，请上传视频文件转换白模。")
                    job = store.create(req_id, spec, owner=owner, config=worker.bind_settings(settings, "runninghub"),
                                       provider="runninghub")
        except RequestConflict:
            abort(409, "该请求单号已用于其他任务。")
        return jsonify(view_job(job)), 202

    @app.post("/api/config/tos")
    def register_tos():
        if accounts:
            abort(404)
        if worker.generation_provider == "toapis":
            abort(409, "ToAPIs 渠道使用自身的素材上传接口。")
        request.max_content_length = 16 * 1024
        payload = request.get_json()
        if not isinstance(payload, dict):
            abort(400, "请填写 TOS 桶名和访问凭据。")
        bucket = read_text(payload.get("bucket", ""), 63, "桶名", required=True)
        region = read_text(payload.get("region", DEFAULT_TOS_REGION), 32, "TOS 地域", required=True)
        access = read_text(payload.get("access", ""), 256, "Access Key ID", required=True)
        secret = read_text(payload.get("secret", ""), 256, "Secret Access Key", required=True)
        token = read_text(payload.get("token", ""), 8192, "会话 Token")
        if not BUCKET_NAME.fullmatch(bucket) or not all(re.fullmatch(r"[A-Za-z0-9+/=_-]{8,256}", field) for field in (access, secret)):
            abort(400, "TOS 桶名或访问凭据格式不正确。")
        with credential_lock:
            if worker.storage is not None:
                abort(409, "此进程已配置 TOS。如需更换，请重启金颜后端。")
            storage = TosStorage.configure(bucket, access, secret, token=token or None, region=region)
            storage.check_bucket()
            worker.storage = storage
        return config()

    def scene_view(item):
        metadata = json.loads(item["metadata"])
        name = item["display_name"] or Path(item["name"].replace("\\", "/")).stem or "场景参考图"
        editable = not g.user or item["owner_id"] == g.user["id"]
        return {
            "id": item["id"], "name": name, "image_url": f"/api/scenes/{item['id']}/image",
            "thumbnail_url": f"/api/scenes/{item['id']}/image?thumbnail=1",
            "folder_id": item["folder_id"] if editable else None, "description": item["description"],
            "editable": editable,
            "created_at": item["created_at"], "revision": item["revision"],
            "width": metadata.get("width"), "height": metadata.get("height"),
        }

    def scene_folder(value):
        if value is None or value == "":
            return None
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
            abort(400, "文件夹编号无效。")
        if not store.scene_folder_exists(value, g.user["id"] if g.user else None):
            abort(404, "未找到场景文件夹。")
        return value

    @app.get("/api/scenes")
    def scenes():
        owner = g.user["id"] if g.user else None
        if request.args.get("view") == "page":
            folder = scene_folder(request.args.get("folder"))
            scope = request.args.get("scope", "owned")
            sort = request.args.get("sort", "recent")
            if scope not in ("owned", "all") or sort not in ("recent", "name"):
                abort(400, "无效的场景筛选或排序方式。")
            query = read_text(request.args.get("q", ""), 160, "场景搜索")
            offset = request.args.get("offset", 0, type=int)
            if not 0 <= offset < 2**31:
                abort(400, "场景分页位置无效。")
            items, next_offset = scene_library.page(
                store, owner, folder=folder, all_folders=request.args.get("all_folders") == "1",
                owned=scope == "owned", query=query, sort=sort, offset=offset,
            )
            return jsonify(items=[scene_view(item) for item in items], next_offset=next_offset,
                           folders=store.scene_folders(owner, include_archived=True))
        return jsonify(items=[scene_view(item) for item in store.scene_assets(owner=owner)],
                       folders=store.scene_folders(owner))

    def folder_name(value):
        name = read_text(value, 80, "文件夹名称", required=True)
        if any(char in name for char in "/\\") or name in (".", ".."):
            abort(400, "文件夹名称请使用普通文字。")
        return name

    @app.post("/api/scenes/folders")
    def create_scene_folder():
        request.max_content_length = 2 * 1024
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400, "请填写文件夹名称。")
        name = folder_name(data.get("name"))
        parent = scene_folder(data.get("parent_id"))
        try:
            folder = store.add_scene_folder(name, parent, g.user["id"] if g.user else None)
        except RequestConflict:
            abort(409, "当前目录已有同名文件夹。")
        return jsonify(folder), 201

    @app.put("/api/scenes/folders/<ident>")
    def update_scene_folder(ident):
        request.max_content_length = 2 * 1024
        data = request.get_json()
        if not isinstance(data, dict) or type(data.get("archived")) is not bool or type(data.get("revision")) is not int:
            abort(400, "请提交有效的文件夹资料。")
        parent = scene_folder(data.get("parent_id"))
        try:
            folder = scene_library.update_folder(
                store, g.user["id"] if g.user else None, ident, name=folder_name(data.get("name")),
                parent=parent, revision=data["revision"], archived=data["archived"],
            )
        except RequestConflict as error:
            abort(409, str(error))
        if folder is None:
            abort(404, "未找到场景文件夹。")
        return jsonify(folder)

    @app.post("/api/scenes")
    def add_scene():
        request.max_content_length = 9 * MIB
        upload = request.files.get("file")
        if not upload or not upload.filename:
            abort(400, "请先选择场景图片。")
        folder = scene_folder(request.form.get("folder_id"))
        asset = save_upload(store, "image", upload, scene=True, scene_folder=folder, owner=g.user["id"] if g.user else None)
        return jsonify(scene_view(store.scene_assets(asset["id"])[0])), 201

    @app.put("/api/scenes/<asset_id>")
    def update_scene(asset_id):
        request.max_content_length = 8 * 1024
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400, "请填写场景资料。")
        name = read_text(data.get("name"), 160, "场景名称", required=True)
        description = read_text(data.get("description", ""), 600, "场景说明")
        revision = data.get("revision")
        if type(revision) is not int or not 0 <= revision < 2**53:
            abort(400, "场景资料版本无效。")
        folder = scene_folder(data.get("folder_id"))
        try:
            updated = store.update_scene_details(asset_id, name=name, description=description, folder_id=folder, revision=revision,
                                                 owner=g.user["id"] if g.user else None)
        except RequestConflict:
            abort(409, "场景资料刚被修改，请关闭并重新打开预览。")
        if not updated:
            abort(404, "未找到该场景图片。")
        return jsonify(scene_view(store.scene_assets(asset_id)[0]))

    @app.get("/api/scenes/<asset_id>/image")
    def scene_image(asset_id):
        owner = g.user["id"] if g.user and not g.user["is_super_admin"] else None
        items = store.scene_assets(asset_id, owner=owner)
        if not items:
            abort(404, "未找到该场景图片。")
        item = items[0]
        path = store.uploads / item["filename"]
        if not path.is_file():
            abort(404, "场景图片文件已丢失。")
        if g.user and item["owner_id"] != g.user["id"] and not item["shared"]:
            store.control.log(g.user["id"], "admin_scene_access", asset_id)
        if request.args.get("thumbnail") == "1":
            stat = path.stat()
            etag = f"thumb320-v1-{asset_id}-{stat.st_size}-{stat.st_mtime_ns}"
            if request.if_none_match.contains(etag):
                response = app.response_class(status=304)
                response.set_etag(etag)
            else:
                with Image.open(path) as image:
                    image.draft("RGB", (320, 320))
                    image = ImageOps.exif_transpose(image)
                    image.thumbnail((320, 320))
                    thumb = BytesIO()
                    image.convert("RGB").save(thumb, "JPEG", quality=79)
                    thumb.seek(0)
                response = send_file(thumb, mimetype="image/jpeg", etag=etag)
            response.headers["Cache-Control"] = "private, max-age=0, must-revalidate"
            return response
        return send_file(path, mimetype=item["mime"], conditional=True)

    @app.get("/api/scenes/<asset_id>")
    def scene_record(asset_id):
        items = store.scene_assets(asset_id, owner=g.user["id"] if g.user else None)
        if not items or not (store.uploads / items[0]["filename"]).is_file():
            abort(404, "该场景已不可用。")
        return jsonify(scene_view(items[0]))

    @app.post("/api/assets")
    def assets():
        upload = request.files.get("file")
        kind = request.form.get("kind")
        if kind not in ("video", "image") or not upload or not upload.filename:
            abort(400, "请选择要上传的素材文件和类型。")
        item = save_upload(store, kind, upload, owner=g.user["id"] if g.user else None)
        return jsonify({key: item[key] for key in ("id", "name", "kind", "size", "metadata")}), 201

    @app.get("/api/assets/<ident>/content")
    def own_asset_content(ident):
        owner = g.user["id"] if g.user else None
        asset = store.asset(ident) if re.fullmatch(r"[a-f0-9]{32}", ident) else None
        if not asset or asset["owner_id"] != owner and not asset["shared"]:
            abort(404, "找不到可读取的参考素材。")
        path = store.uploads / asset["filename"]
        if not path.is_file():
            abort(404, "参考素材原文件已不可用。")
        return send_file(path, mimetype=asset["mime"], conditional=True, download_name=asset["name"])

    @app.post("/api/references/validate")
    def validate_draft_refs():
        request.max_content_length = 32 * 1024
        body = request.get_json()
        if not isinstance(body, dict) or body.get("model") not in MODELS:
            abort(400, "草稿模型无效。")
        refs = body.get("references")
        if not isinstance(refs, dict) or not refs.keys() <= REFERENCE_FIELDS:
            abort(400, "草稿参考格式无效。")
        validate_available_refs(store, body["model"], refs, g.user["id"] if g.user else None, worker.generation_provider)
        return jsonify(valid=True)

    @app.post("/api/jobs")
    def create():
        request.max_content_length = 32 * 1024
        owner = g.user["id"] if g.user else None
        body = request.get_json()
        req_id, spec = read_spec(store, body)
        expected_rate = body.get("points_rate_revision") if accounts else None
        if expected_rate is not None and (type(expected_rate) is not int or expected_rate < 0):
            abort(400, "积分报价版本无效。")
        quoted = body.get("points_quote") if accounts else None
        expected_points = None
        if quoted is not None:
            if not isinstance(quoted, dict) or type(quoted.get("points")) is not int or quoted["points"] < 0:
                abort(400, "积分报价格式无效。")
            if read_output_options(quoted) != read_output_options(spec):
                abort(409, "生成参数已变化，请重新确认积分预估。")
            expected_points = quoted["points"]
        try:
            with credential_lock:
                job = store.request_receipt(req_id, spec, owner=owner)
                if job is None:
                    config = store.control.settings() if accounts else None
                    if config and config["paused"]:
                        abort(503, "工作台已暂停接收新任务。")
                    if config and spec["model"] not in config["models"]:
                        abort(400, "该模型已停用，请重新选择模型。")
                    channel = worker.generation_provider
                    refs = spec["references"]
                    video = refs["video"]
                    if not worker.generation.ready:
                        abort(503, "尚未配置金颜的生成渠道 API Key。")
                    if channel != "toapis" and any("real_avatar_group_id" in ref for ref in refs.values()):
                        abort(400, "ToAPIs 真人认证组只能用于中转任务。")
                    if video.keys() & {"upload_id", "white_job_id"} and not worker.local_video_ready:
                        abort(503, "本地视频需要私有 TOS，或改用 HTTPS 文件直链、方舟素材 ID。")
                    if "share_url" in video and (not worker.share_resolver.ready or config and not config["links_enabled"]):
                        abort(503, "分享链接解析未配置，请上传视频或使用 HTTPS 文件直链。")
                    validate_available_refs(store, spec["model"], refs, owner, channel)
                    if white_job_id := video.get("white_job_id"):
                        check_white_reference(store, white_job_id, spec["model"])
                    if channel == "toapis":
                        check_references(store, spec)
                    job = store.create(req_id, spec, owner=owner, config=worker.bind_settings(config, channel), expected_rate=expected_rate,
                                       expected_points=expected_points, provider=channel)
        except RequestConflict:
            abort(409, "这个请求单号已用于不同的任务。")
        return jsonify(view_job(job)), 202

    @app.post("/api/jobs/quote")
    def quote_job():
        if not accounts:
            abort(404)
        request.max_content_length = 32 * 1024
        body = request.get_json()
        _, spec = read_spec(store, body, owner=g.user["id"])
        output = read_output_options(spec)
        if output["model"] not in store.control.settings()["models"]:
            abort(400, "该模型当前未开放。")
        validate_available_refs(store, spec["model"], spec["references"], g.user["id"], worker.generation_provider)
        if ident := spec["references"]["video"].get("white_job_id"):
            check_white_reference(store, ident, spec["model"])
        if worker.generation_provider == "toapis":
            check_references(store, spec)
        with store.connection() as db:
            seconds = wallet.reference_seconds(db, g.user["id"], spec["references"]["video"])
            return jsonify(**wallet.quote(db, g.user["id"], output["model"], output["duration"],
                                          resolution=output["resolution"], audio=spec["audio"], input_seconds=seconds), **output)

    @app.post("/api/references/check")
    def check_reference_video():
        request.max_content_length = 16 * 1024
        body = request.get_json()
        if not isinstance(body, dict) or body.get("model") not in MODELS:
            abort(400, "请选择参考视频对应的模型。")
        owner = g.user["id"] if g.user else None
        model = body["model"]
        video = checked_ref(store, body.get("video"), "video", model, owner=owner)
        if ident := video.get("upload_id"):
            asset = store.asset(ident)
            if not (store.uploads / asset["filename"]).is_file():
                abort(404, "上传的原始素材已不可用。")
            return jsonify(verified=True, metadata=asset["metadata"])
        if ident := video.get("white_job_id"):
            return jsonify(verified=True, metadata=check_white_reference(store, ident, model))
        url = video.get("url")
        if not url or not under(public_https(url).hostname.rstrip(".").lower(), MEDIA_HOSTS):
            return jsonify(verified=False, note="此来源可按原有渠道规则提交，视频编码与时长需上传原文件核验。")
        if not reference_check_lock.acquire(blocking=False):
            abort(429, "已有视频正在预检，请稍后重试。")
        try:
            reserve_space(store.root, VIDEO_LIMIT)
            with TemporaryDirectory(prefix="reference-check-", dir=store.root) as directory:
                path = Path(directory) / "reference"
                worker.runninghub.fetch_source(url, path)
                if worker.generation_provider == "toapis" and path.stat().st_size > VIDEO_UPLOAD_LIMIT:
                    abort(400, "ToAPIs 参考文件超过 50 MB。")
                metadata = probe_video(path)
                metadata["size"] = path.stat().st_size
                model_video_constraints(metadata, model)
                if worker.generation_provider == "toapis" and metadata["duration"] > REFERENCE_SECONDS_LIMIT:
                    abort(400, f"ToAPIs 参考视频不得超过 {REFERENCE_SECONDS_LIMIT} 秒。")
            if owner:
                now = time.time()
                with store.connection() as db:
                    db.execute("DELETE FROM reference_checks WHERE expires_at<=?", (now,))
                    db.execute("""INSERT INTO reference_checks VALUES (?,?,?,?)
                                  ON CONFLICT(owner_id,url_hash) DO UPDATE SET metadata=excluded.metadata,expires_at=excluded.expires_at""",
                               (owner, hashlib.sha256(url.encode()).hexdigest(), json.dumps(metadata), now + 300))
            return jsonify(verified=True, metadata=metadata)
        except ArkError as error:
            abort(422, str(error))
        finally:
            reference_check_lock.release()

    @app.get("/api/jobs")
    def history():
        offset = request.args.get("offset", 0, type=int)
        if not 0 <= offset < 2**63:
            abort(400, "任务列表偏移量无效。")
        status = request.args.get("status", "")
        if status and status not in JOB_GROUPS:
            abort(400, "任务状态筛选无效。")
        search = read_text(request.args.get("q", ""), 160, "任务搜索")
        cursor = request.args.get("before", "")
        before = None
        if cursor:
            stamp, _, key = cursor.partition("_")
            try:
                timestamp = float(stamp)
            except ValueError:
                abort(400, "任务列表游标无效。")
            if offset or not re.fullmatch(r"[a-f0-9]{32}", key) or not math.isfinite(timestamp):
                abort(400, "任务列表游标无效。")
            before = (timestamp, key)
        rows = store.history(51, offset, states=JOB_GROUPS.get(status, ()), search=search, before=before,
                             owner=g.user["id"] if g.user else None)
        page = rows[:50]
        last = page[-1] if len(rows) > 50 else None
        return jsonify(
            jobs=[view_job(job) for job in page],
            next_offset=offset + 50 if last else None,
            next_cursor=f"{last['created_at']}_{last['id']}" if last else None,
        )

    @app.get("/api/jobs/receipts/<request_id>")
    def job_receipt(request_id):
        try:
            req_id = str(UUID(request_id))
        except ValueError:
            abort(404, "尚未找到该请求的任务回执。")
        job = store.find_receipt(req_id, g.user["id"] if g.user else None)
        if job is None:
            abort(404, "尚未找到该请求的任务回执。")
        return jsonify(view_job(job))

    @app.get("/api/jobs/status")
    def job_statuses():
        keys = tuple(dict.fromkeys(request.args.getlist("id")))
        if not 1 <= len(keys) <= 50 or any(not re.fullmatch(r"[a-f0-9]{32}", key) for key in keys):
            abort(400, "每次可查询 1–50 个任务编号。")
        rows = store.job_statuses(keys, g.user["id"] if g.user else None)
        return jsonify(jobs=[view_job(job) for job in rows])

    def job_or_404(job_id, *, private=False):
        job = store.get(job_id)
        if not job or g.user and job["owner_id"] != g.user["id"] and g.user["role"] != "admin":
            abort(404, "没有找到该任务。")
        if g.user and job["owner_id"] != g.user["id"]:
            if private and not g.user["is_super_admin"]:
                abort(403, "此操作需要任务所有者或超级管理员权限。")
            store.control.log(g.user["id"], "admin_job_access", job_id, request.url_rule.rule)
        return job

    @app.get("/api/jobs/<job_id>")
    def detail(job_id):
        return jsonify(view_job_for(job_or_404(job_id), g.user))

    @app.get("/api/jobs/<job_id>/repeat-spec")
    def repeat_spec(job_id):
        job = job_or_404(job_id)
        if g.user and job["owner_id"] != g.user["id"]:
            abort(404, "没有找到该任务。")
        spec = json.loads(job["spec"])
        if job["state"] not in ("succeeded", "failed", "cancelled", "expired") or spec["model"] == WHITE_MODEL:
            abort(409, "请先核对或恢复原任务。")
        if job["provider"] != worker.generation_provider:
            abort(409, "当前生成渠道已改变，请在复刻面板重新确认参考素材。")
        if g.user and spec["model"] not in store.control.settings()["models"]:
            abort(409, "原模型已停用。")
        validate_available_refs(store, spec["model"], spec["references"], job["owner_id"], job["provider"])
        return jsonify(spec=spec)

    @app.post("/api/jobs/<job_id>/cancel")
    def cancel(job_id):
        job = job_or_404(job_id, private=True)
        if job["state"] != "cancelled" and not store.transition(job_id, "queued", "cancelled"):
            abort(409, "任务已开始处理，无法在本地取消。")
        return jsonify(view_job_for(job_or_404(job_id), g.user))

    @app.post("/api/jobs/<job_id>/resume")
    def resume(job_id):
        job = job_or_404(job_id)
        client = worker.job_provider(job)
        if client is None or not client.ready:
            abort(503, "请先配置原任务生成渠道的 API Key。")
        if not worker.original_account(job, client):
            abort(409, "请恢复原任务渠道账号的凭据后再继续。")
        target = {"query_failed": "provider_queued", "archive_failed": "downloading"}.get(job["state"])
        if target is None or not job["task_id"] or not store.transition(job_id, job["state"], target):
            abort(409, "该任务当前无需恢复。")
        return jsonify(view_job_for(job_or_404(job_id), g.user))

    @app.post("/api/jobs/<job_id>/reconcile")
    def reconcile(job_id):
        if accounts and g.user["role"] != "admin":
            abort(403, "关联待核对的上游单号需要管理员处理。")
        job = job_or_404(job_id)
        white = job["provider"] == "runninghub"
        if white and accounts and not g.user["is_super_admin"]:
            abort(403, "白模原单需要超级管理员核实。")
        request.max_content_length = 4096
        payload = request.get_json()
        task_id = payload.get("task_id") if isinstance(payload, dict) else None
        relay = job["provider"] == "toapis"
        task_id = job["request_id"] if relay and task_id in (None, "") else task_id
        pattern = RUNNINGHUB_TASK_ID if white else RELAY_TASK_ID if relay else TASK_ID
        if not isinstance(task_id, str) or not pattern.fullmatch(task_id):
            abort(400, "请输入完整的上游任务单号。")
        if job["task_id"] == task_id:
            return jsonify(view_job_for(job, g.user))
        if job["state"] != "submit_unknown":
            abort(409, "只有提交结果待核对的任务可以关联上游单号。")
        review = None
        if white and accounts:
            evidence = read_text(payload.get("evidence"), 500, "白模原单核实依据", required=True)
            if len(evidence) < 8:
                abort(400, "请记录从 RunningHub 控制台核对到的提交时间和工作流信息。")
            review = (g.user["id"], evidence)
        client = worker.job_provider(job)
        if client is None or not client.ready:
            abort(503, "请先配置原任务生成渠道的 API Key。")
        if not worker.original_account(job, client):
            abort(409, "请恢复原任务渠道账号的凭据后再核对。")
        try:
            receipt = client.query(task_id)
        except ArkError as error:
            return jsonify(error=str(error)), error.status or 502
        spec = json.loads(job["spec"])
        created_at = receipt.get("created_at")
        provider_id = receipt.get("id")
        if white:
            matching = provider_id == task_id and receipt.get("status") in ("queued", "running", "succeeded")
        else:
            matching = (isinstance(provider_id, str) and bool(RELAY_TASK_ID.fullmatch(provider_id))
                        and receipt.get("client_business_id") == job["request_id"]) if relay else provider_id == task_id
            matching = (matching and receipt.get("model") == (RELAY_MODELS if relay else MODELS)[spec["model"]]
                        and type(created_at) in (int, float)
                        and job["created_at"] - 120 <= created_at <= job["updated_at"] + 120)
        if not matching:
            abort(409, "上游单号与这条任务不匹配。")
        try:
            linked = store.transition(job_id, "submit_unknown", "provider_queued", task_id=provider_id, review=review)
        except RequestConflict:
            abort(409, "该上游单号已关联其他任务。")
        current = job_or_404(job_id)
        if not linked and current["task_id"] != provider_id:
            abort(409, "任务状态已变化，请刷新记录。")
        return jsonify(view_job_for(current, g.user))

    @app.get("/api/jobs/<job_id>/video")
    def video(job_id):
        job = job_or_404(job_id, private=True)
        path = store.output(job_id)
        if job["state"] != "succeeded" or not path.is_file():
            abort(404, "成片还不可用。")
        return send_file(
            path, mimetype="video/mp4", conditional=True, as_attachment=request.args.get("download") == "1",
            download_name=f"jinyan-{job_id}.mp4"
        )

    @app.route("/api/jobs/<job_id>/preview", methods=["GET", "POST"])
    def video_preview(job_id):
        job = job_or_404(job_id, private=True)
        if job["state"] != "succeeded" or not store.output(job_id).is_file():
            abort(404, "原视频还不可用。")
        preview = previews.request(job, enqueue=request.method == "POST", force=request.args.get("compat") == "1")
        return jsonify(preview), 202 if preview["state"] in ("queued", "running") else 200

    @app.get("/api/jobs/<job_id>/preview/video")
    def compatible_video(job_id):
        job = job_or_404(job_id, private=True)
        path = previews.path(job_id)
        if job["state"] != "succeeded" or not path.is_file():
            abort(404, "兼容预览还不可用。")
        return send_file(path, mimetype="video/mp4", conditional=True)

    return app
