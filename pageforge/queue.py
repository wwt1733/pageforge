"""Durable admission control and lease-fenced progress. No data parsing under a database lock."""

from dataclasses import dataclass
from uuid import uuid4

from .database import Database
from .parser import MAX_TEXT, MAX_UNITS, Unit


class Rejected(Exception):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Limits:
    capacity: int = 48
    running: int = 2
    lease_ms: int = 15000
    max_attempts: int = 3

    def __post_init__(self):
        if not (
            1 <= self.running <= self.capacity <= 2000
            and self.lease_ms >= 1000
            and 1 <= self.max_attempts <= 10
        ):
            raise ValueError("invalid queue settings")


VISIBLE = "id,filename,file_kind,size_bytes,ocr,phase,created_ms,updated_ms,attempt,unit_count,written,error_code"


def _note(tx, jid, reason):
    tx.execute(
        """
        INSERT INTO pf_activity(job_id,job_seq,at_ms,phase,attempt,reason)
        SELECT id,(SELECT COALESCE(MAX(job_seq),0)+1 FROM pf_activity WHERE job_id=?),?,phase,attempt,?
        FROM pf_job WHERE id=?
        """,
        (jid, tx.now(), reason, jid),
    )


def _tenant_lock(tx, name):
    tx.execute("INSERT INTO pf_tenant(tenant) VALUES(?) ON CONFLICT DO NOTHING", (name,))
    tx.one("SELECT * FROM pf_tenant WHERE tenant=?" + tx.lock(), (name,))


def _get(tx, tenant, jid, lock=False):
    item = tx.one(
        f"SELECT {VISIBLE} FROM pf_job WHERE tenant=? AND id=?" + (tx.lock() if lock else ""),
        (tenant, jid),
    )
    if item is None:
        raise Rejected("not_found", 404)
    return item


class Queue:
    def __init__(self, db: Database, limits=Limits()):
        self.db = db
        self.limits = limits

    def capacity(self, tenant):
        with self.db.tx(False) as tx:
            stats = tx.many(
                "SELECT phase, COUNT(*) AS n FROM pf_job WHERE tenant=? GROUP BY phase", (tenant,)
            )
        counts = {row["phase"]: row["n"] for row in stats}
        in_use = counts.get("running", 0) + counts.get("queued", 0)
        return {
            "counts": counts,
            "free": max(0, self.limits.capacity - in_use),
            "capacity": self.limits.capacity,
            "max_running": self.limits.running,
        }

    def _admit(self, tx, tenant):
        used = tx.one(
            "SELECT count(*) AS n FROM pf_job WHERE tenant=? AND phase IN ('queued','running')",
            (tenant,),
        )
        if used["n"] >= self.limits.capacity:
            raise Rejected("queue_full", 429)

    def _admission(self, tx, tenant, kind, sha256, ocr, key):
        existing = tx.one(
            "SELECT id FROM pf_job WHERE tenant=? AND digest=? AND file_kind=? AND ocr=?",
            (tenant, sha256, kind, int(ocr)),
        )
        bound = (
            tx.one("SELECT job_id FROM pf_request WHERE tenant=? AND request_key=?", (tenant, key))
            if key
            else None
        )
        if bound and (not existing or bound["job_id"] != existing["id"]):
            raise Rejected("idempotency_conflict")
        if not existing:
            self._admit(tx, tenant)
        return existing, bound

    def preflight(self, tenant, kind, sha256, ocr, key):
        # Fail cheap before persisting an object. This is not a reservation.
        # submit() repeats the checks under the tenant lock after storage I/O.
        with self.db.tx() as tx:
            _tenant_lock(tx, tenant)
            self._admission(tx, tenant, kind, sha256, ocr, key)

    def submit(self, tenant, filename, kind, sha256, size, ocr, key):
        with self.db.tx() as tx:
            _tenant_lock(tx, tenant)
            existing, bound = self._admission(tx, tenant, kind, sha256, ocr, key)
            if not existing:
                jid = uuid4().hex
                now = tx.now()
                tx.execute(
                    """
                    INSERT INTO pf_job(id,tenant,filename,file_kind,digest,size_bytes,ocr,phase,created_ms,updated_ms,available_ms)
                    VALUES(?,?,?,?,?,?,?,'queued',?,?,?)
                    """,
                    (jid, tenant, filename, kind, sha256, size, int(ocr), now, now, now),
                )
                _note(tx, jid, "accepted")
            else:
                jid = existing["id"]
            if key and not bound:
                tx.execute("INSERT INTO pf_request VALUES(?,?,?)", (tenant, key, jid))
            return _get(tx, tenant, jid), bool(existing)

    def get(self, tenant, jid):
        with self.db.tx(False) as tx:
            return _get(tx, tenant, jid)

    def recent(self, tenant, limit=50):
        with self.db.tx(False) as tx:
            return tx.many(
                f"SELECT {VISIBLE} FROM pf_job WHERE tenant=? ORDER BY created_ms DESC,id LIMIT ?",
                (tenant, limit),
            )

    def history(self, tenant, jid):
        with self.db.tx(False) as tx:
            _get(tx, tenant, jid)
            return tx.many(
                "SELECT at_ms,phase,attempt,reason FROM pf_activity WHERE job_id=? ORDER BY job_seq",
                (jid,),
            )

    def pages(self, tenant, jid, after=0, limit=25):
        with self.db.tx(False) as tx:
            job = _get(tx, tenant, jid)
            if job["phase"] != "done":
                raise Rejected("result_not_ready")
            return tx.many(
                """
                SELECT ordinal,title,method,body FROM pf_unit
                WHERE job_id=? AND ordinal>? ORDER BY ordinal LIMIT ?
                """,
                (jid, after, limit),
            )

    def claim(self):
        with self.db.tx() as tx:
            now = tx.now()
            # A short lock on one eligible tenant prevents concurrent claims exceeding its quota.
            team = tx.one(
                """
                SELECT t.tenant FROM pf_tenant t
                WHERE EXISTS(SELECT 1 FROM pf_job j WHERE j.tenant=t.tenant AND j.phase='queued' AND j.available_ms<=?)
                AND (SELECT count(*) FROM pf_job j WHERE j.tenant=t.tenant AND j.phase='running') < ?
                ORDER BY t.last_claim_ms, t.tenant LIMIT 1
                """
                + tx.lock(skip=True),
                (now, self.limits.running),
            )
            if not team:
                return None
            tenant = team["tenant"]
            if (
                tx.one(
                    "SELECT count(*) AS n FROM pf_job WHERE tenant=? AND phase='running'", (tenant,)
                )["n"]
                >= self.limits.running
            ):
                return None
            job = tx.one(
                """
                SELECT * FROM pf_job WHERE tenant=? AND phase='queued' AND available_ms<=?
                ORDER BY available_ms,created_ms,id LIMIT 1
                """
                + tx.lock(skip=True),
                (tenant, now),
            )
            if job is None:
                return None
            now = tx.now()
            token = uuid4().hex
            tx.execute("UPDATE pf_tenant SET last_claim_ms=? WHERE tenant=?", (now, tenant))
            tx.execute(
                """
                UPDATE pf_job SET phase='running',lease=?,expires_ms=?,attempt=attempt+1,updated_ms=?,
                    unit_count=0,written=0,error_code=NULL WHERE id=?
                """,
                (token, now + self.limits.lease_ms, now, job["id"]),
            )
            _note(tx, job["id"], "claimed")
            return tx.one("SELECT * FROM pf_job WHERE id=?", (job["id"],))

    def _owned(self, tx, job):
        current = tx.one("SELECT * FROM pf_job WHERE id=?" + tx.lock(), (job["id"],))
        if (
            not current
            or current["phase"] != "running"
            or current["lease"] != job["lease"]
            or current["expires_ms"] <= tx.now()
        ):
            raise Rejected("lost_lease")
        return current

    def renew(self, job):
        with self.db.tx() as tx:
            self._owned(tx, job)
            tx.execute(
                "UPDATE pf_job SET expires_ms=? WHERE id=?",
                (tx.now() + self.limits.lease_ms, job["id"]),
            )

    def write(self, job, unit: Unit):
        with self.db.tx() as tx:
            row = self._owned(tx, job)
            if (
                unit.number != row["written"] + 1
                or not unit.number <= unit.total <= MAX_UNITS
                or row["unit_count"] not in (0, unit.total)
                or len(unit.text) > MAX_TEXT
            ):
                raise Rejected("invalid_progress")
            tx.execute(
                "INSERT INTO pf_unit VALUES(?,?,?,?,?)",
                (job["id"], unit.number, unit.title, unit.text, unit.method),
            )
            now = tx.now()
            tx.execute(
                "UPDATE pf_job SET written=?,unit_count=?,expires_ms=?,updated_ms=? WHERE id=?",
                (unit.number, unit.total, now + self.limits.lease_ms, now, job["id"]),
            )

    def finish(self, job):
        with self.db.tx() as tx:
            row = self._owned(tx, job)
            if row["written"] == 0 or row["written"] != row["unit_count"]:
                raise Rejected("incomplete_result")
            tx.execute(
                """
                UPDATE pf_job SET phase='done',lease=NULL,expires_ms=NULL,updated_ms=? WHERE id=?
                """,
                (tx.now(), job["id"]),
            )
            _note(tx, job["id"], "published")

    def _abort(self, tx, job, reason, retryable):
        jid = job["id"]
        phase = "queued" if retryable and job["attempt"] < self.limits.max_attempts else "failed"
        now = tx.now()
        tx.execute("DELETE FROM pf_unit WHERE job_id=?", (jid,))
        tx.execute(
            """
            UPDATE pf_job SET phase=?,error_code=?,updated_ms=?,available_ms=?,written=0,unit_count=0,
             lease=NULL,expires_ms=NULL WHERE id=?
            """,
            (phase, reason, now, now + min(60, 2 ** job["attempt"]) * 1000, jid),
        )
        _note(tx, jid, reason)

    def fail(self, job, reason, retryable=False):
        with self.db.tx() as tx:
            self._abort(tx, self._owned(tx, job), reason, retryable)

    def reap(self):
        with self.db.tx() as tx:
            jobs = tx.many(
                """
                SELECT * FROM pf_job WHERE phase='running' AND expires_ms<=? ORDER BY expires_ms LIMIT 64
                """
                + tx.lock(skip=True),
                (tx.now(),),
            )
            for job in jobs:
                self._abort(tx, job, "lease_expired", True)
            return len(jobs)

    def cancel(self, tenant, jid):
        with self.db.tx() as tx:
            job = _get(tx, tenant, jid, True)
            if job["phase"] == "cancelled":
                return job
            if job["phase"] not in {"running", "queued"}:
                raise Rejected("terminal_job")
            tx.execute("DELETE FROM pf_unit WHERE job_id=?", (jid,))
            tx.execute(
                """
                UPDATE pf_job SET phase='cancelled',written=0,unit_count=0,error_code=NULL,
                    lease=NULL,expires_ms=NULL,updated_ms=? WHERE id=?
                """,
                (tx.now(), jid),
            )
            _note(tx, jid, "user_cancelled")
            return _get(tx, tenant, jid)

    def retry(self, tenant, jid):
        with self.db.tx() as tx:
            _tenant_lock(tx, tenant)
            job = _get(tx, tenant, jid, True)
            if job["phase"] not in {"failed", "cancelled"}:
                raise Rejected("not_retryable")
            self._admit(tx, tenant)
            now = tx.now()
            tx.execute(
                """
                UPDATE pf_job SET phase='queued',attempt=0,error_code=NULL,updated_ms=?,available_ms=? WHERE id=?
                """,
                (now, now, jid),
            )
            _note(tx, jid, "manual_retry")
            return _get(tx, tenant, jid)
