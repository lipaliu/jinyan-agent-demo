"""Read-only dispatch metrics, workspace inventory and rollback comparisons."""

from contextlib import closing
import math
from pathlib import Path
import re
import time

from .database import DB_FILENAME, open_readonly, workspace_media


BUSINESS_TABLES = ("users", "assets", "scenes", "scene_details", "scene_folders", "jobs", "points_ledger",
                   "job_point_records", "point_orders", "job_provider_costs", "provider_cost_revisions",
                   "job_review_closures", "runtime_settings", "model_point_rates", "point_packages",
                   "templates", "portraits", "notices", "feedback", "service_secrets", "provider_asset_grants",
                   "image_jobs")


def dispatch_metrics(db, now=None):
    now = time.time() if now is None else now
    queue_times = sorted(row[0] for row in db.execute(
        """SELECT first_preparing_at-created_at FROM jobs WHERE first_preparing_at>=?
           ORDER BY first_preparing_at DESC LIMIT 2000""", (now - 86400,)
    ))
    held = db.execute("""SELECT count(*),COALESCE(sum(p.points),0) FROM job_point_records p JOIN jobs j ON p.job_id=j.id
                        WHERE p.state='pending' AND p.account_type='external'
                          AND j.state IN ('query_failed','archive_failed','submit_unknown') AND p.created_at<?""",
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
