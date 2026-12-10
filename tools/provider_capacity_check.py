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
from jinyan_backend.store import Store
from jinyan_backend.worker import WORKER_LANES, Worker
from tools.smoke_server import create_clip


PASSWORD = "Offline-provider-capacity-2026"


class FixtureProvider:
    ready = True

    def __init__(self, name, clip, submit_delay, generation_delay):
        self.key = "offline-" + name
        self.clip = clip
        self.submit_delay = submit_delay
        self.generation_delay = generation_delay
        self.ready_at = {}

    def create(self, _payload):
        sleep(self.submit_delay)
        receipt = "fixture-" + uuid4().hex
        self.ready_at[receipt] = time() + self.generation_delay
        return receipt

    def query(self, ident):
        due = self.ready_at[ident]
        if time() < due:
            return {"status": "running"}
        return {"status": "succeeded", "completed_at": due, "content": {"video_url": "https://media.example.org/" + ident}}

    def fetch_source(self, _url, target):
        copyfile(self.clip, target)
        return "video/mp4"

    def upload_video(self, _path, _mime):
        return "fixture.mp4"

    def download(self, _url, target):
        copyfile(self.clip, target)


def measure(root):
    root.mkdir(exist_ok=False)
    store = Store(root)
    clip = root / "fixture.mp4"
    create_clip(clip, 4, 720, 1280)
    store.control.bootstrap("fixture-capacity-admin", PASSWORD)
    ark = FixtureProvider("ark", clip, 0.15, 2.1)
    relay = FixtureProvider("toapis", clip, 0.32, 3.4)
    white = FixtureProvider("runninghub", clip, 0.5, 1.1)
    worker = Worker(store, ark, None, relay=relay, runninghub=white, poll_seconds=1)
    app = create_app(worker)
    settings = store.control.settings()
    settings = store.control.save_settings({"revision": settings["revision"], "max_active": 8, "max_white_active": 2,
                                           "provider_limits": {"ark": {"max_active": 2}, "toapis": {"max_active": 3}}})
    tasks = []
    for provider in PROVIDERS:
        owner = store.control.create_user("fixture-" + provider, PASSWORD, "user")["id"]
        spec = {"model": WHITE_MODEL if provider == "runninghub" else "seedance-2.5",
                "duration": 4, "title": "隔离容量测试", "garment": "外套", "character": "虚构人物",
                "audio": False, "grain": False, "lock_hair": True,
                "references": {"video": {"url": "https://media.example.org/clip.mp4"}}}
        snapshot = worker.bind_settings({**settings, "poll_seconds": 1}, provider)
        for _ in range(10):
            tasks.append(store.create(str(uuid4()), spec, owner=owner, config=snapshot, provider=provider)["id"])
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
        response = client.put(base + "/" + provider,
                              json={"revision": summary["revision"], "mode": "measured", "samples": report["samples"],
                                    "expected": proposed})
        if response.status_code != 200:
            raise ValueError(f"{provider} 的实测策略应用失败。")
        measured[provider] = {"samples": report["samples"], "observed_peak": report["observed_peak_active"],
                              "p95_seconds": report["p95"], "applied": proposed}
    return {"scope": "local provider fixtures", "archives": len(tasks), "elapsed_seconds": round(monotonic() - started, 2),
            "providers": measured, "passed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(measure(args.directory.resolve()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
