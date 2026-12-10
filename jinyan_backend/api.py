"""Local single-user HTTP API for the JinYan workbench."""
import json
import math
from pathlib import Path
import re
import sqlite3
from threading import Lock
from uuid import UUID

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from .media import MIB, VIDEO_LIMIT, TosStorage, model_video_constraints, save_upload
from .seedance import MODELS, TASK_ID, ArkError, public_https
from .store import JOB_GROUPS, RequestConflict
from .toapis import MODELS as RELAY_MODELS, TASK_ID as RELAY_TASK_ID, VIDEO_UPLOAD_LIMIT, check_references
from .worker import view_job


STATIC = {
    "index.html", "app.js", "generation.js", "workspace.js", "data.js", "mannequin3d.js", "styles.css",
}
VIEWS = {"trending", "history", "scenes", "people"}
BUCKET_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
ASSET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,123}")
SOCIAL_SITES = ("xiaohongshu.com", "xhslink.com", "douyin.com", "tiktok.com", "bilibili.com")
REFERENCE_FIELDS = ("video", "garment", "character", "scene")


def read_text(value, limit, name, *, required=False):
    if not isinstance(value, str):
        raise ValueError(f"{name}格式不正确。")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError(f"{name}不可为空或超过 {limit} 字。")
    return value


def checked_ref(store, ref, role, model):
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
    if "asset_id" in ref:
        asset_id = read_text(ref["asset_id"], 130, "方舟素材 ID", required=True).removeprefix("asset://")
        if not ASSET_ID.fullmatch(asset_id):
            raise ValueError("方舟素材 ID 格式不正确。")
        return {"asset_id": asset_id}
    if "url" in ref:
        if role == "character":
            raise ValueError("人物图片请填写经授权的方舟素材 ID。")
        url = read_text(ref["url"], 4096, "素材地址", required=True)
        parts = public_https(url)
        host = parts.hostname.rstrip(".")
        if any(host == site or host.endswith("." + site) for site in SOCIAL_SITES):
            raise ValueError("平台分享页无法直接提交，请提供视频文件直链、上传文件或填写方舟素材 ID。")
        return {"url": url}
    if "upload_id" not in ref or role == "character":
        raise ValueError("参考素材来源不支持。")
    upload_id = read_text(ref["upload_id"], 32, "上传素材 ID", required=True)
    uploaded = store.asset(upload_id)
    if not uploaded or uploaded["kind"] != ("video" if role == "video" else "image"):
        raise ValueError("上传的参考素材不存在或类型不匹配。")
    if role == "video":
        model_video_constraints(uploaded["metadata"], model)
    return {"upload_id": upload_id}


def read_spec(store, body):
    if not isinstance(body, dict):
        raise ValueError("请求需要 JSON 对象。")
    try:
        req_id = str(UUID(body.get("request_id", "")))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("请求单号格式不正确。") from None
    model = body.get("model")
    if not isinstance(model, str) or model not in MODELS:
        raise ValueError("请选择 Seedance 2.0 或 2.5。")
    duration = body.get("duration")
    if type(duration) is not int or duration not in (5, 10, 15):
        raise ValueError("生成时长请选择 5、10 或 15 秒。")
    refs = body.get("references")
    if not isinstance(refs, dict) or "video" not in refs or not refs.keys() <= set(REFERENCE_FIELDS):
        raise ValueError("请提供参考视频。")
    spec = {
        "model": model,
        "duration": duration,
        "title": read_text(body.get("title", "视频复刻"), 160, "任务名称", required=True),
    }
    for name, default in (("audio", False), ("grain", False), ("lock_hair", True)):
        value = body.get(name, default)
        if not isinstance(value, bool):
            raise ValueError("开关设置格式不正确。")
        spec[name] = value
    spec["references"] = {name: checked_ref(store, ref, name, model) for name, ref in refs.items()}
    for name, limit, label in (("garment", 65, "穿搭"), ("character", 65, "人物"), ("scene", 65, "场景"), ("pose", 90, "姿势")):
        spec[name] = read_text(body.get(name, ""), limit, label)
    if brief := read_text(body.get("brief", ""), 120, "复刻要求"):
        spec["brief"] = brief
    for field, label in (("garment", "穿搭"), ("character", "人物")):
        if not spec[field] and field not in spec["references"]:
            raise ValueError(f"请填写{label}描述或提供参考素材。")
    if "body" in body:
        size = body["body"]
        fields = (("height", 150, 182), ("weight", 38, 68))
        if not isinstance(size, dict) or any(
            type(size.get(key)) is not int or not low <= size[key] <= high for key, low, high in fields
        ):
            raise ValueError("身高或体重超出选项范围。")
        spec["body"] = {key: size[key] for key, _, _ in fields}
    accessories = body.get("accessories", [])
    if not isinstance(accessories, list) or len(accessories) > 9:
        raise ValueError("配饰选项格式不正确。")
    spec["accessories"] = [read_text(item, 18, "配饰", required=True) for item in accessories]
    return req_id, spec


def create_app(worker, *, worker_alive=None):
    static_dir = Path(__file__).resolve().parent.parent
    app = Flask(__name__, static_folder=None)
    app.config.update(
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
        MAX_CONTENT_LENGTH=VIDEO_LIMIT + MIB, MAX_FORM_PARTS=4, MAX_FORM_MEMORY_SIZE=128 * 1024,
    )
    store = worker.store
    credential_lock = Lock()

    @app.before_request
    def local_only():
        if not request.path.startswith("/api/"):
            return
        if request.remote_addr not in ("127.0.0.1", "::1"):
            abort(403, "金颜预览仅供本机使用。")
        origin = request.headers.get("Origin")
        if request.headers.get("Sec-Fetch-Site") == "cross-site" or (origin and origin != request.host_url.rstrip("/")):
            abort(403, "仅接受本站的 API 请求。")

    @app.after_request
    def response_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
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

    @app.get("/")
    @app.get("/<path:filename>")
    def frontend(filename="index.html"):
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
        try:
            with store.connection() as db:
                db.execute("SELECT id FROM jobs LIMIT 1").fetchone()
        except sqlite3.Error:
            abort(503, "任务数据库暂不可读。")
        return jsonify(
            status="ready", generation_ready=worker.generation.ready, local_video_ready=worker.local_video_ready,
        )

    @app.get("/api/config")
    def config():
        relay = worker.relay is not None
        return jsonify(
            provider="ToAPIs 中转" if relay else "火山方舟", models=list(MODELS),
            generation_provider="toapis" if relay else "ark", generation_ready=worker.generation.ready,
            local_video_ready=worker.local_video_ready, video_upload_limit=VIDEO_UPLOAD_LIMIT if relay else VIDEO_LIMIT,
        )

    @app.post("/api/config/ark")
    def register_ark_key():
        if worker.relay is not None:
            abort(409, "金颜的新任务由服务端配置的 ToAPIs 渠道处理。")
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

    @app.post("/api/config/tos")
    def register_tos():
        if worker.relay is not None:
            abort(409, "ToAPIs 渠道使用自身的素材上传接口。")
        request.max_content_length = 16 * 1024
        payload = request.get_json()
        if not isinstance(payload, dict):
            abort(400, "请填写 TOS 桶名和访问凭据。")
        bucket = read_text(payload.get("bucket", ""), 63, "桶名", required=True)
        access = read_text(payload.get("access", ""), 256, "Access Key ID", required=True)
        secret = read_text(payload.get("secret", ""), 256, "Secret Access Key", required=True)
        token = read_text(payload.get("token", ""), 8192, "会话 Token")
        if not BUCKET_NAME.fullmatch(bucket) or not all(re.fullmatch(r"[A-Za-z0-9+/=_-]{8,256}", field) for field in (access, secret)):
            abort(400, "TOS 桶名或访问凭据格式不正确。")
        with credential_lock:
            if worker.storage is not None:
                abort(409, "此进程已配置 TOS。如需更换，请重启金颜后端。")
            storage = TosStorage.configure(bucket, access, secret, token=token or None)
            storage.check_bucket()
            worker.storage = storage
        return config()

    def scene_view(item):
        return {"id": item["id"], "name": Path(item["name"]).stem or "场景参考图",
                "image_url": f"/api/scenes/{item['id']}/image"}

    @app.get("/api/scenes")
    def scenes():
        return jsonify(items=[scene_view(item) for item in store.scene_assets()])

    @app.post("/api/scenes")
    def add_scene():
        request.max_content_length = 9 * MIB
        upload = request.files.get("file")
        if not upload or not upload.filename:
            abort(400, "请先选择场景图片。")
        return jsonify(scene_view(save_upload(store, "image", upload, scene=True))), 201

    @app.get("/api/scenes/<asset_id>/image")
    def scene_image(asset_id):
        items = store.scene_assets(asset_id)
        if not items:
            abort(404, "未找到该场景图片。")
        item = items[0]
        path = store.uploads / item["filename"]
        if not path.is_file():
            abort(404, "场景图片文件已丢失。")
        return send_file(path, mimetype=item["mime"], conditional=True)

    @app.post("/api/assets")
    def assets():
        upload = request.files.get("file")
        kind = request.form.get("kind")
        if kind not in ("video", "image") or not upload or not upload.filename:
            abort(400, "请选择要上传的素材文件和类型。")
        item = save_upload(store, kind, upload)
        return jsonify({key: item[key] for key in ("id", "name", "kind", "size", "metadata")}), 201

    @app.post("/api/jobs")
    def create():
        request.max_content_length = 32 * 1024
        req_id, spec = read_spec(store, request.get_json())
        try:
            job = store.request_receipt(req_id, spec)
            if job is None:
                if not worker.generation.ready:
                    abort(503, "尚未配置金颜的生成渠道 API Key。")
                if worker.relay is not None:
                    check_references(store, spec)
                elif any("real_avatar_group_id" in ref for ref in spec["references"].values()):
                    abort(400, "ToAPIs 真人认证组只能用于中转任务。")
                if "upload_id" in spec["references"]["video"] and not worker.local_video_ready:
                    abort(503, "本地视频需要私有 TOS，或改用 HTTPS 文件直链、方舟素材 ID。")
                job = store.create(req_id, spec)
        except RequestConflict:
            abort(409, "这个请求单号已用于不同的任务。")
        return jsonify(view_job(job)), 202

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
        rows = store.history(51, offset, states=JOB_GROUPS.get(status, ()), search=search, before=before)
        page = rows[:50]
        last = page[-1] if len(rows) > 50 else None
        return jsonify(
            jobs=[view_job(job) for job in page],
            next_offset=offset + 50 if last else None,
            next_cursor=f"{last['created_at']}_{last['id']}" if last else None,
        )

    def job_or_404(job_id):
        job = store.get(job_id)
        if not job:
            abort(404, "没有找到该任务。")
        return job

    @app.get("/api/jobs/<job_id>")
    def detail(job_id):
        return jsonify(view_job(job_or_404(job_id)))

    @app.post("/api/jobs/<job_id>/cancel")
    def cancel(job_id):
        job = job_or_404(job_id)
        if job["state"] != "cancelled" and not store.transition(job_id, "queued", "cancelled"):
            abort(409, "任务已开始处理，无法在本地取消。")
        return jsonify(view_job(job_or_404(job_id)))

    @app.post("/api/jobs/<job_id>/resume")
    def resume(job_id):
        job = job_or_404(job_id)
        client = worker.job_provider(job)
        if client is None or not client.ready:
            abort(503, "请先配置原任务生成渠道的 API Key。")
        target = {"query_failed": "provider_queued", "archive_failed": "downloading"}.get(job["state"])
        if target is None or not job["task_id"] or not store.transition(job_id, job["state"], target):
            abort(409, "该任务当前无需恢复。")
        return jsonify(view_job(job_or_404(job_id)))

    @app.post("/api/jobs/<job_id>/reconcile")
    def reconcile(job_id):
        job = job_or_404(job_id)
        request.max_content_length = 1024
        payload = request.get_json()
        task_id = payload.get("task_id") if isinstance(payload, dict) else None
        relay = job["provider"] == "toapis"
        task_id = job["request_id"] if relay and task_id in (None, "") else task_id
        if not isinstance(task_id, str) or not (RELAY_TASK_ID if relay else TASK_ID).fullmatch(task_id):
            abort(400, "请输入完整的上游任务单号。")
        if job["task_id"] == task_id:
            return jsonify(view_job(job))
        if job["state"] != "submit_unknown":
            abort(409, "只有提交结果待核对的任务可以关联上游单号。")
        client = worker.job_provider(job)
        if client is None or not client.ready:
            abort(503, "请先配置原任务生成渠道的 API Key。")
        try:
            receipt = client.query(task_id)
        except ArkError as error:
            return jsonify(error=str(error)), error.status or 502
        spec = json.loads(job["spec"])
        created_at = receipt.get("created_at")
        provider_id = receipt.get("id")
        matching = (isinstance(provider_id, str) and bool(RELAY_TASK_ID.fullmatch(provider_id))
                    and receipt.get("client_business_id") == job["request_id"]) if relay else provider_id == task_id
        if (not matching or receipt.get("model") != (RELAY_MODELS if relay else MODELS)[spec["model"]]
                or type(created_at) not in (int, float)
                or not job["created_at"] - 120 <= created_at <= job["updated_at"] + 120):
            abort(409, "上游单号与这条任务不匹配。")
        try:
            linked = store.transition(job_id, "submit_unknown", "provider_queued", task_id=provider_id)
        except RequestConflict:
            abort(409, "该上游单号已关联其他任务。")
        current = job_or_404(job_id)
        if not linked and current["task_id"] != provider_id:
            abort(409, "任务状态已变化，请刷新记录。")
        return jsonify(view_job(current))

    @app.get("/api/jobs/<job_id>/video")
    def video(job_id):
        job = store.get(job_id)
        path = store.output(job_id)
        if not job or job["state"] != "succeeded" or not path.is_file():
            abort(404, "成片还不可用。")
        return send_file(
            path, mimetype="video/mp4", conditional=True, as_attachment=request.args.get("download") == "1",
            download_name=f"jinyan-{job_id}.mp4"
        )

    return app
