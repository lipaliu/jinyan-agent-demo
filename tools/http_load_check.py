"""Exercise uploads, admissions, receipts, worker scheduling and ranges on the offline fixture."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from time import monotonic, perf_counter, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import requests

from load_check import p95


def run(base, count, users):
    parsed = urlsplit(base)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path:
        raise ValueError("此容量测试仅适用于本机夹具服务。")
    sample = requests.get(base + "/_fixture/reference.mp4", timeout=5)
    sample.raise_for_status()
    cookies = []
    for number in range(users):
        reply = requests.post(base + "/api/account/login", timeout=8,
            json={"username": f"fixture-{number:02}", "password": "Local-browser-fixture-123"})
        reply.raise_for_status()
        cookies.append(reply.cookies.get_dict())

    def exercise(index):
        owner = cookies[index % users]
        started = perf_counter()
        upload = requests.post(base + "/api/assets", cookies=owner, timeout=12, data={"kind": "video"},
                               files={"file": ("reference.mp4", sample.content, "video/mp4")})
        upload.raise_for_status()
        upload_time = perf_counter() - started
        payload = {"request_id": str(uuid4()), "title": f"离线容量验收 {index}", "model": "seedance-2.5",
                   "duration": 4, "garment": "米色夹克", "character": "虚构人物",
                   "references": {"video": {"upload_id": upload.json()["id"]}}}
        started = perf_counter()
        result = requests.post(base + "/api/jobs", cookies=owner, json=payload, timeout=12)
        result.raise_for_status()
        admission_time = perf_counter() - started
        job = result.json()["id"]
        replay = requests.post(base + "/api/jobs", cookies=owner, json=payload, timeout=12)
        replay.raise_for_status()
        receipt = requests.get(base + "/api/jobs/receipts/" + payload["request_id"], cookies=owner, timeout=10)
        receipt.raise_for_status()
        if replay.json()["id"] != job or receipt.json()["id"] != job:
            raise ValueError("任务重试或回执未关联原单。")
        return job, owner, upload_time, admission_time

    with ThreadPoolExecutor(max_workers=min(10, count)) as pool:
        records = list(pool.map(exercise, range(count)))

    pending = {job: owner for job, owner, _, _ in records}
    archives, started = 0, monotonic()
    while pending and monotonic() - started < 105:
        for job, owner in list(pending.items()):
            reply = requests.get(base + "/api/jobs/" + job, cookies=owner, timeout=10)
            reply.raise_for_status()
            result = reply.json()
            if result["state"] in ("failed", "expired", "submit_unknown", "archive_failed"):
                raise ValueError(f"夹具任务进入异常状态 {result['state']}。")
            if result["state"] == "succeeded":
                clip = requests.get(base + result["download_url"], cookies=owner,
                                    headers={"Range": "bytes=0-255"}, timeout=10)
                if clip.status_code != 206 or len(clip.content) != 256:
                    raise ValueError("原片下载未按预期返回字节范围。")
                del pending[job]
                archives += 1
        if pending:
            sleep(1)
    return {"users": users, "uploads": count, "unique_jobs": len({row[0] for row in records}),
            "verified_receipts": count, "archives_with_range": archives,
            "upload_p95_ms": p95([item[2] for item in records]), "admission_p95_ms": p95([item[3] for item in records]),
            "seconds_to_archive": round(monotonic() - started, 2), "passed": archives == count}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--jobs", type=int, default=12, choices=range(1, 25), metavar="1–24")
    parser.add_argument("--users", type=int, default=4, choices=range(1, 9), metavar="1–8")
    args = parser.parse_args()
    if args.jobs > args.users * 8:
        parser.error("每个测试账号最多分配 8 条任务。")
    report = run(args.url, args.jobs, args.users)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
