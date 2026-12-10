"""Run persisted tasks independently of browser requests."""
import json
import logging
import threading

from .media import MediaError, RESULT_LIMIT, image_reference, probe_video, reserve_space
from .seedance import ArkError, create_payload
from .store import JOB_GROUPS, SUBMISSION_UNKNOWN
from .toapis import check_references, create_relay_payload


LOG = logging.getLogger(__name__)
RETRY_LIMIT = 8
STATUS_EXPLAINED = {
    "queued": (2, "已建单，等待准备素材"),
    "preparing": (15, "正在准备参考素材"),
    "submitting": (55, "正在提交生成任务"),
    "provider_queued": (70, "上游已受理，等待生成"),
    "running": (85, "视频正在生成"),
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
        "id": job["id"], "task_id": job["task_id"], "model": spec["model"], "provider": job["provider"],
        "title": spec["title"], "duration": spec["duration"], "state": job["state"],
        "progress": progress, "label": label, "error": job["error"], "video_url": video,
        "group": next((group for group, states in JOB_GROUPS.items() if job["state"] in states), ""),
        "download_url": video + "?download=1" if video else None,
        "created_at": job["created_at"], "updated_at": job["updated_at"],
    }


class Worker:
    def __init__(self, store, ark, storage, *, poll_seconds=5, relay=None):
        self.store = store
        self.ark = ark
        self.storage = storage
        self.poll_seconds = poll_seconds
        self.relay = relay

    @property
    def generation(self):
        return self.ark if self.relay is None else self.relay

    @property
    def local_video_ready(self):
        return self.storage is not None if self.relay is None else self.relay.ready

    def job_provider(self, job):
        return self.relay if job["provider"] == "toapis" else self.ark

    def recover(self):
        self.store.recover()

    def resolve_references(self, spec):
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
                if self.relay is not None:
                    references[role] = self.relay.upload(path, item["mime"])
                elif role == "video":
                    references[role] = self.storage.stage(path, item["mime"])
                else:
                    references[role] = image_reference(path, item["mime"])
        return references

    def submit(self, job):
        spec = json.loads(job["spec"])
        if self.relay is None and self.storage is None and "upload_id" in spec["references"]["video"]:
            self.store.transition(job["id"], "queued", "queued", error="等待配置私有 TOS 后继续。", delay=30)
            return
        if not self.store.transition(job["id"], "queued", "preparing"):
            return
        reserve_space(self.store.root, RESULT_LIMIT)
        if self.relay is None:
            payload = create_payload(spec, self.resolve_references(spec))
            provider = "ark"
        else:
            check_references(self.store, spec)
            payload = create_relay_payload(spec, self.resolve_references(spec), job["request_id"])
            provider = "toapis"
        if not self.store.transition(job["id"], "preparing", "submitting", provider=provider):
            return
        receipt = self.generation.create(payload)
        self.store.update(job["id"], "provider_queued", task_id=receipt, delay=self.poll_seconds)

    def poll(self, job):
        raw = self.job_provider(job).query(job["task_id"])
        state = raw.get("status")
        key = job["id"]
        if state in ("queued", "running"):
            self.store.update(key, "provider_queued" if state == "queued" else "running", delay=self.poll_seconds)
        elif state == "succeeded":
            self.store.update(key, "downloading")
        elif state == "failed":
            details = raw.get("error")
            code = details.get("code") if isinstance(details, dict) else None
            message = "上游返回生成失败，请在供应商控制台按任务单号查看详情。"
            if isinstance(code, str) and any(term in code.lower() for term in ("realperson", "portrait", "face")):
                message = "真人参考素材未通过校验，请使用供应商已认证的素材。"
            self.store.update(key, "failed", error=message)
        elif state in ("cancelled", "canceled", "expired"):
            self.store.update(key, "cancelled" if state in ("cancelled", "canceled") else "expired")
        else:
            raise ArkError("上游返回未知任务状态，等待再次查询。", retryable=True)

    def archive(self, job):
        result = self.store.output(job["id"])
        if not result.is_file():
            reserve_space(self.store.root, RESULT_LIMIT)
            client = self.job_provider(job)
            response = client.query(job["task_id"])
            content = response.get("content")
            url = content.get("video_url") if isinstance(content, dict) else None
            if not url:
                raise ArkError("上游暂未返回可归档的成片地址。", retryable=True)
            temporary = result.with_suffix(".part")
            try:
                client.download(url, temporary)
                try:
                    probe_video(temporary)
                except MediaError as error:
                    raise ArkError(f"成片无法通过视频校验。{error}", retryable=True) from None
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
        providers = [name for name, client in (("ark", self.ark), ("toapis", self.relay)) if client and client.ready]
        if not providers:
            return False
        job = self.store.next_job(accept_new=self.generation.ready, providers=providers)
        if not job:
            return False
        state = job["state"]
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
            elif error.retryable and state != "queued" and job["attempts"] + 1 < RETRY_LIMIT:
                attempts = job["attempts"] + 1
                delay = min(300, self.poll_seconds * (2 ** attempts))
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
