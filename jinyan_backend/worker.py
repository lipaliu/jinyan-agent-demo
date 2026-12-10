"""Run persisted tasks independently of browser requests."""
from collections import OrderedDict
from hashlib import sha256
import json
import logging
import os
import shutil
import sqlite3
import threading
import time

from .links import LinkError, ShareResolver
from .media import MediaError, RESULT_LIMIT, VIDEO_LIMIT, image_reference, model_video_constraints, probe_video, reserve_space, verify_result
from .operations import dispatch_metrics
from .background import QUEUE_ALERT_LABELS, background_queues, queue_snapshot
from .capacity import PROVIDERS, capacity_alerts, capacity_report, policy, record_incident, record_rate_limit
from .provider_result import ProviderResult
from .runninghub import RunningHub, WHITE_MODEL
from .seedance import IMAGE_REFERENCE_FIELDS, PORTRAIT_ASSET_HINT, ArkError, create_payload, is_portrait_error
from .store import JOB_GROUPS, SUBMISSION_UNKNOWN
from .toapis import check_references, create_relay_payload
from .video_options import DEFAULT_RATIO, DEFAULT_RESOLUTION


LOG = logging.getLogger(__name__)
RETRY_LIMIT = 8
HEARTBEAT_TIMEOUT = 300
OPERATIONS_INTERVAL = 60
TOAPIS_QUERY_SPACING = 0.25
REFERENCE_REUSE_SECONDS = 600
ARCHIVE_URL_REUSE_SECONDS = 600
BACKGROUND_POLL_INTERVAL = 60
BACKGROUND_POLL_WINDOW = 24 * 60 * 60
STAGES = {"submit": ("queued",), "poll": ("provider_queued", "running", "query_failed"), "archive": ("downloading",)}
WORKER_LANES = tuple((channel, stage) for channel in PROVIDERS for stage in STAGES)
PROVIDER_NAMES = {"ark": "方舟", "toapis": "ToAPIs", "runninghub": "RunningHub"}
STATUS_EXPLAINED = {
    "queued": "金颜排队",
    "preparing": "正在准备参考素材",
    "submitting": "正在提交生成任务",
    "provider_queued": "供应商已受理，等待素材审核或生成",
    "running": "供应商正在生成",
    "downloading": "正在下载并校验成片",
    "succeeded": "已完成",
    "submit_unknown": "提交结果待核对",
    "failed": "处理失败",
    "query_failed": "状态查询暂停",
    "archive_failed": "成片归档暂停",
    "cancelled": "已取消",
    "expired": "上游任务已过期",
}


class RelayQueryDeferred(Exception):
    def __init__(self, delay):
        self.delay = delay

def view_job(job):
    spec = json.loads(job["spec"])
    state = job["state"]
    label = STATUS_EXPLAINED[state]
    progress = 100 if state == "succeeded" else job.get("provider_progress") if state == "running" else None
    if state == "queued" and job["error"]:
        label = "等待重新提交"
    white_model = spec["model"] == WHITE_MODEL
    if white_model:
        label = label.replace("方舟", "RunningHub").replace("正在生成", "正在转换白模")
    video = f"/api/jobs/{job['id']}/video" if job["state"] == "succeeded" else None
    return {
        "id": job["id"], "request_id": job["request_id"], "task_id": job["task_id"], "model": spec["model"],
        "provider": job["provider"],
        "title": spec["title"], "duration": spec["duration"], "state": job["state"],
        "resolution": None if white_model else spec.get("resolution", DEFAULT_RESOLUTION),
        "ratio": None if white_model else spec.get("ratio", DEFAULT_RATIO),
        "progress": progress, "label": label, "error": job["error"], "video_url": video,
        "group": next((group for group, states in JOB_GROUPS.items() if job["state"] in states), ""),
        "download_url": video + "?download=1" if video else None,
        "white_model": white_model,
        "created_at": job["created_at"], "updated_at": job["updated_at"],
        "stage_started_at": job.get("stage_started_at") or job["updated_at"],
        "first_preparing_at": job.get("first_preparing_at"),
        "submitted_at": job.get("submitted_at"),
        "provider_accepted_at": job.get("provider_started_at"),
        "provider_completed_at": job.get("provider_completed_at"),
        "last_checked_at": job.get("last_checked_at"),
        "failure_code": job.get("failure_code"),
        "next_retry_at": job["next_at"] if job["attempts"] and job["state"] in JOB_GROUPS["active"] else None,
        "owner_id": job.get("owner_id"),
        "usage": json.loads(job["provider_usage"]) if job.get("provider_usage") else None,
        "points": job.get("customer_points"), "points_state": job.get("points_state"),
        "points_account_type": job.get("points_account_type"),
        "background_check": bool(state == "query_failed"
                                 and (job.get("background_poll_until") or 0) > time.time()),
        "result_metadata": json.loads(job["result_metadata"]) if job.get("result_metadata") else None,
    }


def completion_urls(response):
    return list(ProviderResult.from_response(response).urls)


def view_job_for(job, user):
    result = view_job(job)
    allowed = not user or user["id"] == job["owner_id"] or user["is_super_admin"]
    if not allowed:
        result.update(video_url=None, download_url=None, result_metadata=None)
    result["can_cancel"] = bool(allowed and job["state"] == "queued")
    return result


class Worker:
    def __init__(self, store, ark, storage, *, poll_seconds=5, runninghub=None, relay=None, video_provider=None):
        self.store = store
        self.ark = ark
        self.storage = storage
        self.poll_seconds = poll_seconds
        self.managed = False
        self.credentials_lock = threading.Lock()
        self.runninghub = runninghub if runninghub is not None else RunningHub(os.getenv("JINYAN_RUNNINGHUB_API_KEY", "").strip())
        self.share_resolver = ShareResolver(os.getenv("JINYAN_TIKHUB_API_KEY", "").strip())
        self.relay = relay
        self.video_provider = video_provider
        self.heartbeats = {}
        self.relay_media = OrderedDict()
        self.relay_query_lock = threading.Lock()
        self.relay_query_after = 0.0

    @property
    def generation_provider(self):
        return self.video_provider or ("toapis" if self.relay is not None else "ark")

    @property
    def generation(self):
        return self.relay if self.generation_provider == "toapis" else self.ark

    @property
    def local_video_ready(self):
        return self.generation.ready if self.generation_provider == "toapis" else self.storage is not None

    def job_provider(self, job):
        return {"ark": self.ark, "toapis": self.relay, "runninghub": self.runninghub}[job["provider"]]

    def provider_binding(self, provider, client=None):
        account = os.getenv("JINYAN_" + provider.upper() + "_ACCOUNT_ID", "").strip()
        provider_client = client if client is not None else self.job_provider({"provider": provider})
        key = getattr(provider_client, "key", None)
        if account:
            identity = "account:" + account
        elif isinstance(key, str) and key:
            identity = "key:" + key
        else:
            return None
        return sha256((provider + ":" + identity).encode()).hexdigest()

    def bind_settings(self, config, provider):
        return {**config, "provider_binding": self.provider_binding(provider)} if config is not None else None

    def original_account(self, job, client):
        config = json.loads(job["config"]) if job.get("config") else {}
        binding = config.get("provider_binding")
        return not binding or binding == self.provider_binding(job["provider"], client)

    def recover(self):
        self.store.recover()

    def stalled_workers(self):
        now = time.monotonic()
        return [name for name, latest in self.heartbeats.copy().items() if now - latest > HEARTBEAT_TIMEOUT]

    def operations(self):
        now = time.time()
        settings = self.store.control.settings()
        with self.store.connection() as db:
            db.execute("BEGIN")
            states = db.execute("""SELECT provider,state,count(*) AS count,min(created_at) AS oldest
                            FROM jobs WHERE state IN ('queued','preparing','submitting','provider_queued','running',
                            'downloading','submit_unknown','query_failed','archive_failed')
                            GROUP BY provider,state ORDER BY provider,state""").fetchall()
            metrics = dispatch_metrics(db, now)
            capacities = capacity_report(db, settings, now)
            supplier_alerts = capacity_alerts(db, capacities, now)
            queues = background_queues(db, settings, now)
        disk = shutil.disk_usage(self.store.root)
        by_state = [dict(row) for row in states]
        alerts = []
        if disk.used * 100 >= disk.total * 80:
            alerts.append("磁盘占用达到 80%")
        if self.stalled_workers():
            alerts.append("任务进程心跳超过五分钟")
        if metrics["aged_hold_jobs"]:
            alerts.append(f"有 {metrics['aged_hold_jobs']} 单的积分预留已超过六小时")
        alerts.extend(PROVIDER_NAMES[item["provider"]] + " · " + item["label"] for item in supplier_alerts)
        alerts.extend(queue["label"] + " · " + QUEUE_ALERT_LABELS[key] + "达到告警阈值"
                      for queue in queues.values() for key in queue["alerts"])
        if any(row["state"] in ("submit_unknown", "query_failed", "archive_failed") for row in by_state):
            alerts.append("有上游单号、查询或成片归档待处理")
        return {"open_jobs": by_state, "alerts": alerts, "disk_used_percent": round(disk.used * 100 / disk.total, 2),
                "providers": capacities, "provider_alerts": supplier_alerts, "background_queues": queues, **metrics}

    def relay_reference(self, relay, owner, path, mime, identity):
        cache_key = (owner, relay, relay.key, mime, identity)
        cached = self.relay_media.get(cache_key)
        if cached and cached[0] > time.monotonic():
            self.relay_media.move_to_end(cache_key)
            return cached[1]
        url = relay.upload(path, mime)
        self.relay_media[cache_key] = (time.monotonic() + REFERENCE_REUSE_SECONDS, url)
        self.relay_media.move_to_end(cache_key)
        if len(self.relay_media) > 256:
            self.relay_media.popitem(last=False)
        return url

    def resolve_references(self, spec, *, relay=None, expires=86400, owner=None):
        references = {}
        for role, reference in spec["references"].items():
            if "asset_id" in reference:
                references[role] = "asset://" + reference["asset_id"]
            elif "url" in reference:
                references[role] = reference["url"]
            elif "share_url" in reference:
                references[role] = self.share_resolver(reference["share_url"])
            elif "white_job_id" in reference:
                path = self.store.output(reference["white_job_id"])
                if not path.is_file():
                    raise MediaError("白模视频已丢失，请重新选择。")
                references[role] = (self.relay_reference(relay, owner, path, "video/mp4", path.name) if relay
                                    else self.storage.stage(path, "video/mp4", **({} if expires == 86400 else {"expires": expires})))
            else:
                item = self.store.asset(reference["upload_id"])
                if not item:
                    raise MediaError("本地参考素材记录已丢失，请重新上传。")
                path = self.store.uploads / item["filename"]
                if relay is not None:
                    references[role] = self.relay_reference(
                        relay, owner, path, item["mime"], item.get("sha256") or item["id"],
                    )
                elif role == "video":
                    if expires == 86400:
                        references[role] = self.storage.stage(path, item["mime"])
                    else:
                        references[role] = self.storage.stage(path, item["mime"], expires=expires)
                else:
                    references[role] = image_reference(path, item["mime"])
        return references

    def submit(self, job, provider, limits):
        spec = json.loads(job["spec"])
        if "portrait" in spec["references"]:
            if self.store.claim(job, limits):
                raise MediaError("该任务使用了旧版图鉴人像图片，请用人物描述或填写方舟人像素材 ID 后重新创建。")
            return
        relay = provider if job["provider"] == "toapis" else None
        if relay is None and self.storage is None and (spec["references"]["video"].keys() & {"upload_id", "white_job_id"}):
            self.store.transition(job["id"], "queued", "queued", error="等待配置私有 TOS 后继续。", delay=30)
            return
        if not self.store.claim(job, limits):
            return
        reserve_space(self.store.root, RESULT_LIMIT)
        config = json.loads(job["config"]) if job.get("config") else {}
        if relay:
            check_references(self.store, spec)
        refs = self.resolve_references(
            spec, relay=relay, expires=config.get("tos_expires", 86400), owner=job["owner_id"],
        )
        prompt = config.get("prompt", "")
        payload = (create_relay_payload(spec, refs, job["request_id"], prompt=prompt)
                   if relay else create_payload(spec, refs, prompt=prompt))
        submission = {
            "prompt": payload["prompt"] if relay else payload["content"][0]["text"],
            "reference_roles": [role for role in ("video", *IMAGE_REFERENCE_FIELDS) if role in refs],
            "settings_revision": config.get("revision"), "upstream_model": payload["model"],
        }
        video = spec["references"]["video"]
        if not relay and ("upload_id" in video or "white_job_id" in video):
            filename = (self.store.asset(video["upload_id"])["filename"] if "upload_id" in video
                        else self.store.output(video["white_job_id"]).name)
            submission["staged_reference"] = {
                "object": "jinyan/references/" + filename,
                "signed_until": time.time() + config.get("tos_expires", 86400),
            }
        if not self.store.transition(job["id"], "preparing", "submitting", submission_details=submission):
            return
        submitted = self.store.get(job["id"])
        self.space_submission(job["provider"], limits)
        receipt = provider.create(payload)
        self.update_job(submitted, "provider_queued", task_id=receipt, delay=config.get("poll_seconds", self.poll_seconds))

    def submit_white_model(self, job, spec, limits):
        ident = job["id"]
        if not self.store.claim(job, limits):
            return
        reserve_space(self.store.root, RESULT_LIMIT)
        source = spec["references"]["video"]
        temporary = None
        try:
            if "upload_id" in source:
                item = self.store.asset(source["upload_id"])
                if not item or item["kind"] != "video":
                    raise MediaError("参考视频已丢失，请重新上传。")
                path = self.store.uploads / item["filename"]
                mime = item["mime"]
            else:
                url = self.share_resolver(source["share_url"]) if "share_url" in source else source["url"]
                reserve_space(self.store.root, RESULT_LIMIT + VIDEO_LIMIT)
                temporary = self.store.output(ident).with_suffix(".source.part")
                mime = self.runninghub.fetch_source(url, temporary)
                path = temporary
                model_video_constraints(probe_video(path), "seedance-2.5")
            if not path.is_file():
                raise MediaError("参考视频文件不存在，请重新上传。")
            filename = self.runninghub.upload_video(path, mime)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
        if not self.store.transition(ident, "preparing", "submitting"):
            return
        submitted = self.store.get(ident)
        self.space_submission("runninghub", limits)
        receipt = self.runninghub.create(filename)
        self.update_job(submitted, "provider_queued", task_id=receipt, delay=self.poll_seconds)

    def space_submission(self, provider, limits):
        if limits:
            self.store.delay_provider_submission(provider, policy(limits, provider)["submit_interval_seconds"])

    def update_job(self, job, state, **fields):
        updated = self.store.update(job["id"], state, expected=(job["state"], job["state_revision"]), **fields)
        if updated and state != job["state"]:
            LOG.info("%s", json.dumps({"event": "job_transition", "job_id": job["id"], "request_id": job["request_id"],
                                      "provider": job["provider"], "from": job["state"], "to": state}))
        return updated

    def observe_incident(self, job, phase, kind):
        if kind is not None:
            try:
                record_incident(self.store, job, phase, kind)
            except sqlite3.Error:
                LOG.warning("Could not record provider incident provider=%s phase=%s", job["provider"], phase)

    def query_provider(self, job, provider, pace_relay):
        paced = pace_relay and job["provider"] == "toapis"
        if paced:
            with self.relay_query_lock:
                now = time.monotonic()
                if self.relay_query_after > now:
                    raise RelayQueryDeferred(self.relay_query_after - now)
                self.relay_query_after = now + TOAPIS_QUERY_SPACING
        try:
            return provider.query(job["task_id"])
        except ArkError as error:
            if paced and error.status == 429 and error.retryable:
                with self.relay_query_lock:
                    self.relay_query_after = max(self.relay_query_after, time.monotonic() + max(5, error.retry_after or 0))
            raise

    def poll(self, job, *, pace_relay=False):
        provider = self.job_provider(job)
        config = json.loads(job["config"]) if job.get("config") else {}
        maximum_wait = config.get("provider_wait_minutes", 0)
        # A restored query gets a fresh observation even if the original task is old.
        deadline_origin = max(job.get("provider_started_at") or 0, job.get("query_resumed_at") or 0)
        background = job["state"] == "query_failed"
        if not background and maximum_wait and deadline_origin and time.time() - deadline_origin > maximum_wait * 60:
            self.observe_incident(job, "generation", "timeout")
            self.update_job(job, "query_failed", error="任务等待超时，金颜仍会在后台查询原单。",
                            background_until=time.time() + BACKGROUND_POLL_WINDOW, delay=BACKGROUND_POLL_INTERVAL)
            return
        name = PROVIDER_NAMES[job["provider"]]
        observation = ProviderResult.from_response(self.query_provider(job, provider, pace_relay))
        self.store.record_usage(job["id"], observation.usage)
        state = observation.status
        checked_at = time.time()
        if state in ("queued", "running"):
            if background:
                self.update_job(job, "query_failed", delay=BACKGROUND_POLL_INTERVAL, checked_at=checked_at,
                                error=job["error"])
                return
            self.update_job(job, "provider_queued" if state == "queued" else "running",
                              delay=config.get("poll_seconds", self.poll_seconds), checked_at=checked_at,
                              progress=observation.progress)
        elif state == "succeeded":
            completed_at = observation.completed_at
            if completed_at is None or not job["created_at"] - 60 <= completed_at <= checked_at + 60:
                completed_at = checked_at
            self.update_job(job, "downloading", checked_at=checked_at, completed_at=completed_at,
                            archive_urls=observation.urls)
        elif state == "failed":
            code = observation.error_code
            message = f"{name} 返回任务失败，请在控制台按任务单号查看详情。"
            if is_portrait_error(code):
                message = "参考素材未通过方舟隐私审核。" + PORTRAIT_ASSET_HINT
            else:
                normalized = (code or "").lower().replace("_", "").replace("-", "")
                kind = "timeout" if normalized in ("timeout", "tasktimeout", "generationtimeout", "deadlineexceeded", "requesttimeout") else "failure"
                self.observe_incident(job, "generation", kind)
            self.update_job(job, "failed", error=message, checked_at=checked_at, failure_code=code)
        elif state in ("cancelled", "expired"):
            if state == "expired":
                self.observe_incident(job, "generation", "failure")
            self.update_job(job, state, checked_at=checked_at)
        else:
            raise ArkError(f"{name} 返回未知任务状态，等待再次查询。", retryable=True, incident="failure")

    def archive(self, job, provider, *, pace_relay=False):
        result = self.store.output(job["id"])
        spec = json.loads(job["spec"])
        expected = {} if spec["model"] == WHITE_MODEL else {
            "duration": spec["duration"], "model": spec["model"],
            "resolution": spec.get("resolution", DEFAULT_RESOLUTION),
            "ratio": spec.get("ratio", DEFAULT_RATIO), "audio": spec.get("audio"),
        }
        if result.is_file():
            try:
                metadata = verify_result(result, **expected)
            except MediaError:
                # An interrupted or older archive can be replaced after a fresh verified download.
                pass
            else:
                self.update_job(job, "succeeded", result_metadata=metadata)
                return
        reserve_space(self.store.root, RESULT_LIMIT)
        cached = time.time() - (job.get("archive_urls_at") or 0) < ARCHIVE_URL_REUSE_SECONDS
        urls = json.loads(job["archive_urls"]) if cached and job.get("archive_urls") else []
        if urls:
            try:
                self.download_result(job, provider, result, urls, expected)
                return
            except ArkError as error:
                cached_failure = error
        else:
            cached_failure = None
        observation = ProviderResult.from_response(self.query_provider(job, provider, pace_relay))
        self.store.record_usage(job["id"], observation.usage)
        refreshed = [url for url in observation.urls if url not in urls]
        if not refreshed:
            raise cached_failure or ArkError("供应商暂未返回可归档的 MP4 地址。", retryable=True, incident="failure")
        self.download_result(job, provider, result, refreshed, expected)

    def download_result(self, job, provider, result, urls, expected):
        temporary = result.with_suffix(".part")
        for url in urls:
            try:
                provider.download(url, temporary)
                metadata = verify_result(temporary, **expected)
                temporary.replace(result)
                self.update_job(job, "succeeded", result_metadata=metadata)
                return
            except MediaError as error:
                failure = ArkError(f"成片无法通过校验。{error}", retryable=True)
            except ArkError as error:
                self.observe_incident(job, "archive", error.incident)
                failure = error
            finally:
                temporary.unlink(missing_ok=True)
        raise failure

    def report_failure(self, job, message, *, code=None):
        state = job["state"]
        if state == "query_failed":
            self.update_job(job, state, error=job["error"], delay=BACKGROUND_POLL_INTERVAL, failure_code=code)
            return
        if state == "downloading":
            result = "archive_failed"
        elif job["task_id"]:
            result = "query_failed"
        else:
            result = "failed"
        current = self.store.get(job["id"]) if state == "queued" else job
        if current and (state != "queued" or current["state"] in ("queued", "preparing", "submitting")):
            self.update_job(current, result, error=message, failure_code=code)

    def tick(self, channel=None, stage=None):
        clients = {"ark": self.ark, "toapis": self.relay, "runninghub": self.runninghub}
        allowed = (channel,) if channel in clients else clients
        if channel == WHITE_MODEL:
            allowed = ("runninghub",)
        elif channel == "seedance":
            allowed = ("ark", "toapis")
        providers = tuple(name for name in allowed if clients[name] and clients[name].ready)
        limits = self.store.control.settings() if self.managed else None
        pace_relay = bool(limits and limits.get("toapis_unlimited_inflight"))
        if stage == "poll" and pace_relay:
            with self.relay_query_lock:
                if self.relay_query_after > time.monotonic():
                    providers = tuple(name for name in providers if name != "toapis")
        if not providers:
            return False
        schedule = {"states": STAGES[stage]} if stage else {}
        if stage in (None, "submit"):
            schedule["submitting_providers"] = self.store.open_submit_providers(providers)
        job = self.store.next_job(limits, providers=providers, **schedule)
        if not job:
            return False
        state = job["state"]
        config = json.loads(job['config']) if job.get('config') else {}
        spec = json.loads(job["spec"])
        white_model = spec["model"] == WHITE_MODEL
        provider = clients[job["provider"]]
        try:
            if not self.original_account(job, provider):
                message = "当前凭据与原任务渠道账号不一致，请检查原渠道配置。"
                if state == "queued":
                    self.update_job(job, state, error=message, delay=60, failure_code="provider_account_changed")
                else:
                    self.report_failure(job, message, code="provider_account_changed")
                return True
            if state == "queued":
                if white_model:
                    self.submit_white_model(job, spec, limits)
                else:
                    self.submit(job, provider, limits)
            elif state == "downloading":
                self.archive(job, provider, pace_relay=pace_relay)
            else:
                self.poll(job, pace_relay=pace_relay)
        except RelayQueryDeferred as pending:
            self.store.defer(job["id"], state, pending.delay)
        except ArkError as error:
            phase = "submission" if state == "queued" else "archive" if state == "downloading" else "generation"
            self.observe_incident(job, phase, error.incident)
            if error.status == 429:
                try:
                    record_rate_limit(self.store, job["provider"])
                except sqlite3.Error:
                    LOG.warning("Could not record provider rate limit provider=%s", job["provider"])
            authorization_error = error.status in (401, 403)
            attempts = job["attempts"] + 1
            retry_limit = config.get("retry_limit", RETRY_LIMIT)
            interval = config.get("poll_seconds", self.poll_seconds)
            delay = max(min(300, interval * (2 ** attempts)), error.retry_after or 0)
            if state == "query_failed":
                self.update_job(job, state, error=job["error"], delay=max(BACKGROUND_POLL_INTERVAL, delay),
                                attempts=min(attempts, RETRY_LIMIT), failure_code=error.code)
            elif error.uncertain:
                self.store.update(job["id"], "submit_unknown", error=SUBMISSION_UNKNOWN)
            elif state == "queued" and error.status == 429 and error.retryable:
                # An explicit 429 means the provider refused the upload or submission.
                # A timeout on task creation takes the separate submit_unknown path.
                delay = max(5, delay)
                self.store.delay_provider_submission(job["provider"], delay)
                if attempts < retry_limit:
                    self.store.update(job["id"], "queued", error=str(error), delay=delay,
                                      attempts=attempts, failure_code=error.code or "rate_limited")
                else:
                    self.report_failure(job, str(error), code=error.code or "rate_limited")
            elif state == "queued" and error.retryable and attempts < retry_limit and self.store.get(job["id"])["state"] == "preparing":
                self.store.update(job["id"], "queued", error=str(error), delay=delay,
                                  attempts=attempts, failure_code=error.code)
            elif (error.retryable or authorization_error) and state != "queued" and attempts < retry_limit:
                if authorization_error:
                    delay = max(30, delay)
                self.update_job(job, state, error=str(error), delay=delay, attempts=attempts,
                                  failure_code=error.code)
            else:
                self.report_failure(job, str(error), code=error.code)
        except (MediaError, LinkError) as error:
            self.report_failure(job, str(error))
        except Exception as error:
            # Do not emit upstream URLs, provider bodies, or authentication values to logs.
            LOG.error("Job %s raised %s", job["id"], type(error).__name__)
            current = self.store.get(job["id"])
            if current["state"] == "submitting":
                self.store.update(job["id"], "submit_unknown", error=SUBMISSION_UNKNOWN)
            else:
                self.report_failure(job, "本地处理发生异常，请核对存储和任务记录。")
        return True

    def run(self, stop: threading.Event, *, channel=None, stage=None):
        next_report = 0
        last_alerts = []
        while not stop.is_set():
            self.heartbeats[(channel or "default", stage or "all")] = time.monotonic()
            try:
                if channel in (None, "seedance", "ark") and stage in (None, "poll") and time.monotonic() >= next_report:
                    next_report = time.monotonic() + OPERATIONS_INTERVAL
                    report = self.operations()
                    alerts = report["alerts"]
                    with self.store.connection() as db:
                        queue_snapshot(db, report["background_queues"], time.time())
                    if alerts != last_alerts:
                        if alerts:
                            LOG.warning("运行告警：%s", "、".join(alerts))
                        else:
                            LOG.info("运行告警已恢复")
                        last_alerts = alerts
                worked = self.tick(channel, stage)
            except Exception as error:
                LOG.error("Worker error: %s", type(error).__name__)
                stop.wait(5)
            else:
                if not worked:
                    stop.wait(1)
