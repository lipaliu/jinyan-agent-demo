import argparse
from contextlib import ExitStack
import getpass
import json
import logging
import os
import re
import signal
from pathlib import Path
import sqlite3
import sys
from threading import Event, Thread
from time import monotonic

from waitress import create_server
from werkzeug.serving import make_server

from .api import create_app
from .database import DB_FILENAME, backup_database, check_database, restore_database, verify_backup
from .media import TosStorage
from .runtime import ConnectionRefresh, WorkerStatus
from .seedance import Ark, ArkError
from .store import Store
from .toapis import ToApis
from .worker import WORKER_LANES, Worker


def main():
    parser = argparse.ArgumentParser(description="金颜 Agent 本地工作台")
    parser.add_argument("--data-dir", type=Path, default=os.getenv("JINYAN_DATA_DIR"))
    parser.add_argument("--port", type=int, default=18800)
    parser.add_argument("--production", action="store_true", help="使用 Waitress 运行服务")
    parser.add_argument("--role", choices=("all", "web", "worker"), default="all",
                        help="在同一数据目录合并运行，或分别运行 Web 与 Worker")
    parser.add_argument("--require-current-db", action="store_true", help="启动时要求数据库已由独立迁移命令升级")
    parser.add_argument("--prompt-key", action="store_true", help="在终端隐藏输入专用 Key，仅本次运行有效")
    parser.add_argument("--check-key", action="store_true", help="查询方舟任务接口验证鉴权，不创建生成任务")
    parser.add_argument("--init-admin", metavar="USERNAME", help="创建首个管理员并接管历史记录")
    parser.add_argument("--reset-admin-password", metavar="USERNAME", help="在主机终端重置管理员密码")
    parser.add_argument("--local-demo", action="store_true", help="仅供本机单人演示，不启用账号")
    parser.add_argument("--secure-session", action="store_true", help="通过 HTTPS 入口访问时，仅经 HTTPS 传输会话 Cookie")
    database_modes = parser.add_mutually_exclusive_group()
    database_modes.add_argument("--check-db", action="store_true", help="只读检查数据库版本、完整性和记录数")
    database_modes.add_argument("--migrate-db", action="store_true", help="升级数据库结构后退出")
    database_modes.add_argument("--backup-db", type=Path, metavar="DIRECTORY", help="在线备份数据库到新目录")
    database_modes.add_argument("--restore-db", type=Path, metavar="BACKUP", help="把备份恢复至未使用的数据目录")
    database_modes.add_argument("--backup-workspace", type=Path, metavar="DIRECTORY", help="备份数据库、素材和成片到新目录")
    database_modes.add_argument("--restore-workspace", type=Path, metavar="BACKUP", help="把完整快照恢复至未使用的数据目录")
    database_modes.add_argument("--verify-workspace", type=Path, metavar="BACKUP", help="核验快照完整性、素材哈希和凭据密钥")
    args = parser.parse_args()
    if args.local_demo and args.production:
        parser.error("正式服务需要管理员账号，不能使用 --local-demo。")
    if args.init_admin and args.reset_admin_password:
        parser.error("一次只能执行一种账号初始化操作。")
    if args.verify_workspace:
        try:
            report, _ = verify_backup(args.verify_workspace, with_media=True)
            print(json.dumps(report, ensure_ascii=False))
        except (OSError, sqlite3.Error, ValueError) as error:
            parser.error(str(error))
        return 0
    if args.check_db or args.migrate_db or args.backup_db or args.restore_db or args.backup_workspace or args.restore_workspace:
        if args.data_dir is None:
            parser.error("数据库操作需要指定 --data-dir。")
        root = args.data_dir.resolve()
        try:
            if backup := args.restore_db or args.restore_workspace:
                report = restore_database(backup, root, with_media=args.restore_workspace is not None)
            elif destination := args.backup_db or args.backup_workspace:
                report = backup_database(root, destination, with_media=args.backup_workspace is not None)
            else:
                if args.migrate_db:
                    Store(root)
                report = check_database(root / DB_FILENAME)
            print(json.dumps(report, ensure_ascii=False))
        except (OSError, sqlite3.Error, ValueError) as error:
            parser.error(str(error))
        return 0
    provider = os.getenv("JINYAN_VIDEO_PROVIDER", "ark")
    if provider not in ("ark", "toapis"):
        parser.error("JINYAN_VIDEO_PROVIDER 须为 ark 或 toapis。")
    ark_key = os.getenv("JINYAN_ARK_API_KEY", "").strip()
    toapis_key = os.getenv("JINYAN_TOAPIS_API_KEY", "").strip()
    if directory := os.getenv("CREDENTIALS_DIRECTORY"):
        credential = Path(directory) / "toapis.key"
        if credential.is_file():
            toapis_key = credential.read_text(encoding="utf-8").strip()
    if args.prompt_key and provider == "toapis":
        toapis_key = getpass.getpass("金颜专用 ToAPIs Key: ").strip()
    elif args.prompt_key:
        ark_key = getpass.getpass("金颜专用火山方舟 API Key: ").strip()
    relay = ToApis(toapis_key)
    ark = Ark(ark_key)
    if args.check_key:
        try:
            (relay if provider == "toapis" else ark).check_key()
        except ArkError as error:
            print(str(error), file=sys.stderr)
            return 1
        print("生成渠道 API Key 验证通过。")
        return 0

    if args.data_dir is None:
        parser.error("启动工作台需要指定 --data-dir 或 JINYAN_DATA_DIR。")
    if args.require_current_db:
        try:
            if check_database(args.data_dir / DB_FILENAME)["status"] != "ok":
                raise ValueError("请先在隔离快照上演练并执行数据库迁移。")
        except (ValueError, OSError, sqlite3.Error) as error:
            parser.error(str(error))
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
            if not db.execute("SELECT 1 FROM users WHERE is_super_admin=1 AND enabled=1").fetchone():
                parser.error("先用 --init-admin 创建管理员，然后启动金颜。")
    worker = Worker(store, ark, TosStorage.from_env(), relay=relay, video_provider=provider)
    with ExitStack() as stack:
        runs_workers = args.role != "web"
        if runs_workers:
            lock = sqlite3.connect(store.root / "worker-lock.sqlite3", timeout=0)
            stack.callback(lock.close)
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError:
                parser.error("该数据目录已有金颜 Worker 在使用。")
        stop = Event()
        refresh = ConnectionRefresh(worker) if not args.local_demo else lambda: None
        refresh()
        revision = ""
        manifest = Path(__file__).resolve().parent.parent / "release-manifest.json"
        if manifest.is_file():
            revision = json.loads(manifest.read_text(encoding="utf-8")).get("revision", "")
            if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
                parser.error("发布版本清单无效。")
        status = WorkerStatus(worker, revision)
        app = create_app(worker, accounts=not args.local_demo, secure_cookie=args.secure_session,
                         worker_status=status.current, refresh_connections=refresh)
        app.config["RELEASE_REVISION"] = revision
        threads = []
        if runs_workers:
            threads.extend(Thread(target=worker.run, args=(stop,), kwargs={"channel": channel, "stage": stage},
                                  name=f"jinyan-{channel}-{stage}", daemon=True) for channel, stage in WORKER_LANES)
            previews = app.extensions["jinyan_video_previews"]
            preflights = app.extensions["jinyan_reference_preflights"]
            worker.recover()
            app.extensions["jinyan_image_jobs"].recover()
            previews.recover()
            preflights.recover()
            threads.extend((Thread(target=app.extensions["run_jinyan_image_jobs"], args=(stop,),
                                   name="jinyan-image-jobs", daemon=True),
                            Thread(target=previews.run, args=(stop,), name="jinyan-video-previews", daemon=True),
                            Thread(target=preflights.run, args=(stop,), name="jinyan-reference-preflights", daemon=True)))
            pulse = Thread(target=status.run, args=(stop, tuple(threads), refresh), name="jinyan-heartbeat", daemon=True)
            threads.append(pulse)
        if args.role == "worker":
            serve = stop.wait
        elif args.production:
            server = create_server(
                app, host="127.0.0.1", port=args.port, threads=6,
                max_request_body_size=app.config["MAX_CONTENT_LENGTH"], channel_timeout=90,
            )
            serve = server.run
            stack.callback(server.close)
        else:
            server = make_server("127.0.0.1", args.port, app, threaded=True)
            serve = server.serve_forever
            stack.callback(server.server_close)

        def shutdown(signum, frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, shutdown)
        for thread in threads:
            thread.start()
        print("金颜 Worker 已启动" if args.role == "worker" else f"金颜 Web 已运行在 http://127.0.0.1:{args.port}/", flush=True)
        try:
            serve()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            deadline = monotonic() + 110
            for thread in threads:
                thread.join(timeout=max(0, deadline - monotonic()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
