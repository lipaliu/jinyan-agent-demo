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
from .console import restore_connections
from .media import TosStorage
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
    parser.add_argument("--init-admin", metavar="USERNAME", help="创建首个管理员并接管历史记录")
    parser.add_argument("--reset-admin-password", metavar="USERNAME", help="在主机终端重置管理员密码")
    parser.add_argument("--local-demo", action="store_true", help="仅供本机单人演示，不启用账号")
    parser.add_argument("--secure-session", action="store_true", help="通过 HTTPS 入口访问时，仅经 HTTPS 传输会话 Cookie")
    args = parser.parse_args()
    if args.local_demo and args.production:
        parser.error("正式服务需要管理员账号，不能使用 --local-demo。")
    if args.init_admin and args.reset_admin_password:
        parser.error("一次只能执行一种账号初始化操作。")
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
    if args.init_admin or args.reset_admin_password:
        password = getpass.getpass("管理员密码: ")
        if password != getpass.getpass("再次确认密码: "):
            parser.error("两次输入的密码不同。")
        try:
            if args.init_admin:
                store.control.bootstrap(args.init_admin, password)
            else:
                store.control.recover_admin(args.reset_admin_password, password)
        except ValueError as error:
            parser.error(str(error))
        print("管理员账号已准备好。")
        return 0
    if not args.local_demo:
        with store.connection() as db:
            if not db.execute("SELECT 1 FROM users WHERE role='admin' AND enabled=1").fetchone():
                parser.error("先用 --init-admin 创建管理员，然后启动金颜。")
    worker = Worker(store, ark, TosStorage.from_env())
    # Only one scheduler may reopen the journal and recover active jobs.
    with closing(sqlite3.connect(store.root / "worker-lock.sqlite3", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            parser.error("该数据目录已有金颜后端在使用。")
        stop = Event()
        thread = Thread(target=worker.run, args=(stop,), name="jinyan-worker", daemon=True)
        if not args.local_demo:
            restore_connections(worker)
        app = create_app(worker, worker_alive=thread.is_alive, accounts=not args.local_demo,
                         secure_cookie=args.secure_session)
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
