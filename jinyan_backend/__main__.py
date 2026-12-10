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
from time import monotonic

from waitress import create_server
from werkzeug.serving import make_server

from .api import create_app
from .media import TosStorage
from .runninghub import WHITE_MODEL
from .seedance import Ark, ArkError
from .store import Store
from .worker import Worker


def main():
    parser = argparse.ArgumentParser(description="金颜 Agent 本地工作台")
    parser.add_argument("--data-dir", type=Path, default=os.getenv("JINYAN_DATA_DIR"))
    parser.add_argument("--port", type=int, default=18800)
    parser.add_argument("--production", action="store_true", help="使用 Waitress 运行服务")
    parser.add_argument("--prompt-key", action="store_true", help="在终端隐藏输入专用 Key，仅本次运行有效")
    parser.add_argument("--check-key", action="store_true", help="查询方舟任务接口验证鉴权，不创建生成任务")
    args = parser.parse_args()
    api_key = getpass.getpass("金颜专用火山方舟 API Key: ") if args.prompt_key else os.getenv("JINYAN_ARK_API_KEY", "")
    ark = Ark(api_key.strip())
    if args.check_key:
        try:
            ark.check_key()
        except ArkError as error:
            print(str(error), file=sys.stderr)
            return 1
        print("方舟任务查询验证通过。")
        return 0

    if args.data_dir is None:
        parser.error("启动工作台需要指定 --data-dir 或 JINYAN_DATA_DIR。")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    store = Store(args.data_dir)
    worker = Worker(store, ark, TosStorage.from_env())
    # Only one scheduler may reopen the journal and recover active jobs.
    with closing(sqlite3.connect(store.root / "worker-lock.sqlite3", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            parser.error("该数据目录已有金颜后端在使用。")
        stop = Event()
        threads = [Thread(target=worker.run, args=(stop,), kwargs={"channel": channel},
                          name=f"jinyan-{channel}", daemon=True) for channel in ("seedance", WHITE_MODEL)]
        app = create_app(worker, worker_alive=lambda: all(thread.is_alive() for thread in threads))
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
        for thread in threads:
            thread.start()
        print(f"金颜 Agent 已运行在 http://127.0.0.1:{args.port}/", flush=True)
        try:
            serve()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            close()
            deadline = monotonic() + 38
            for thread in threads:
                thread.join(timeout=max(0, deadline - monotonic()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
