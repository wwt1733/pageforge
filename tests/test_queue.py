from concurrent.futures import ThreadPoolExecutor

import pytest

from pageforge.parser import Unit
from pageforge.queue import Limits, Queue, Rejected


def submit(q, content="a", tenant="blue", key=None):
    return q.submit(tenant, "input.txt", "txt", content * 64, 80, False, key)


def test_concurrent_upload_admission_and_key_conflict(db):
    queue = Queue(db, Limits(2, 1))
    with ThreadPoolExecutor(8) as threads:
        items = list(threads.map(lambda i: submit(queue, key=f"req{i % 8}"), range(32)))
    assert len({job["id"] for job, _ in items}) == 1
    assert sum(dupe for _, dupe in items) == 31
    with pytest.raises(Rejected, match="idempotency_conflict"):
        submit(queue, "b", key="req0")
    submit(queue, "b")
    with pytest.raises(Rejected, match="queue_full"):
        submit(queue, "c")
    assert submit(queue, "b")[1]
    assert not submit(queue, "b", "other")[1]


def test_tenant_fairness_under_concurrent_claim(db):
    queue = Queue(db, Limits(6, 2))
    for team in ("blue", "red"):
        for content in "abcde":
            submit(queue, content, team)
    with ThreadPoolExecutor(8) as pool:
        pool_results = list(pool.map(lambda i: queue.claim(), range(16)))
    jobs = [j for j in pool_results if j]
    assert len({j["id"] for j in jobs}) == 4
    assert sorted(j["tenant"] for j in jobs) == ["blue", "blue", "red", "red"]
    assert queue.claim() is None


def test_cancellation_suppresses_late_results(db):
    q = Queue(db)
    job, _ = submit(q)
    worker = q.claim()
    q.write(worker, Unit(1, 2, "A", "line", "text"))
    assert q.get("blue", job["id"])["written"] == 1
    with pytest.raises(Rejected, match="result_not_ready"):
        q.pages("blue", job["id"])
    with pytest.raises(Rejected, match="not_found"):
        q.cancel("red", job["id"])
    assert q.cancel("blue", job["id"])["phase"] == "cancelled"
    with pytest.raises(Rejected, match="lost_lease"):
        q.finish(worker)
    q.retry("blue", job["id"])
    fresh = q.claim()
    with pytest.raises(Rejected, match="lost_lease"):
        q.write(worker, Unit(2, 2, "B", "late", "text"))
    q.write(fresh, Unit(1, 1, "fresh", "correct", "text"))
    q.finish(fresh)
    assert [p["body"] for p in q.pages("blue", job["id"])] == ["correct"]
    assert len(q.history("blue", job["id"])) == 6


def test_expiration_requeues_and_fences_old_worker(db):
    q = Queue(db, Limits(max_attempts=2))
    job, _ = submit(q)
    old = q.claim()
    q.write(old, Unit(1, 2, "A", "bad", "text"))
    with db.tx() as tx:
        tx.execute("UPDATE pf_job SET expires_ms=1 WHERE id=?", (job["id"],))
    with pytest.raises(Rejected, match="lost_lease"):
        q.renew(old)
    assert q.reap() == 1
    assert q.reap() == 0
    assert q.get("blue", job["id"])["written"] == 0
    with db.tx() as tx:
        tx.execute("UPDATE pf_job SET available_ms=1 WHERE id=?", (job["id"],))
    replacement = q.claim()
    q.fail(replacement, "storage_failure", True)
    assert q.get("blue", job["id"])["phase"] == "failed"


def test_unit_order_and_incomplete_result(db):
    q = Queue(db)
    submit(q)
    worker = q.claim()
    with pytest.raises(Rejected, match="invalid_progress"):
        q.write(worker, Unit(2, 2, "A", "line", "text"))
    with pytest.raises(Rejected, match="incomplete_result"):
        q.finish(worker)
    q.write(worker, Unit(1, 2, "A", "line", "text"))
    with pytest.raises(Rejected, match="incomplete_result"):
        q.finish(worker)
