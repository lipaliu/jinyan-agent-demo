"""Per-provider limits and recommendations based on completed task timings."""
import math
import time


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


def time_samples(db, provider, now):
    rows = db.execute("""SELECT created_at, first_preparing_at, submitted_at, provider_started_at,
                                provider_completed_at, updated_at FROM jobs
                         WHERE state='succeeded' AND provider=? AND updated_at BETWEEN ? AND ?
                         ORDER BY updated_at DESC,id DESC LIMIT ?""",
                      (provider, now - WINDOW_SECONDS, now, MAX_SAMPLES))
    samples, events = [], []
    for row in rows:
        created, preparing, submitted, accepted, completed, archived = row
        if not all(type(value) in (int, float) and math.isfinite(value) for value in row):
            continue
        if not now - WINDOW_SECONDS <= created <= preparing <= submitted <= accepted <= completed <= archived:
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


def capacity_report(db, settings, now=None):
    now = time.time() if now is None else now
    minute = int(now // 60)
    recent = {row[0]: row[1] for row in db.execute(
        "SELECT provider,sum(count) FROM provider_rate_limits WHERE minute BETWEEN ? AND ? GROUP BY provider",
        (minute - 14, minute))}
    reports = {}
    for provider in PROVIDERS:
        rules = policy(settings, provider)
        count, peak, delays = time_samples(db, provider, now)
        refusals = recent.get(provider, 0)
        proposal = None
        if count < MIN_SAMPLES or not peak:
            reason = "完整时序样本不足 10 单，保留现有策略。"
        elif refusals:
            reason = "最近 15 分钟出现限流，待限流消退后重新测量。"
        else:
            reason = ""
            proposal = {
                **rules,
                "max_active": min(peak, rules["max_active"], group_limit(settings, provider)),
                **{stage + "_alert_seconds": max(low, min(high, math.ceil(delays[stage] * 1.75)))
                   for stage, (low, high, _) in ALERT_FIELDS.items()},
            }
        reports[provider] = {"settings": rules, "effective_max_active": min(rules["max_active"], group_limit(settings, provider)),
                             "samples": count, "observed_peak_active": peak, "p95": delays,
                             "rate_limits_15m": refusals, "recommended": proposal, "reason": reason}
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
    return [{"provider": provider, "stage": stage, "label": label} for provider, stage, label in sorted(alerts)]
