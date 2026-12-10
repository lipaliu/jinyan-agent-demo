"""Measure all supplier lanes with isolated deterministic provider fixtures."""
import argparse
import json
from pathlib import Path
from shutil import copyfile
import sys
from threading import Event, Thread
from time import monotonic, sleep, time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jinyan_backend.api import create_app
from jinyan_backend.capacity import PROVIDERS
from jinyan_backend.runninghub import WHITE_MODEL
from jinyan_backend.seedance import ArkError
from jinyan_backend.store import Store
from jinyan_backend.worker import WORKER_LANES, Worker
from tools.smoke_server import create_clip


PASSWORD = "Offline-provider-capacity-2026"


class FixtureProvider:
    ready = True

    def __init__(self, name, clips, submit_delay, generation_delay):
        self.key = "offline-" + name
        self.clips = clips
        self.submit_delay = submit_delay
        self.generation_delay = generation_delay
        self.jobs = {}

    def create(self, payload):
        sleep(self.submit_delay)
        receipt = "fixture-" + uuid4().hex
        resolution = payload.get("resolution", "720p") if isinstance(payload, dict) else "720p"
        self.jobs[receipt] = (time() + self.generation_delay, resolution)
        return receipt

    def query(self, ident):
        due, _ = self.jobs[ident]
        if time() < due:
            return {"status": "running"}
        return {"status": "succeeded", "completed_at": due, "content": {"video_url": "https://media.example.org/" + ident}}

    def fetch_source(self, _url, target):
        copyfile(self.clips["720p"], target)
        return "video/mp4"

    def upload_video(self, _path, _mime):
        return "fixture.mp4"

    def download(self, url, target):
        _, resolution = self.jobs[url.rsplit("/", 1)[1]]
        copyfile(self.clips[resolution], target)


def measure(root):
    root.mkdir(exist_ok=False)
    store = Store(root)
    clips = {name: root / (name + ".mp4") for name in ("480p", "720p")}
    create_clip(clips["480p"], 4, 480, 854)
    create_clip(clips["720p"], 4, 720, 1280)
    store.control.bootstrap("fixture-capacity-admin", PASSWORD)
    ark = FixtureProvider("ark", clips, 0.15, 2.1)
    relay = FixtureProvider("toapis", clips, 0.32, 3.4)
    white = FixtureProvider("runninghub", clips, 0.5, 1.1)
    worker = Worker(store, ark, None, relay=relay, runninghub=white, poll_seconds=1)
    app = create_app(worker)
    settings = store.control.settings()
    settings = store.control.save_settings({"revision": settings["revision"], "max_active": 8, "max_white_active": 2,
                                           "provider_limits": {"ark": {"max_active": 2}, "toapis": {"max_active": 3}},
                                           "spec_slot_limits": {f"{p}/seedance-2.5/720p": 1 for p in ("ark", "toapis")}})
    tasks = []
    trial_specs = {}
    for provider in PROVIDERS:
        owner = store.control.create_user("fixture-" + provider, PASSWORD, "user")["id"]
        spec = {"model": WHITE_MODEL if provider == "runninghub" else "seedance-2.5",
                "duration": 4, "title": "隔离容量测试", "garment": "外套", "character": "虚构人物",
                "audio": False, "grain": False, "lock_hair": True,
                "references": {"video": {"url": "https://media.example.org/clip.mp4"}}}
        snapshot = worker.bind_settings({**settings, "poll_seconds": 1}, provider)
        trial_specs[provider] = (owner, spec)
        for index in range(10):
            options = {**spec, "resolution": "480p"} if provider != "runninghub" and index >= 5 else spec
            tasks.append(store.create(str(uuid4()), options, owner=owner, config=snapshot, provider=provider)["id"])
    stop = Event()
    threads = [Thread(target=worker.run, args=(stop,), kwargs={"channel": provider, "stage": stage}, daemon=True)
               for provider, stage in WORKER_LANES]
    started = monotonic()
    for thread in threads:
        thread.start()
    try:
        while monotonic() - started < 100:
            with store.connection() as db:
                counts = dict(db.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
            if counts.get("succeeded") == len(tasks):
                break
            if any(counts.get(state) for state in ("failed", "submit_unknown", "query_failed", "archive_failed")):
                raise ValueError("夹具任务进入非预期状态 " + repr(counts))
            sleep(0.25)
        else:
            raise ValueError("供应商链路测试超时。")
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=4)
    client = app.test_client()
    login = client.post("/api/account/login", json={"username": "fixture-capacity-admin", "password": PASSWORD})
    if login.status_code != 200:
        raise ValueError("容量验收账号无法登录。")
    base = "/api/admin/provider-capacity"
    measured = {}
    for provider in PROVIDERS:
        summary = client.get(base).json
        report = summary["providers"][provider]
        proposed = report["recommended"]
        if report["samples"] != 10 or proposed is None:
            raise ValueError(f"{provider} 缺少完整时序数据。")
        cohorts = summary["cohorts"][provider]
        expected = {"source": 10} if provider == "runninghub" else {"480p": 5, "720p": 5}
        if {cohort["resolution"]: cohort["samples"] for cohort in cohorts} != expected:
            raise ValueError(f"{provider} 的清晰度样本混在一起。")
        bypassed = None
        if provider != "runninghub":
            heavy = next(cohort for cohort in cohorts if cohort["resolution"] == "720p")
            with store.connection() as db:
                bypassed = bool(db.execute("""SELECT min(CASE WHEN capacity_resolution='480p' THEN first_preparing_at END)
                                      < max(CASE WHEN capacity_resolution='720p' THEN first_preparing_at END)
                                      FROM jobs WHERE provider=?""", (provider,)).fetchone()[0])
            if heavy["observed_peak_active"] != 1 or not bypassed:
                raise ValueError(f"{provider} 未执行分规格并发限制或轻任务仍被阻塞。")
        response = client.put(base + "/" + provider,
                              json={"revision": summary["revision"], "mode": "measured", "samples": report["samples"],
                                    "expected": proposed, "health": {k: v for k, v in report["health"].items() if k != "since"}})
        if response.status_code != 200:
            raise ValueError(f"{provider} 的实测策略应用失败。")
        measured[provider] = {"samples": report["samples"], "observed_peak": report["observed_peak_active"],
                              "p95_seconds": report["p95"], "cohorts": cohorts, "applied": proposed,
                              "lighter_jobs_bypassed_saturated_spec": bypassed}
    baseline = client.get(base).json

    def timeout(_ident):
        raise ArkError("模拟供应商网关超时。", retryable=True, status=504)

    ark.query = timeout
    relay.query = lambda _ident: {"status": "failed", "error": {"code": "InternalError"}}
    for provider in ("ark", "toapis", "toapis"):
        owner, spec = trial_specs[provider]
        job = store.create(str(uuid4()), spec, owner=owner, provider=provider)
        store.update(job["id"], "provider_queued", task_id=uuid4().hex)
        if not worker.tick(provider, "poll"):
            raise ValueError("供应商故障样本未进入轮询。")
    after = client.get(base).json["providers"]
    for provider in ("ark", "toapis"):
        previous = baseline["providers"][provider]
        rejected = client.put(base + "/" + provider, json={"revision": baseline["revision"], "mode": "measured",
                              "samples": previous["samples"], "expected": previous["recommended"],
                              "health": {k: v for k, v in previous["health"].items() if k != "since"}})
        if rejected.status_code != 409 or after[provider]["recommended"] is not None:
            raise ValueError(f"{provider} 未阻止采用健康窗口的旧建议。")
    if after["runninghub"]["recommended"] is None or after["ark"]["health"]["timeouts_15m"] != 1 or after["toapis"]["health"]["failed_jobs"] != 2:
        raise ValueError("故障测量未按供应商和任务隔离。")
    return {"scope": "local provider fixtures", "archives": len(tasks), "elapsed_seconds": round(monotonic() - started, 2),
            "providers": measured,
            "incidents": {name: {"health": result["health"], "recommendation_available": result["recommended"] is not None}
                          for name, result in after.items()}, "passed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(measure(args.directory.resolve()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
