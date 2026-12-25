import io
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from pageforge.queue import Queue, Rejected
from pageforge.storage import Location, save
from pageforge.worker import Pool, handle, online


def hang(pipe, store, job):
    time.sleep(120)


def crash(pipe, store, job):
    os._exit(17)


def add(q, store, text, key):
    digest, size = save(store, "one", io.BytesIO(text), 1024)
    return q.submit("one", "fixture.txt", "txt", digest, size, False, key)[0]["id"]


def test_killed_conversion_releases_capacity(db, tmp_path):
    q = Queue(db)
    store = Location(tmp_path)
    stale = add(q, store, b"bad", "bad")
    start = time.monotonic()
    assert handle(q, store, q.claim(), 0.7, target=hang) == "conversion_timeout"
    assert time.monotonic() - start < 7
    assert q.get("one", stale)["phase"] == "failed"
    ok = add(q, store, b"first\fsecond", "ok")
    assert handle(q, store, q.claim(), 15) == "done"
    assert [u["body"] for u in q.pages("one", ok)] == ["first", "second"]


def test_user_cancellation_terminates_process(db, tmp_path):
    q = Queue(db)
    store = Location(tmp_path)
    jid = add(q, store, b"bad", "cancel")
    stuck = q.claim()
    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(handle, q, store, stuck, 25, target=hang)
        time.sleep(0.3)
        q.cancel("one", jid)
        assert future.result(timeout=6) == "lost_lease"
    assert q.get("one", jid)["phase"] == "cancelled"


def test_abnormal_exit_requeues(db, tmp_path):
    q = Queue(db)
    store = Location(tmp_path)
    jid = add(q, store, b"bad", "crash")
    assert handle(q, store, q.claim(), 15, target=crash) == "process_exited"
    assert q.get("one", jid)["phase"] == "queued"


def test_storage_namespacing_limits_and_worker_presence(db, tmp_path):
    q = Queue(db)
    store = Location(tmp_path)
    save(store, "one", io.BytesIO(b"abc"), 8)
    save(store, "two", io.BytesIO(b"abc"), 8)
    assert len([p for p in (tmp_path / "inputs").rglob("*") if p.is_file()]) == 2
    with pytest.raises(Rejected, match="upload_limit"):
        save(store, "one", io.BytesIO(b"abc"), 2)
    pool = Pool(q, store, 1, 12)
    assert online(db)["nodes"] == 0
    pool.start()
    try:
        assert online(db)["slots"] == 1
    finally:
        pool.close()
    assert online(db)["nodes"] == 0
