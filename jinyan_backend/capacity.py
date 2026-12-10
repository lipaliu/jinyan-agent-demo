"""Per-provider limits and recommendations based on completed task timings."""
import math
import time
from .video_options import DURATION_LIMITS, RESOLUTIONS


PROVIDERS = ("ark", "toapis", "runninghub")
WINDOW_SECONDS = 7 * 86400
MIN_SAMPLES = 10
MAX_SAMPLES = 200
ALERT_FIELDS = {
    "queue": (15, 3600, 600),
    "submission": (15, 7200, 180),
    "generation": (30, 86400, 1800),
    "archive": (15, 7200, 300),
}
SPEC_KEYS = {f"{provider}/{model}/{resolution}" for provider in ("ark", "toapis")
             for model in DURATION_LIMITS for resolution in RESOLUTIONS}


def validate_spec_limits(limits):
    if (not isinstance(limits, dict) or not limits.keys() <= SPEC_KEYS
            or any(type(value) is not int or not 1 <= value <= 40 for value in limits.values())):
        raise ValueError("分规格并发须为受支持的渠道、模型、清晰度和 1–40 的整数。")


def group_limit(settings, provider):
    return settings["max_white_active"] if provider == "runninghub" else settings["max_active"]


def policy(settings, provider):
    limits = {
        "max_active": group_limit(settings, provider),
        "submit_interval_seconds": settings["submit_interval_seconds"],
        **{stage + "_alert_seconds": spec[2] for stage, spec in ALERT_FIELDS.items()},
        "rate_limit_alert_count": 3,
    }
    limits.update(settings.get("provider_limits", {}).get(provider, {}))
    return limits


def validate_limits(payload):
    if not isinstance(payload, dict) or not payload.keys() <= set(PROVIDERS):
        raise ValueError("供应商配置无效。")
    for provider, rules in payload.items():
        bounds = {
            "max_active": (1, 12 if provider == "runninghub" else 40),
            "submit_interval_seconds": (1, 60),
            **{stage + "_alert_seconds": spec[:2] for stage, spec in ALERT_FIELDS.items()},
            "rate_limit_alert_count": (1, 100),
        }
        if not isinstance(rules, dict) or not rules.keys() <= bounds.keys():
            raise ValueError("供应商并发或告警字段无效。")
        for key, value in rules.items():
            low, high = bounds[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{provider} 的 {key} 须为 {low}–{high} 的整数。")


def percentile(values):
    ordered = sorted(values)
    return round(ordered[math.ceil(len(ordered) * 0.95) - 1], 2) if ordered else None


def time_samples(db, provider, now, *, since=0, cohort=None):
    start = max(since, now - WINDOW_SECONDS)
    scope = " AND j.capacity_model=? AND j.capacity_resolution=?" if cohort else ""
    rows = db.execute("""SELECT created_at, first_preparing_at, submitted_at, provider_started_at,
                                provider_completed_at, updated_at FROM jobs j
                         WHERE state='succeeded' AND provider=? AND updated_at BETWEEN ? AND ?
                           AND created_at>=? AND created_at<=first_preparing_at AND first_preparing_at<=submitted_at
                           AND submitted_at<=provider_started_at AND provider_started_at<=provider_completed_at
                           AND provider_completed_at<=updated_at"""
                      + scope + " ORDER BY updated_at DESC,id DESC LIMIT ?",
                      (provider, start, now, start, *(cohort or ()), MAX_SAMPLES))
    samples, events = [], []
    for row in rows:
        created, preparing, submitted, accepted, completed, archived = row
        if not all(type(value) in (int, float) and math.isfinite(value) for value in row):
            continue
        if not start <= created <= preparing <= submitted <= accepted <= completed <= archived:
            continue
        samples.append((preparing - created, submitted - preparing, accepted - submitted,
                        accepted - preparing, completed - accepted, archived - completed))
        if completed > accepted:
            events.extend(((accepted, 1), (completed, -1)))
    active = peak = 0
    for _, change in sorted(events):
        active += change
        peak = max(peak, active)
    delays = {stage: percentile([sample[index] for sample in samples]) for index, stage in enumerate(
        ("queue", "preparation", "submit_request", "submission", "generation", "archive"))}
    return len(samples), peak, delays


def record_rate_limit(store, provider):
    minute = int(time.time() // 60)
    with store.connection() as db:
        db.execute("""INSERT INTO provider_rate_limits VALUES (?,?,1)
                      ON CONFLICT(provider,minute) DO UPDATE SET count=count+1""", (provider, minute))
        db.execute("DELETE FROM provider_rate_limits WHERE minute<?", (minute - 7 * 24 * 60,))


def record_incident(store, job, phase, kind, *, now=None):
    minute = int((time.time() if now is None else now) // 60)
    with store.connection() as db:
        db.execute("INSERT OR IGNORE INTO provider_incidents VALUES (?,?,?,?,?)",
                   (job["provider"], minute, job["id"], phase, kind))
        db.execute("DELETE FROM provider_incidents WHERE minute<?", (minute - WINDOW_SECONDS // 60,))


def incident_health(db, provider, now, tracking_since, *, cohort=None):
    since = max(tracking_since, now - WINDOW_SECONDS)
    minute = int(now // 60)
    scope = " AND j.capacity_model=? AND j.capacity_resolution=?" if cohort else ""
    successful = db.execute("""SELECT count(*) FROM jobs j WHERE provider=? AND state='succeeded'
                              AND updated_at BETWEEN ? AND ?""" + scope,
                            (provider, since, now, *(cohort or ()))).fetchone()[0]
    affected, failures, timeouts, recent, recent_timeouts, overlap = db.execute("""
        WITH by_job AS (
            SELECT i.job_id,max(kind='failure') AS failed,max(kind='timeout') AS timed_out,
                   max(minute>=?) AS recent,max(minute>=? AND kind='timeout') AS recent_timeout
            FROM provider_incidents i JOIN jobs j ON j.id=i.job_id
            WHERE i.provider=? AND minute BETWEEN ? AND ?
            """ + scope + """ GROUP BY i.job_id
        )
        SELECT count(*), COALESCE(sum(failed),0), COALESCE(sum(timed_out),0), COALESCE(sum(recent),0),
               COALESCE(sum(recent_timeout),0),
               COALESCE(sum(j.state='succeeded' AND j.provider=? AND j.updated_at BETWEEN ? AND ?),0)
        FROM by_job JOIN jobs j ON j.id=by_job.job_id
        """, (minute - 14, minute - 14, provider, int(since // 60), minute, *(cohort or ()),
              provider, since, now)).fetchone()
    total = successful + affected - overlap
    return {"since": since, "completed_jobs": successful, "observed_jobs": total, "affected_jobs": affected,
            "failed_jobs": failures, "timed_out_jobs": timeouts, "affected_percent": round(100 * affected / total, 2) if total else 0,
            "affected_15m": recent, "timeouts_15m": recent_timeouts}


def capacity_cohorts(db, now):
    since = max(now - WINDOW_SECONDS, db.execute("SELECT started_at FROM capacity_tracking WHERE id=1").fetchone()[0])
    groups = db.execute("""
        SELECT provider,capacity_model,capacity_resolution FROM jobs
        WHERE state='succeeded' AND updated_at BETWEEN ? AND ?
        UNION
        SELECT i.provider,j.capacity_model,j.capacity_resolution FROM provider_incidents i
        JOIN jobs j ON j.id=i.job_id WHERE i.minute BETWEEN ? AND ?
        ORDER BY 1,2,3
    """, (since, now, int(since // 60), int(now // 60))).fetchall()
    result = {provider: [] for provider in PROVIDERS}
    for provider, model, resolution in groups:
        if provider not in result:
            continue
        cohort = (model, resolution)
        count, peak, delays = time_samples(db, provider, now, since=since, cohort=cohort)
        health = incident_health(db, provider, now, since, cohort=cohort)
        result[provider].append({"model": model, "resolution": resolution, "samples": count,
                                 "sample_limit": MAX_SAMPLES, "observed_peak_active": peak, "p95": delays,
                                 "health": health})
    return result


def capacity_report(db, settings, now=None):
    now = time.time() if now is None else now
    minute = int(now // 60)
    recent = {row[0]: row[1] for row in db.execute(
        "SELECT provider,sum(count) FROM provider_rate_limits WHERE minute BETWEEN ? AND ? GROUP BY provider",
        (minute - 14, minute))}
    tracking_since = db.execute("SELECT started_at FROM capacity_tracking WHERE id=1").fetchone()[0]
    reports = {}
    for provider in PROVIDERS:
        rules = policy(settings, provider)
        count, peak, delays = time_samples(db, provider, now, since=tracking_since)
        refusals = recent.get(provider, 0)
        health = incident_health(db, provider, now, tracking_since)
        proposal = None
        if count < MIN_SAMPLES or not peak:
            reason = "完整时序样本不足 10 单，保留现有策略。"
        elif refusals:
            reason = "最近 15 分钟出现限流，待限流消退后重新测量。"
        elif health["timeouts_15m"] or health["affected_15m"] >= 2:
            reason = "最近 15 分钟有超时或多单供应商失败，暂停应用实测建议。"
        elif health["affected_jobs"] and health["affected_jobs"] * 10 >= health["observed_jobs"]:
            reason = "观测期受供应商失败或超时影响的任务达到 10%，暂停应用实测建议。"
        else:
            reason = ""
            proposal = {
                **rules,
                "max_active": min(peak, rules["max_active"], group_limit(settings, provider)),
                **{stage + "_alert_seconds": max(low, min(high, math.ceil(delays[stage] * 1.75)))
                   for stage, (low, high, _) in ALERT_FIELDS.items()},
            }
        active_limit = min(rules["max_active"], group_limit(settings, provider))
        if provider == "toapis" and settings.get("toapis_unlimited_inflight"):
            active_limit = settings["provider_limits"].get(provider, {}).get("max_active")
        reports[provider] = {"settings": rules, "effective_max_active": active_limit,
                             "samples": count, "observed_peak_active": peak, "p95": delays,
                             "health": health, "rate_limits_15m": refusals, "recommended": proposal, "reason": reason}
    return reports


def capacity_alerts(db, report, now):
    active = db.execute("""SELECT provider,state,count(*) AS count,
                                  min(CASE state WHEN 'queued' THEN created_at
                                     WHEN 'preparing' THEN COALESCE(first_preparing_at,stage_started_at,updated_at)
                                     WHEN 'submitting' THEN COALESCE(first_preparing_at,stage_started_at,updated_at)
                                     WHEN 'downloading' THEN COALESCE(provider_completed_at,stage_started_at,updated_at)
                                     ELSE COALESCE(provider_started_at,stage_started_at,updated_at) END) AS oldest
                           FROM jobs WHERE state IN ('queued','preparing','submitting','provider_queued','running','downloading')
                           GROUP BY provider,state""")
    stages = {"queued": ("queue", "排队"), "preparing": ("submission", "素材准备或提交"),
              "submitting": ("submission", "素材准备或提交"), "provider_queued": ("generation", "上游生成"),
              "running": ("generation", "上游生成"), "downloading": ("archive", "归档")}
    alerts = set()
    for provider, state, _, oldest in active:
        if provider not in report:
            continue
        stage, label = stages[state]
        if now - oldest >= report[provider]["settings"][stage + "_alert_seconds"]:
            alerts.add((provider, stage, label + "已超过阈值"))
    for provider, current in report.items():
        if current["rate_limits_15m"] >= current["settings"]["rate_limit_alert_count"]:
            alerts.add((provider, "rate_limit", "最近 15 分钟限流次数超过阈值"))
        health = current["health"]
        if health["timeouts_15m"] or health["affected_15m"] >= 2:
            alerts.add((provider, "incident", "最近 15 分钟发生超时或多单失败"))
    return [{"provider": provider, "stage": stage, "label": label} for provider, stage, label in sorted(alerts)]
