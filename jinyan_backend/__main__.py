import argparse
from contextlib import closing
import getpass
import logging
import os
from pathlib import Path
import sqlite3
import sys
from threading import Event, Thread

from werkzeug.serving import make_server

from .api import create_app
from .media import TosStorage
from .seedance import Ark, ArkError
from .store import Store
from .worker import Worker


def main():
    parser = argparse.ArgumentParser(description="金颜 Agent 本地工作台")
    parser.add_argument("--data-dir", type=Path, default=os.getenv("JINYAN_DATA_DIR"))
    parser.add_argument("--port", type=int, default=18800)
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
        server = make_server("127.0.0.1", args.port, create_app(worker), threaded=True)
        worker.recover()
        stop = Event()
        thread = Thread(target=worker.run, args=(stop,), name="jinyan-worker", daemon=True)
        thread.start()
        print(f"金颜 Agent 已运行在 http://127.0.0.1:{args.port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            server.server_close()
            thread.join(timeout=38)
    return 0


if __name__ == "__main__":
    sys.exit(main())
