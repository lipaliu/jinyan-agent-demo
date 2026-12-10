"""Read-only dispatch metrics, workspace inventory and rollback comparisons."""

from contextlib import closing
import math
from pathlib import Path
import re
import sqlite3
import time
import hashlib
import json
from datetime import datetime, timezone

from .database import DB_FILENAME, open_readonly, verify_backup, workspace_media


BUSINESS_TABLES = ("users", "assets", "scenes", "scene_details", "scene_folders", "jobs", "points_ledger",
                   "job_point_records", "point_orders", "job_provider_costs", "provider_cost_revisions",
                   "job_review_closures", "runtime_settings", "model_point_rates", "point_packages",
                   "templates", "portraits", "notices", "feedback", "service_secrets", "provider_asset_grants",
                   "image_jobs", "hold_assignments")

AGED_HOLD = """p.state='pending' AND p.account_type='external'
               AND j.state IN ('query_failed','archive_failed','submit_unknown') AND p.created_at<?"""


def aged_holds(db, now, *, offset=0, limit=51):
    return [dict(row) for row in db.execute("""
        SELECT j.id AS job_id,j.provider,j.state,p.points,p.created_at AS held_since,
               u.username,a.reviewer,r.username AS reviewer_name,a.updated_at
        FROM job_point_records p JOIN jobs j ON p.job_id=j.id
        JOIN users u ON u.id=p.owner_id LEFT JOIN hold_assignments a ON a.job_id=j.id
        LEFT JOIN users r ON r.id=a.reviewer WHERE """ + AGED_HOLD + """
        ORDER BY p.created_at,j.id LIMIT ? OFFSET ?""", (now - 21600, limit, offset))]


def dispatch_metrics(db, now=None):
    now = time.time() if now is None else now
    queue_times = sorted(row[0] for row in db.execute(
        """SELECT first_preparing_at-created_at FROM jobs WHERE first_preparing_at>=?
           ORDER BY first_preparing_at DESC LIMIT 2000""", (now - 86400,)
    ))
    held = db.execute("""SELECT count(*),COALESCE(sum(p.points),0) FROM job_point_records p JOIN jobs j ON p.job_id=j.id
                        WHERE """ + AGED_HOLD,
                      (now - 6 * 3600,)).fetchone()
    return {"queue_samples_24h": len(queue_times),
            "queue_p95_seconds": round(queue_times[math.ceil(len(queue_times) * 0.95) - 1], 2) if queue_times else None,
            "aged_hold_jobs": held[0], "aged_hold_points": held[1]}


def rollback_delta(database, backup):
    """Compare business rows using the columns available in both schema versions."""
    with closing(open_readonly(database)) as db:
        db.execute("ATTACH DATABASE ? AS baseline", (backup.resolve().as_uri() + "?mode=ro",))
        db.execute("BEGIN")
        tables = {schema: {row[0] for row in db.execute(
            f"SELECT name FROM {schema}.sqlite_schema WHERE type='table'"
        )} for schema in ("main", "baseline")}
        changes = {}
        for table in BUSINESS_TABLES:
            present = [schema for schema in tables if table in tables[schema]]
            if not present:
                continue
            if len(present) == 1:
                count = db.execute(f"SELECT count(*) FROM {present[0]}.{table}").fetchone()[0]
                if count:
                    changes[table] = {"rows": count, "only_in": present[0]}
                continue
            schemas = {schema: {row[1] for row in db.execute(f"PRAGMA {schema}.table_info({table})")} for schema in tables}
            common = ", ".join('"' + name + '"' for name in sorted(schemas["main"] & schemas["baseline"]))
            difference = {}
            if common:
                for left, right in (("main", "baseline"), ("baseline", "main")):
                    count = db.execute(f"""SELECT count(*) FROM (
                        SELECT {common} FROM {left}.{table} EXCEPT SELECT {common} FROM {right}.{table}
                    )""").fetchone()[0]
                    if count:
                        difference[left + "_only"] = count
            if difference:
                changes[table] = difference
    return {"business_rows_differ": bool(changes), "tables": changes}


def storage_inventory(workspace, *, now=None):
    root = workspace.resolve()
    now = time.time() if now is None else now
    registered = set(workspace_media(root / DB_FILENAME))
    result = {"registered_bytes": 0, "registered_missing": 0, "unreferenced_bytes": 0,
              "old_temporary_bytes": 0, "old_temporary_files": 0}
    for relative in registered:
        if not (root / relative).is_file():
            result["registered_missing"] += 1
    for folder in ("uploads", "results", "image-results"):
        directory = root / folder
        if not directory.is_dir() or directory.resolve() != directory:
            continue
        for file in directory.iterdir():
            if not file.is_file() or file.is_symlink():
                continue
            try:
                stat = file.stat()
            except FileNotFoundError:
                continue
            if Path(folder, file.name) in registered:
                result["registered_bytes"] += stat.st_size
            elif re.fullmatch(r"[0-9a-f]{32}\.(?:part|source\.part)", file.name) and now - stat.st_mtime > 86400:
                result["old_temporary_bytes"] += stat.st_size
                result["old_temporary_files"] += 1
            else:
                result["unreferenced_bytes"] += stat.st_size
    return result


def maintenance_plan(workspace, backups, *, now=None):
    now = time.time() if now is None else now
    root, backup_root = workspace.resolve(strict=True), backups.resolve(strict=True)
    if root == backup_root or root in backup_root.parents or backup_root in root.parents:
        raise ValueError("备份根目录必须独立于运行数据目录。")
    inventory = storage_inventory(root, now=now)
    candidates = []
    with closing(open_readonly(root / DB_FILENAME)) as db:
        for folder in ("video-previews",):
            parent = root / folder
            if not parent.is_dir() or parent.resolve() != parent:
                continue
            for file in sorted(parent.iterdir()):
                if not re.fullmatch(r"[a-f0-9]{32}\.(?:mp4|part)", file.name) or file.is_symlink() or not file.is_file():
                    continue
                stat = file.stat()
                if now - stat.st_mtime < 7 * 86400 or db.execute(
                    "SELECT 1 FROM video_previews WHERE job_id=? AND state IN ('queued','running')", (file.stem,),
                ).fetchone():
                    continue
                candidates.append({"file": file.relative_to(root).as_posix(), "size": stat.st_size,
                                   "mtime_ns": stat.st_mtime_ns})
    valid, unverified = [], []
    for folder in sorted(backup_root.iterdir()):
        if not folder.is_dir() or folder.resolve() != folder:
            continue
        try:
            verification, _ = verify_backup(folder, with_media=True)
            manifest = folder / "database-backup.json"
            stamp = manifest.stat().st_mtime
            valid.append({"path": str(folder), "backup_at": stamp,
                          "day": datetime.fromtimestamp(stamp, timezone.utc).date().isoformat(),
                          "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                          "verified": verification})
        except (OSError, ValueError, sqlite3.Error, KeyError):
            unverified.append(str(folder))
    valid.sort(key=lambda item: (item["backup_at"], item["path"]), reverse=True)
    keep, review, days = [], [], set()
    for item in valid:
        day = item["day"]
        if len(days) < 7 and day not in days:
            days.add(day)
            keep.append(item)
        else:
            review.append(item)
    return {"workspace": str(root), "backups": str(backup_root), "inventory": inventory,
            "preview_candidates": candidates, "preview_candidate_bytes": sum(item["size"] for item in candidates),
            "keep_backups": keep, "review_backups": review, "unverified_backups": unverified}


def quarantine_previews(workspace, plan, destination):
    root = workspace.resolve(strict=True)
    if str(root) != plan.get("workspace") or destination.resolve().parent != root:
        raise ValueError("预览隔离目录必须位于计划的工作区根目录。")
    destination = destination.resolve()
    if destination.exists() or not re.fullmatch(r"preview-quarantine-[a-zA-Z0-9-]{1,40}", destination.name):
        raise ValueError("预览隔离目录必须为未使用的 preview-quarantine-* 目录。")
    if not plan["preview_candidates"]:
        return {"moved": [], "bytes": 0}
    with closing(sqlite3.connect(root / "worker-lock.sqlite3", timeout=0)) as lease:
        lease.execute("BEGIN EXCLUSIVE")
        current = maintenance_plan(root, Path(plan["backups"]))
        if current["preview_candidates"] != plan["preview_candidates"]:
            raise ValueError("预览文件自计划生成后发生变化，请重新扫描。")
        destination.mkdir()
        journal = destination / "quarantine.json"
        journal.write_text(json.dumps(plan["preview_candidates"], ensure_ascii=False, indent=2), encoding="utf-8")
        moved = []
        for item in plan["preview_candidates"]:
            source = root / item["file"]
            source.rename(destination / source.name)
            moved.append(item)
        lease.rollback()
    return {"destination": str(destination), "moved": moved, "bytes": sum(item["size"] for item in moved)}
