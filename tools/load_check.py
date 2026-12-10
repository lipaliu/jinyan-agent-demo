"""Measure local SQLite admissions and scheduler fairness with simulated provider receipts."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
import math
from pathlib import Path
import sqlite3
import sys
from time import perf_counter
from uuid import uuid4


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jinyan_backend.store import Store


def p95(samples):
    ordered = sorted(samples)
    return round(1000 * ordered[math.ceil(len(ordered) * 0.95) - 1], 2) if ordered else None


def simulate(root, users, per_user, threads):
    root.mkdir(exist_ok=False)
    store = Store(root)
    store.control.bootstrap("load-admin", "Local-load-fixture-123")
    owners = [store.control.create_user(f"fixture-{index:02}", "Local-load-fixture-123", "user")["id"]
              for index in range(users)]
    settings = {**store.control.settings(), "max_active": users, "max_active_per_user": 1,
                "max_queued_per_user": per_user}
    requests = [(owner, str(uuid4())) for _, owner in product(range(per_user), owners)]
    spec = {
        "model": "seedance-2.5", "duration": 5, "title": "仅模拟任务",
        "references": {"video": {"url": "https://media.example.org/fixture.mp4"}},
    }

    def enter(request):
        started = perf_counter()
        try:
            owner, request_id = request
            job = store.create(request_id, spec, owner=owner, config=settings, provider="toapis")
            return perf_counter() - started, job["id"]
        except sqlite3.OperationalError:
            return perf_counter() - started, None

    tests = requests + requests[:users]
    with ThreadPoolExecutor(max_workers=threads) as pool:
        admitted = list(pool.map(enter, tests))
    ids = {key for _, key in admitted if key}
    first_wave = set()
    claim_times = []
    for _ in owners:
        started = perf_counter()
        job = store.next_job(settings, providers=("toapis",))
        if not job or not store.claim(job, settings):
            break
        first_wave.add(job["owner_id"])
        claim_times.append(perf_counter() - started)
    result = {
        "accounts": users, "requests": len(tests), "unique_jobs": len(ids),
        "admission_p95_ms": p95([elapsed for elapsed, _ in admitted]), "claim_p95_ms": p95(claim_times),
        "sqlite_errors": sum(key is None for _, key in admitted), "owners_in_first_wave": len(first_wave),
    }
    result["passed"] = len(ids) == len(requests) and result["sqlite_errors"] == 0 and len(first_wave) == users
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--users", type=int, default=8, choices=range(2, 33), metavar="2–32")
    parser.add_argument("--jobs", type=int, default=12, choices=range(1, 33), metavar="1–32")
    parser.add_argument("--threads", type=int, default=12, choices=range(1, 33), metavar="1–32")
    args = parser.parse_args()
    report = simulate(args.directory, args.users, args.jobs, args.threads)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
