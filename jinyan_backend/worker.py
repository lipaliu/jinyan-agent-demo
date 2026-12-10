"""Run persisted tasks independently of browser requests."""
import json
import logging
import threading
import time

from .media import MediaError, RESULT_LIMIT, image_reference, probe_video, reserve_space
from .seedance import ArkError, create_payload
from .store import JOB_GROUPS, SUBMISSION_UNKNOWN


LOG = logging.getLogger(__name__)
RETRY_LIMIT = 8
STATUS_EXPLAINED = {
    "queued": (2, "已建单，等待准备素材"),
    "preparing": (15, "正在准备参考素材"),
    "submitting": (55, "正在提交方舟"),
    "provider_queued": (70, "方舟已受理，等待生成"),
    "running": (85, "方舟正在生成"),
    "downloading": (95, "正在下载并校验成片"),
    "succeeded": (100, "已完成"),
    "submit_unknown": (55, "提交结果待核对"),
    "failed": (None, "处理失败"),
    "query_failed": (None, "状态查询暂停"),
    "archive_failed": (95, "成片归档暂停"),
    "cancelled": (None, "任务已取消"),
    "expired": (None, "上游任务已过期"),
}


def view_job(job):
    spec = json.loads(job["spec"])
    progress, label = STATUS_EXPLAINED[job["state"]]
    video = f"/api/jobs/{job['id']}/video" if job["state"] == "succeeded" else None
    return {
        "id": job["id"], "request_id": job["request_id"], "task_id": job["task_id"], "model": spec["model"],
        "title": spec["title"], "duration": spec["duration"], "state": job["state"],
        "progress": progress, "label": label, "error": job["error"], "video_url": video,
        "group": next((group for group, states in JOB_GROUPS.items() if job["state"] in states), ""),
        "download_url": video + "?download=1" if video else None,
        "created_at": job["created_at"], "updated_at": job["updated_at"],
        "owner_id": job.get("owner_id"),
        "usage": json.loads(job["provider_usage"]) if job.get("provider_usage") else None,
        "points": job.get("customer_points"), "points_state": job.get("points_state"),
        "points_account_type": job.get("points_account_type"),
    }


class Worker:
    def __init__(self, store, ark, storage, *, poll_seconds=5):
        self.store = store
        self.ark = ark
        self.storage = storage
        self.poll_seconds = poll_seconds
        self.managed = False
        self.credentials_lock = threading.Lock()

    def recover(self):
        self.store.recover()

    def resolve_references(self, spec, *, expires=86400):
        references = {}
        for role, reference in spec["references"].items():
            if "asset_id" in reference:
                references[role] = "asset://" + reference["asset_id"]
            elif "url" in reference:
                references[role] = reference["url"]
            else:
                item = self.store.asset(reference["upload_id"])
                if not item:
                    raise MediaError("本地参考素材记录已丢失，请重新上传。")
                path = self.store.uploads / item["filename"]
                if role == "video":
                    if expires == 86400:
                        references[role] = self.storage.stage(path, item["mime"])
                    else:
                        references[role] = self.storage.stage(path, item["mime"], expires=expires)
                else:
                    references[role] = image_reference(path, item["mime"])
        return references

    def submit(self, job):
        spec = json.loads(job["spec"])
        if self.storage is None and "upload_id" in spec["references"]["video"]:
            self.store.transition(job["id"], "queued", "queued", error="等待配置私有 TOS 后继续。", delay=30)
            return
        if not self.store.transition(job["id"], "queued", "preparing"):
            return
        reserve_space(self.store.root, RESULT_LIMIT)
        config = json.loads(job["config"]) if job.get("config") else {}
        payload = create_payload(spec, self.resolve_references(spec, expires=config.get("tos_expires", 86400)),
                                 prompt=config.get("prompt", ""))
        self.store.update(job["id"], "submitting")
        receipt = self.ark.create(payload)
        self.store.update(job["id"], "provider_queued", task_id=receipt, delay=config.get("poll_seconds", self.poll_seconds))

    def poll(self, job):
        config = json.loads(job["config"]) if job.get("config") else {}
        maximum_wait = config.get("provider_wait_minutes", 0)
        if maximum_wait and job.get("provider_started_at") and time.time() - job["provider_started_at"] > maximum_wait * 60:
            self.store.update(job["id"], "query_failed", error="等待超过后台设定的时限，仍可按原单号恢复查询。")
            return
        raw = self.ark.query(job["task_id"])
        self.store.record_usage(job["id"], raw.get("usage"))
        state = raw.get("status")
        key = job["id"]
        if state in ("queued", "running"):
            self.store.update(key, "provider_queued" if state == "queued" else "running",
                              delay=config.get("poll_seconds", self.poll_seconds))
        elif state == "succeeded":
            self.store.update(key, "downloading")
        elif state == "failed":
            details = raw.get("error")
            code = details.get("code") if isinstance(details, dict) else None
            message = "方舟返回生成失败，请在控制台按任务单号查看详情。"
            if isinstance(code, str) and any(term in code.lower() for term in ("realperson", "portrait", "face")):
                message = "真人参考素材未通过校验，请使用已授权的方舟素材 ID。"
            self.store.update(key, "failed", error=message)
        elif state in ("cancelled", "canceled", "expired"):
            self.store.update(key, "cancelled" if state in ("cancelled", "canceled") else "expired")
        else:
            raise ArkError("方舟返回未知任务状态，等待再次查询。", retryable=True)

    def archive(self, job):
        result = self.store.output(job["id"])
        if not result.is_file():
            reserve_space(self.store.root, RESULT_LIMIT)
            response = self.ark.query(job["task_id"])
            self.store.record_usage(job["id"], response.get("usage"))
            content = response.get("content")
            url = content.get("video_url") if isinstance(content, dict) else None
            if not url:
                raise ArkError("方舟暂未返回可归档的成片地址。", retryable=True)
            temporary = result.with_suffix(".part")
            try:
                self.ark.download(url, temporary)
                try:
                    probe_video(temporary)
                except MediaError as error:
                    raise ArkError(f"方舟成片无法通过视频校验。{error}", retryable=True) from None
                temporary.replace(result)
            finally:
                temporary.unlink(missing_ok=True)
        self.store.update(job["id"], "succeeded")

    def report_failure(self, job, message):
        state = job["state"]
        if state == "downloading":
            result = "archive_failed"
        elif job["task_id"]:
            result = "query_failed"
        else:
            result = "failed"
        self.store.update(job["id"], result, error=message)

    def tick(self):
        if not self.ark.ready:
            return False
        job = self.store.next_job(self.store.control.settings() if self.managed else None)
        if not job:
            return False
        state = job["state"]
        config = json.loads(job["config"]) if job.get("config") else {}
        try:
            if state == "queued":
                self.submit(job)
            elif state == "downloading":
                self.archive(job)
            else:
                self.poll(job)
        except ArkError as error:
            if error.uncertain:
                self.store.update(job["id"], "submit_unknown", error=SUBMISSION_UNKNOWN)
            elif error.status in (401, 403) and state != "queued":
                self.store.update(job["id"], state, error=str(error), delay=30)
            elif error.retryable and state != "queued" and job["attempts"] + 1 < config.get("retry_limit", RETRY_LIMIT):
                attempts = job["attempts"] + 1
                delay = min(300, config.get("poll_seconds", self.poll_seconds) * (2 ** attempts))
                self.store.update(job["id"], state, error=str(error), delay=delay, attempts=attempts)
            else:
                self.report_failure(job, str(error))
        except MediaError as error:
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

    def run(self, stop: threading.Event):
        while not stop.is_set():
            try:
                worked = self.tick()
            except Exception as error:
                LOG.error("Worker error: %s", type(error).__name__)
                stop.wait(5)
            else:
                if not worked:
                    stop.wait(1)
