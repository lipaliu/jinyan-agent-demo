"""Normalize provider queries for scheduling and result archival."""
from dataclasses import dataclass
import math
import re


@dataclass(frozen=True)
class ProviderResult:
    status: str | None
    usage: dict | None
    progress: int | None
    completed_at: float | None
    error_code: str | None
    urls: tuple

    @classmethod
    def from_response(cls, response):
        if not isinstance(response, dict):
            response = {}
        reported = response.get("status")
        timed_out = reported in ("timeout", "timed_out")
        status = {
            "queued": "queued", "running": "running", "succeeded": "succeeded", "failed": "failed",
            "cancelled": "cancelled", "canceled": "cancelled", "expired": "expired",
            "timeout": "failed", "timed_out": "failed",
        }.get(reported) if isinstance(reported, str) else None
        progress = response.get("progress")
        progress = min(99, max(1, round(progress))) if type(progress) in (int, float) and math.isfinite(progress) and 0 < progress < 100 else None
        completed = response.get("completed_at") or response.get("finished_at")
        completed = completed if type(completed) in (int, float) and math.isfinite(completed) else None
        error, content = response.get("error"), response.get("content")
        code = error.get("code") if isinstance(error, dict) else None
        code = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,80}", code) else None
        if timed_out:
            code = "Timeout"
        urls = tuple(dict.fromkeys(url for url in (content.get("video_url"), content.get("fallback_url"))
                                   if isinstance(url, str) and 0 < len(url) <= 4096)) if isinstance(content, dict) else ()
        usage = response.get("usage")
        return cls(status, usage if isinstance(usage, dict) else None, progress, completed, code, urls)
