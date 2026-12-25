"""One disposable parser process per document. Supervisors hold the lease and commit all progress."""

import contextlib
import json
import logging
import multiprocessing as mp
import os
import threading
import time
from dataclasses import asdict
from uuid import uuid4

from .parser import InvalidDocument, Unit, parse
from .queue import Queue, Rejected
from .storage import Location, fetch

LOG = logging.getLogger(__name__)
MAX_MESSAGE = 4 * 1024 * 1024
MAX_TOTAL = 8 * 1024 * 1024


def child_parse(pipe, storage, job):
    def send(kind, **data):
        pipe.send_bytes(json.dumps(dict(kind=kind, **data), ensure_ascii=False).encode("utf8"))

    # No database credentials are needed by the parser.
    for name in ("DATABASE_URL", "TENANT_KEYS", "API_KEY", "POSTGRES_PASSWORD"):
        os.environ.pop(name, None)
    try:
        with fetch(storage, job) as path:
            size = 0
            for unit in parse(path, job["file_kind"], bool(job["ocr"])):
                size += len(unit.text.encode("utf8"))
                if size > MAX_TOTAL:
                    raise InvalidDocument("result_limit")
                send("unit", item=asdict(unit))
        send("complete")
    except InvalidDocument as bad:
        send("failure", reason=str(bad))
    except OSError:
        send("failure", reason="input_unavailable", retryable=True)
    except Exception:
        send("failure", reason="cannot_parse")
    finally:
        pipe.close()


def handle(queue: Queue, store: Location, job, timeout: float, *, target=child_parse, stop=None):
    ctx = mp.get_context("spawn")
    read, write = ctx.Pipe(duplex=False)
    child = ctx.Process(target=target, args=(write, store, job), daemon=True)
    until = time.monotonic() + timeout
    renew = min(1, queue.limits.lease_ms / 3000)
    next_beat = time.monotonic() + renew
    reason = "process_exited"
    retry = True
    try:
        child.start()
        write.close()
        while True:
            now = time.monotonic()
            if stop is not None and stop.is_set():
                reason = "shutdown"
                break
            if now >= until:
                reason = "conversion_timeout"
                retry = False
                break
            if now >= next_beat:
                queue.renew(job)
                next_beat = now + renew
            if read.poll(min(0.12, until - now)):
                try:
                    packet = json.loads(read.recv_bytes(MAX_MESSAGE))
                except (EOFError, OSError, ValueError):
                    break
                if time.monotonic() >= until:
                    reason = "conversion_timeout"
                    retry = False
                    break
                if packet["kind"] == "complete":
                    queue.finish(job)
                    return "done"
                if packet["kind"] == "failure":
                    reason = packet["reason"]
                    retry = packet.get("retryable", False)
                    break
                queue.write(job, Unit(**packet["item"]))
            elif not child.is_alive():
                break
    except Rejected as lost:
        if lost.code == "lost_lease":
            return "lost_lease"
        reason = lost.code
        retry = False
    finally:
        write.close()
        read.close()
        if child.pid is not None:
            child.join(0.15)
            if child.is_alive():
                child.terminate()
                child.join(1)
            if child.is_alive():
                child.kill()
                child.join(2)
            child.close()
    try:
        queue.fail(job, reason, retry)
    except Rejected as lost:
        if lost.code != "lost_lease":
            raise
        return "lost_lease"
    return reason


def online(db):
    with db.tx(False) as tx:
        row = tx.one(
            """
              SELECT count(*) AS nodes,coalesce(sum(slots),0) AS slots,coalesce(sum(busy),0) AS busy
              FROM pf_worker WHERE touched_ms>?
              """,
            (tx.now() - 10000,),
        )
        return {k: int(v) for k, v in row.items()}


class Pool:
    def __init__(self, queue, storage, slots, timeout):
        if not 1 <= slots <= 12 or timeout <= 0:
            raise ValueError("invalid pool")
        self.queue = queue
        self.storage = storage
        self.slots = slots
        self.timeout = timeout
        self.node = uuid4().hex
        self.stop = threading.Event()
        self.threads = []
        self.guard = threading.Lock()
        self.busy = 0

    def heartbeat(self):
        with self.guard:
            busy = self.busy
        with self.queue.db.tx() as tx:
            tx.execute(
                """
                    INSERT INTO pf_worker(node_id,slots,busy,touched_ms) VALUES(?,?,?,?)
                    ON CONFLICT(node_id) DO UPDATE SET touched_ms=excluded.touched_ms,
                    slots=excluded.slots,busy=excluded.busy
                    """,
                (self.node, self.slots, busy, tx.now()),
            )
            tx.execute("DELETE FROM pf_worker WHERE touched_ms<?", (tx.now() - 3600000,))

    def monitor(self):
        while not self.stop.wait(2):
            try:
                self.heartbeat()
                self.queue.reap()
            except Exception:
                LOG.exception("worker heartbeat unavailable")

    def loop(self):
        while not self.stop.is_set():
            try:
                job = self.queue.claim()
                if not job:
                    self.stop.wait(0.35)
                    continue
                with self.guard:
                    self.busy += 1
                try:
                    handle(self.queue, self.storage, job, self.timeout, stop=self.stop)
                finally:
                    with self.guard:
                        self.busy -= 1
            except Exception:
                LOG.exception("supervisor failed; uncommitted jobs will be reclaimed")
                self.stop.wait(1)

    def start(self):
        self.heartbeat()
        self.threads = [
            threading.Thread(target=target, daemon=True)
            for target in [self.monitor] + [self.loop] * self.slots
        ]
        for t in self.threads:
            t.start()

    def close(self):
        self.stop.set()
        for t in self.threads:
            t.join(10)
        with contextlib.suppress(Exception), self.queue.db.tx() as tx:
            tx.execute("DELETE FROM pf_worker WHERE node_id=?", (self.node,))
