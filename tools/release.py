"""Build and verify release bundles and check an installed JinYan service."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parent.parent
MANIFEST = "release-manifest.json"
FULL_REVISION = re.compile(r"[0-9a-f]{40}")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def bundle(revision, target):
    commit = git("rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    stamp = int(git("show", "-s", "--format=%ct", commit))
    timestamp = datetime.fromtimestamp(stamp, tz=timezone.utc).timetuple()[:6]
    with ZipFile(BytesIO(git("archive", "--format=zip", commit))) as source:
        files = {entry.filename: sha256(source.read(entry)).hexdigest() for entry in source.infolist() if not entry.is_dir()}
        if MANIFEST in files:
            raise ValueError("源码中包含保留的发布清单路径。")
        manifest = {"format": 1, "revision": commit, "files": files}
        with ZipFile(target, "x", compression=ZIP_DEFLATED) as output:
            for name in sorted(files):
                output.writestr(source.getinfo(name), source.read(name))
            entry = ZipInfo(MANIFEST, timestamp)
            output.writestr(entry, encoded(manifest), compress_type=ZIP_DEFLATED)
    return verify_bundle(target, commit)


def read_manifest(raw, expected):
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or manifest.get("format") != 1 or not FULL_REVISION.fullmatch(str(manifest.get("revision"))):
        raise ValueError("发布清单格式或版本无效。")
    if expected and manifest["revision"] != expected:
        raise ValueError("发布清单与指定提交不一致。")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("发布清单缺少文件。")
    for name, digest in files.items():
        if ("\\" in name or ":" in name or any(part in {"", ".", ".."} for part in name.split("/"))
                or name == MANIFEST or not re.fullmatch(r"[a-f0-9]{64}", str(digest))):
            raise ValueError("发布清单包含无效的文件路径或哈希。")
    return manifest


def verify_bundle(path, expected=None):
    with ZipFile(path) as archive:
        manifest = read_manifest(archive.read(MANIFEST), expected)
        names = archive.namelist()
        if len(names) != len(set(names)) or set(names) != set(manifest["files"]) | {MANIFEST}:
            raise ValueError("发布包文件与清单不一致。")
        for name, digest in manifest["files"].items():
            if sha256(archive.read(name)).hexdigest() != digest:
                raise ValueError(f"发布文件哈希不匹配：{name}")
    return {"revision": manifest["revision"], "files": len(manifest["files"])}


def verify_install(root, expected=None):
    root = root.resolve()
    manifest = read_manifest((root / MANIFEST).read_bytes(), expected)
    for name, digest in manifest["files"].items():
        path = root / name
        if path.resolve() != path or not path.is_file() or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"安装文件缺失或哈希不匹配：{name}")
    return {"revision": manifest["revision"], "files": len(manifest["files"])}


class InspectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def smoke(url, *, expected=None, white_model=False):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" and (parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"})):
        raise ValueError("公网验收须使用 HTTPS。")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment or parsed.username:
        raise ValueError("请填写站点根地址。")
    base = url.rstrip("/")
    opener = build_opener(InspectRedirect())
    observations = {}
    for path, code in (("/", 302), ("/login", 200), ("/api/health", 200), ("/api/ready", 200)):
        try:
            response = opener.open(base + path, timeout=8)
        except HTTPError as error:
            response = error
        with response:
            observations[path] = response.code
            if response.code != code:
                raise ValueError(f"{path} 返回 HTTP {response.code}，预期 {code}。")
            if path == "/" and response.headers.get("Location") not in ("/login", base + "/login"):
                raise ValueError("首页没有跳转至本站登录页。")
            if path == "/api/health" and json.loads(response.read(32_768)).get("status") != "ok":
                raise ValueError("健康检查失败。")
            if path == "/api/ready":
                ready = json.loads(response.read(32_768))
                required = ("generation_ready", "local_video_ready", "white_model_ready") if white_model else (
                    "generation_ready", "local_video_ready")
                if ready.get("status") != "ready" or any(ready.get(flag) is not True for flag in required):
                    raise ValueError("Worker 或本次发布要求的生成能力未就绪。")
                if expected and ready.get("revision") != expected:
                    raise ValueError("线上运行版本与发布清单不一致。")
                observations["capabilities"] = {flag: ready.get(flag) for flag in (*required, "white_model_ready")}
    return observations


def check_host(install, data, backup, expected):
    sys.path.insert(0, str(ROOT))
    from jinyan_backend.database import DB_FILENAME, check_database, verify_backup

    release = verify_install(install, expected)
    database = check_database(data / DB_FILENAME)
    if database["status"] != "ok":
        raise ValueError("数据库版本需要升级。")
    disks = {}
    for name, directory in (("install", install), ("data", data)):
        total, used, free = shutil.disk_usage(directory)
        if free < max(5 * 2**30, total // 10):
            raise ValueError(f"{name} 的剩余磁盘空间低于发布阈值。")
        disks[name] = {"free": free, "total": total, "used_percent": round(100 * used / total, 2)}
    report = {"release": release, "database": database, "disks": disks}
    if backup:
        snapshot, _ = verify_backup(backup, with_media=True)
        report["verified_backup"] = snapshot
    return report


def rollback_check(data, backup):
    sys.path.insert(0, str(ROOT))
    from jinyan_backend.database import DB_FILENAME, verify_backup
    from jinyan_backend.operations import rollback_delta, storage_inventory

    snapshot, _ = verify_backup(backup, with_media=True)
    return {"verified_backup": snapshot, "delta": rollback_delta(data / DB_FILENAME, backup / DB_FILENAME),
            "storage": storage_inventory(data)}


def acceptance(bundle_path, install, data, backup, web, public, expected=None, *, white_model=False):
    package = verify_bundle(bundle_path, expected)
    revision = package["revision"]
    return {"bundle": package, "host": check_host(install, data, backup, revision),
            "web": smoke(web, expected=revision, white_model=white_model),
            "public": smoke(public, expected=revision, white_model=white_model),
            "rollback": rollback_check(data, backup)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    build = modes.add_parser("build")
    build.add_argument("target", type=Path)
    build.add_argument("--revision", default="HEAD")
    for mode in ("verify-bundle", "verify-install"):
        verify = modes.add_parser(mode)
        verify.add_argument("target", type=Path)
        verify.add_argument("--revision")
    check = modes.add_parser("smoke")
    check.add_argument("url")
    check.add_argument("--revision")
    check.add_argument("--white-model", action="store_true")
    host = modes.add_parser("check-host")
    host.add_argument("install", type=Path)
    host.add_argument("data", type=Path)
    host.add_argument("--backup", type=Path)
    host.add_argument("--revision")
    rollback = modes.add_parser("rollback-check")
    rollback.add_argument("data", type=Path)
    rollback.add_argument("backup", type=Path)
    accept = modes.add_parser("acceptance")
    for argument in ("bundle", "install", "data", "backup"):
        accept.add_argument(argument, type=Path)
    accept.add_argument("--web", required=True)
    accept.add_argument("--public", required=True)
    accept.add_argument("--revision")
    accept.add_argument("--white-model", action="store_true")
    maintenance = modes.add_parser("maintenance-plan")
    maintenance.add_argument("data", type=Path)
    maintenance.add_argument("backups", type=Path)
    quarantine = modes.add_parser("quarantine-previews")
    quarantine.add_argument("data", type=Path)
    quarantine.add_argument("plan", type=Path)
    quarantine.add_argument("destination", type=Path)
    args = parser.parse_args()
    commands = {
        "build": lambda: bundle(args.revision, args.target),
        "verify-bundle": lambda: verify_bundle(args.target, args.revision),
        "verify-install": lambda: verify_install(args.target, args.revision),
        "smoke": lambda: smoke(args.url, expected=args.revision, white_model=args.white_model),
        "check-host": lambda: check_host(args.install, args.data, args.backup, args.revision),
        "rollback-check": lambda: rollback_check(args.data, args.backup),
        "acceptance": lambda: acceptance(args.bundle, args.install, args.data, args.backup,
                                          args.web, args.public, args.revision, white_model=args.white_model),
    }
    sys.path.insert(0, str(ROOT))
    from jinyan_backend.operations import maintenance_plan, quarantine_previews
    commands.update({
        "maintenance-plan": lambda: maintenance_plan(args.data, args.backups),
        "quarantine-previews": lambda: quarantine_previews(args.data, json.loads(args.plan.read_text(encoding="utf-8-sig")), args.destination),
    })
    try:
        print(encoded(commands[args.mode]()).decode(), end="")
    except (ValueError, OSError, KeyError, BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
