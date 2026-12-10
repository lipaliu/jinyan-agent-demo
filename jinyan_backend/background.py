"""Read backlog and elapsed times for the two media processing queues."""
from contextlib import contextmanager
import time

QUEUES = {
    "preflight": ("reference_preflights", "created_at", "直链预检"),
    "preview": ("video_previews", "COALESCE(queued_at,updated_at)", "兼容预览转码"),
}
DEFAULT_QUEUE_ALERTS = {
    "preflight_queue_count": 8, "preflight_queue_seconds": 45, "preflight_running_seconds": 90,
    "preview_queue_count": 8, "preview_queue_seconds": 90, "preview_running_seconds": 120,
}
QUEUE_ALERT_LABELS = {"depth": "等待数量", "wait": "最长等待时间", "running": "执行时间"}
HISTORY_BUCKET_SECONDS = 300
HISTORY_DAYS = 30
HISTORY_RANGES = {"24h": (86400, 300), "7d": (7 * 86400, 3600), "30d": (30 * 86400, 86400)}


def background_queues(db, settings, now):
    report = {}
    for name, (table, queued_at, label) in QUEUES.items():
        states = {row[0]: (row[1], row[2]) for row in db.execute(
            f"""SELECT state,count(*),min(CASE WHEN state='queued' THEN {queued_at} ELSE updated_at END)
                FROM {table} WHERE state IN ('queued','running') GROUP BY state"""
        )}
        queued, queue_time = states.get("queued", (0, now))
        running, run_time = states.get("running", (0, now))
        queued_age = round(max(0, now - queue_time), 2)
        running_age = round(max(0, now - run_time), 2)
        thresholds = {"depth": settings[name + "_queue_count"], "wait": settings[name + "_queue_seconds"],
                      "running": settings[name + "_running_seconds"]}
        values = {"depth": queued, "wait": queued_age, "running": running_age}
        alerts = [key for key, value in values.items() if value >= thresholds[key]]
        report[name] = {"label": label, "queued": queued, "running": running,
                        "oldest_wait_seconds": queued_age, "longest_run_seconds": running_age,
                        "thresholds": thresholds, "alerts": alerts}
    return report


def write_history(db, queue, now, *, queued=0, started=0, succeeded=0, failed=0, timed_out=0,
                  wait_ms=0, run_ms=0, run_samples=0, depth=None):
    if depth is None:
        table = QUEUES[queue][0]
        depth = db.execute(f"""SELECT COALESCE(sum(state='queued'),0),COALESCE(sum(state='running'),0)
                             FROM {table} WHERE state IN ('queued','running')""").fetchone()
    bucket = int(now) // HISTORY_BUCKET_SECONDS * HISTORY_BUCKET_SECONDS
    db.execute("""INSERT INTO background_queue_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(queue,bucket) DO UPDATE SET
                  queued=queued+excluded.queued,started=started+excluded.started,
                  succeeded=succeeded+excluded.succeeded,failed=failed+excluded.failed,timed_out=timed_out+excluded.timed_out,
                  wait_ms=wait_ms+excluded.wait_ms,run_ms=run_ms+excluded.run_ms,run_samples=run_samples+excluded.run_samples,
                  peak_queued=max(peak_queued,excluded.peak_queued),peak_running=max(peak_running,excluded.peak_running)""",
               (queue, bucket, queued, started, succeeded, failed, timed_out, wait_ms, run_ms, run_samples, *depth))


def elapsed_ms(start, end):
    return max(0, round(1000 * (end - start)))


@contextmanager
def measure_stage(timings, name):
    start = time.monotonic()
    try:
        yield
    finally:
        timings[name] = elapsed_ms(start, time.monotonic())


def record_stages(db, queue, now, timings):
    bucket = int(now) // HISTORY_BUCKET_SECONDS * HISTORY_BUCKET_SECONDS
    for stage, ms in timings.items():
        step = 10 if ms <= 1000 else 100 if ms <= 10000 else 1000 if ms <= 120000 else 10000
        upper = ((ms + step - 1) // step) * step
        db.execute("""INSERT INTO queue_stage_histogram VALUES (?,?,?,?,1)
                      ON CONFLICT(bucket,queue,stage,upper_ms) DO UPDATE SET samples=samples+1""",
                   (bucket, queue, stage, upper))


def stage_percentiles(db, start, end):
    result = {name: {} for name in QUEUES}
    for row in db.execute("""
        WITH bins AS (
            SELECT queue,stage,upper_ms,sum(samples) AS n FROM queue_stage_histogram
            WHERE bucket BETWEEN ? AND ? GROUP BY queue,stage,upper_ms
        ), accumulated AS (
            SELECT queue,stage,upper_ms,sum(n) OVER (PARTITION BY queue,stage ORDER BY upper_ms) AS seen,
                   sum(n) OVER (PARTITION BY queue,stage) AS total FROM bins
        )
        SELECT queue,stage,min(upper_ms),total FROM accumulated WHERE seen*100>=95*total GROUP BY queue,stage
    """, (start, end)):
        queue, stage, upper, samples = row
        result[queue][stage] = {"samples": samples, "p95_seconds": upper / 1000}
    return result


def queue_snapshot(db, queues, now):
    for name, queue in queues.items():
        write_history(db, name, now, depth=(queue["queued"], queue["running"]))
    cutoff = (int(now) - HISTORY_DAYS * 86400) // HISTORY_BUCKET_SECONDS * HISTORY_BUCKET_SECONDS
    db.execute("DELETE FROM background_queue_history WHERE bucket<?", (cutoff,))
    db.execute("DELETE FROM queue_stage_histogram WHERE bucket<?", (cutoff,))
    db.execute("DELETE FROM preview_warm_runs WHERE started_at<?", (cutoff,))


def queue_history(db, period, now):
    span, step = HISTORY_RANGES[period]
    end = int(now) // step * step + step
    start = end - span
    result = {name: {"label": info[2], "buckets": []} for name, info in QUEUES.items()}
    for row in db.execute("""SELECT queue,(bucket/?)*? AS interval_start,
                                    sum(queued) AS queued,sum(started) AS started,sum(succeeded) AS succeeded,
                                    sum(failed) AS failed,sum(timed_out) AS timed_out,sum(wait_ms) AS wait_ms,
                                    sum(run_ms) AS run_ms,sum(run_samples) AS run_samples,
                                    max(peak_queued) AS peak_queued,max(peak_running) AS peak_running
                             FROM background_queue_history WHERE bucket>=? AND bucket<=?
                             GROUP BY queue,interval_start ORDER BY interval_start""",
                          (step, step, start, int(now))):
        item = dict(row)
        name = item.pop("queue")
        wait = item.pop("wait_ms")
        run = item.pop("run_ms")
        samples = item.pop("run_samples")
        item["average_wait_seconds"] = round(wait / item["started"] / 1000, 2) if item["started"] else None
        item["average_run_seconds"] = round(run / samples / 1000, 2) if samples else None
        result[name]["buckets"].append(item)
    for name, stages in stage_percentiles(db, start, int(now)).items():
        result[name]["stage_p95"] = stages
    return {"period": period, "start": start, "end": end, "bucket_seconds": step, "queues": result}
