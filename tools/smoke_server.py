"""Serve an isolated JinYan account and simulated generation channel for browser acceptance."""

import argparse
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from uuid import uuid4

from flask import send_file
from waitress import serve


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jinyan_backend.api import create_app
from jinyan_backend.seedance import Ark
from jinyan_backend.store import Store
from jinyan_backend.worker import Worker


def create_clip(path, duration, width, height, audio=False):
    command = [
        "ffmpeg", "-nostdin", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=steelblue:s={width}x{height}:r=24",
    ]
    if audio:
        command.extend(("-f", "lavfi", "-i", "anullsrc=r=44100"))
    command.extend((
        "-t", str(duration), "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-preset", "ultrafast", "-threads", "2", "-f", "mp4", str(path),
    ))
    subprocess.run(command, capture_output=True, check=True, timeout=20)


class FixtureRelay:
    ready = True

    def __init__(self):
        self.tasks = {}

    def upload(self, path, mime):
        return "https://media.example.org/fixture.mp4"

    def create(self, payload):
        task = "fixture-" + uuid4().hex
        self.tasks[task] = payload
        return task

    def query(self, task_id):
        return {"status": "succeeded", "content": {"video_url": "https://media.example.org/" + task_id}}

    def download(self, url, path):
        task = self.tasks[url.rsplit("/", 1)[1]]
        width, height = (854, 480) if task["aspect_ratio"] == "16:9" else (480, 854)
        create_clip(path, task["duration"], width, height, task["generate_audio"])


class OfflineService:
    ready = False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    args.data_dir.mkdir(parents=False, exist_ok=False)
    create_clip(args.data_dir / "reference.mp4", 4, 480, 854)
    store = Store(args.data_dir)
    store.control.bootstrap("smoke-admin", "Local-browser-fixture-123")
    store.control.create_user("smoke-creator", "Local-browser-fixture-123", "user")
    settings = store.control.settings()
    store.control.save_settings({"revision": settings["revision"], "poll_seconds": 3})
    worker = Worker(store, Ark(""), None, relay=FixtureRelay(), video_provider="toapis", runninghub=OfflineService())
    worker.share_resolver = OfflineService()
    stop = Event()
    thread = Thread(target=worker.run, args=(stop,), kwargs={"channel": "seedance"}, daemon=True)
    app = create_app(worker, worker_alive=thread.is_alive)
    app.get("/_fixture/reference.mp4")(lambda: send_file(args.data_dir.resolve() / "reference.mp4", mimetype="video/mp4"))
    thread.start()
    try:
        serve(app, host="127.0.0.1", port=args.port)
    finally:
        stop.set()
        thread.join(timeout=5)


if __name__ == "__main__":
    main()
