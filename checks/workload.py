"""Bounded admission and drain under concurrent HTTP uploads. Only uses temporary, synthetic data."""

import json
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from pageforge.api import create_app
from pageforge.database import Database
from pageforge.queue import Limits, Queue
from pageforge.settings import Settings
from pageforge.worker import Pool

from .server import serve


def exercise(temp: Path):
    dsn = os.getenv("TEST_DATABASE_URL", "")
    if dsn and urlsplit(dsn).path != "/pages_test":
        raise RuntimeError("Use only an isolated pages_test database")
    a, b = token_hex(16), token_hex(16)
    prefix = token_hex(5)
    cfg = Settings(temp, dsn, keys=f"a{prefix}={a},b{prefix}={b}", workers=0, limits=Limits(12, 2))
    keys = [{"X-API-Key": k} for k in (a, b)]

    def body(n):
        return "\f".join(f"batch {n}, sheet {i + 1}" for i in range(15)).encode()

    with ExitStack() as stack:
        url = stack.enter_context(serve(create_app(cfg)))
        c = stack.enter_context(httpx.Client(base_url=url, trust_env=False, timeout=25))

        def send(n, team=0, k=None):
            return c.post(
                "/api/jobs",
                files={"file": (f"{n}.txt", body(n))},
                headers={**keys[team], "Idempotency-Key": k or f"batch-{n}"},
            )

        assert c.get("/ready").status_code == 503
        with ThreadPoolExecutor(16) as threads:
            same = list(threads.map(send, [0] * 48))
            assert Counter(r.status_code for r in same) == {202: 1, 200: 47}
            assert len({r.json()["job"]["id"] for r in same}) == 1
            first = same[0].headers["location"]
            assert send(1, k="batch-0").status_code == 409
            more = list(threads.map(send, range(1, 25)))
            assert Counter(r.status_code for r in more) == {202: 11, 429: 13}
            assert all("retry-after" in r.headers for r in more if r.status_code == 429)
            assert send(0).status_code == 200
            assert c.get(first, headers=keys[1]).status_code == 404
            others = list(threads.map(lambda n: send(n, 1), range(12)))
            assert all(r.status_code == 202 for r in others)
        # Two independent connection pools and worker node identities share one queue.
        for _ in range(2):
            db = Database(dsn, temp)
            stack.callback(db.close)
            pool = Pool(Queue(db, cfg.limits), cfg.storage, 2, 35)
            pool.start()
            stack.callback(pool.close)
        assert c.get("/ready").status_code == 200
        start = time.monotonic()
        peaks = [0, 0]
        while True:
            rows = [c.get("/api/jobs", headers=k).raise_for_status().json() for k in keys]
            for i, jobs in enumerate(rows):
                peaks[i] = max(peaks[i], sum(job["phase"] == "running" for job in jobs))
                assert len(jobs) == 12 and peaks[i] <= cfg.limits.running
                assert all(job["phase"] not in {"failed", "cancelled"} for job in jobs)
            if all(job["phase"] == "done" for jobs in rows for job in jobs):
                break
            assert time.monotonic() - start < 145
            time.sleep(0.1)
        elapsed = time.monotonic() - start
        verified = 0
        for jobs, key in zip(rows, keys, strict=True):
            for item in jobs:
                assert item["attempt"] == 1 and item["written"] == 15
                path = "/api/jobs/" + item["id"]
                text = body(int(item["filename"][:-4])).decode().split("\f")
                pages = c.get(path + "/pages?limit=20", headers=key).raise_for_status().json()
                assert [p["body"] for p in pages] == text
                verified += len(pages)
        return {
            "scope": "loopback HTTP; synthetic UTF-8 documents, 15 units each, OCR off",
            "database": "PostgreSQL" if dsn else "SQLite",
            "client_threads": 16,
            "duplicate_requests": len(same),
            "distinct_jobs_for_duplicates": 1,
            "new_requests_after_first": len(more),
            "admitted_after_first": 11,
            "rejected_429": 13,
            "second_tenant_admitted_while_first_full": len(others),
            "nodes": 2,
            "slots_per_node": 2,
            "running_limit_per_tenant": cfg.limits.running,
            "sampled_peak_running": peaks,
            "jobs_completed": sum(map(len, rows)),
            "units_verified_in_order": verified,
            "seconds_after_starting_workers": round(elapsed, 2),
        }


def main():
    with TemporaryDirectory() as tmp:
        data = exercise(Path(tmp))
    report = Path(os.getenv("REPORT", "runs/workload.json"))
    report.parent.mkdir(exist_ok=True, parents=True)
    report.write_text(json.dumps(data, indent=2) + "\n", encoding="utf8")
    print(data)


if __name__ == "__main__":
    main()
