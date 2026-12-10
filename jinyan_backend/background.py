"""Read backlog and elapsed times for the two media processing queues."""

QUEUES = {
    "preflight": ("reference_preflights", "created_at", "直链预检"),
    "preview": ("video_previews", "COALESCE(queued_at,updated_at)", "兼容预览转码"),
}
DEFAULT_QUEUE_ALERTS = {
    "preflight_queue_count": 8, "preflight_queue_seconds": 45, "preflight_running_seconds": 90,
    "preview_queue_count": 8, "preview_queue_seconds": 90, "preview_running_seconds": 120,
}
QUEUE_ALERT_LABELS = {"depth": "等待数量", "wait": "最长等待时间", "running": "执行时间"}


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
