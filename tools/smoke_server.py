"""Serve an isolated JinYan account and simulated generation channel for browser acceptance."""

import argparse
from io import BytesIO
import os
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from threading import Event, Thread
import time
from uuid import uuid4

from flask import send_file
from PIL import Image
from waitress import serve


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jinyan_backend.api import create_app
from jinyan_backend.store import Store
from jinyan_backend.video_options import FIXED_RATIOS, SIZES
from jinyan_backend.worker import STAGES, Worker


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
    key = "offline-fixture"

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
        ratio = "9:16" if task["aspect_ratio"] == "adaptive" else task["aspect_ratio"]
        width, height = SIZES[task["resolution"]][FIXED_RATIOS.index(ratio)]
        if task["model"] == "seedance-2" and task["resolution"] == "480p":
            width, height = {"16:9": (864, 496), "9:16": (496, 864)}.get(ratio, (width, height))
        create_clip(path, task["duration"], width, height, task["generate_audio"])


class OfflineService:
    ready = False


class FixtureImageSource:
    ready = True
    key = "offline-image-fixture"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    args.data_dir.mkdir(parents=False, exist_ok=False)
    create_clip(args.data_dir / "reference.mp4", 4, 480, 854)
    sample_image = args.data_dir.resolve() / "garment.jpg"
    Image.new("RGB", (320, 480), "steelblue").save(sample_image, "JPEG")
    store = Store(args.data_dir)
    store.control.bootstrap("smoke-admin", "Local-browser-fixture-123")
    store.control.create_user("smoke-creator", "Local-browser-fixture-123", "user")
    with store.connection() as db:
        encoded = db.execute("SELECT password_hash FROM users WHERE username='smoke-creator'").fetchone()[0]
        db.executemany("INSERT INTO users(id,username,password_hash,role,created_at) VALUES (?,?,?,'user',?)",
                       [(uuid4().hex, f"fixture-{number:02}", encoded, time.time()) for number in range(34)])
        db.execute("INSERT INTO users(id,username,password_hash,role,created_at) VALUES (?,?,?,'user',?)",
                   (uuid4().hex, "zz-search-fixture", encoded, time.time()))
    settings = store.control.settings()
    store.control.save_settings({"revision": settings["revision"], "poll_seconds": 3})
    worker = Worker(store, FixtureImageSource(), None, relay=FixtureRelay(), video_provider="toapis", runninghub=OfflineService())
    worker.share_resolver = OfflineService()
    stop = Event()
    threads = [Thread(target=worker.run, args=(stop,), kwargs={"channel": "seedance", "stage": stage}, daemon=True)
               for stage in STAGES]
    os.environ["JINYAN_SEEDREAM_MODEL"] = "offline-image-model"
    def slow_reference(_url, target, *, limit):
        time.sleep(3)
        copyfile(args.data_dir / "reference.mp4", target)

    app = create_app(worker, worker_alive=lambda: all(thread.is_alive() for thread in threads),
                     image_editor=lambda *_: BytesIO(sample_image.read_bytes()), reference_fetcher=slow_reference)
    app.get("/_fixture/reference.mp4", endpoint="fixture_video")(
        lambda: send_file(args.data_dir.resolve() / "reference.mp4", mimetype="video/mp4")
    )
    app.get("/_fixture/garment.jpg", endpoint="fixture_garment")(lambda: send_file(sample_image, mimetype="image/jpeg"))
    image_worker = Thread(target=app.extensions["run_jinyan_image_jobs"], args=(stop,), daemon=True)
    preview_worker = Thread(target=app.extensions["jinyan_video_previews"].run, args=(stop,), daemon=True)
    preflight_worker = Thread(target=app.extensions["jinyan_reference_preflights"].run, args=(stop,), daemon=True)
    for thread in threads:
        thread.start()
    image_worker.start()
    preview_worker.start()
    preflight_worker.start()
    try:
        serve(app, host="127.0.0.1", port=args.port)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=5)
        image_worker.join(timeout=5)
        preview_worker.join(timeout=5)
        preflight_worker.join(timeout=5)


if __name__ == "__main__":
    main()
