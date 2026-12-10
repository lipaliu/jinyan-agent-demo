import argparse
from contextlib import closing
import getpass
import logging
import os
import signal
from pathlib import Path
import sqlite3
import sys
from threading import Event, Thread

from waitress import create_server
from werkzeug.serving import make_server

from .api import create_app
from .media import TosStorage
from .seedance import Ark, ArkError
from .store import Store
from .toapis import ToApis
from .worker import Worker


def main():
    parser = argparse.ArgumentParser(description="金颜 Agent 本地工作台")
    parser.add_argument("--data-dir", type=Path, default=os.getenv("JINYAN_DATA_DIR"))
    parser.add_argument("--port", type=int, default=18800)
    parser.add_argument("--production", action="store_true", help="使用 Waitress 运行服务")
    parser.add_argument("--prompt-key", action="store_true", help="在终端隐藏输入专用 Key，仅本次运行有效")
    parser.add_argument("--check-key", action="store_true", help="验证当前生成渠道的 API Key")
    args = parser.parse_args()
    provider = os.getenv("JINYAN_VIDEO_PROVIDER", "ark")
    if provider not in ("ark", "toapis"):
        parser.error("JINYAN_VIDEO_PROVIDER 须为 ark 或 toapis。")
    ark_key = os.getenv("JINYAN_ARK_API_KEY", "").strip()
    relay = None
    if provider == "toapis":
        toapis_key = os.getenv("JINYAN_TOAPIS_API_KEY", "").strip()
        if directory := os.getenv("CREDENTIALS_DIRECTORY"):
            credential = Path(directory) / "toapis.key"
            if credential.is_file():
                toapis_key = credential.read_text(encoding="utf-8").strip()
        if args.prompt_key:
            toapis_key = getpass.getpass("金颜专用 ToAPIs Key: ").strip()
        relay = ToApis(toapis_key)
    elif args.prompt_key:
        ark_key = getpass.getpass("金颜专用火山方舟 API Key: ").strip()
    ark = Ark(ark_key)
    if args.check_key:
        try:
            (relay or ark).check_key()
        except ArkError as error:
            print(str(error), file=sys.stderr)
            return 1
        print("生成渠道 API Key 验证通过。")
        return 0

    if args.data_dir is None:
        parser.error("启动工作台需要指定 --data-dir 或 JINYAN_DATA_DIR。")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    store = Store(args.data_dir)
    worker = Worker(store, ark, TosStorage.from_env() if relay is None else None, relay=relay)
    # Only one scheduler may reopen the journal and recover active jobs.
    with closing(sqlite3.connect(store.root / "worker-lock.sqlite3", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            parser.error("该数据目录已有金颜后端在使用。")
        stop = Event()
        thread = Thread(target=worker.run, args=(stop,), name="jinyan-worker", daemon=True)
        app = create_app(worker, worker_alive=thread.is_alive)
        if args.production:
            server = create_server(
                app, host="127.0.0.1", port=args.port, threads=6,
                max_request_body_size=app.config["MAX_CONTENT_LENGTH"], channel_timeout=90,
            )
            serve, close = server.run, server.close
        else:
            server = make_server("127.0.0.1", args.port, app, threaded=True)
            serve, close = server.serve_forever, server.server_close

        def shutdown(signum, frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, shutdown)
        worker.recover()
        thread.start()
        print(f"金颜 Agent 已运行在 http://127.0.0.1:{args.port}/", flush=True)
        try:
            serve()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            close()
            thread.join(timeout=38)
    return 0


if __name__ == "__main__":
    sys.exit(main())
