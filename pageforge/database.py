"""Small SQL adapter. PostgreSQL for shared workers, WAL for single-host preview."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Transaction:
    def __init__(self, conn, pg):
        self.conn = conn
        self.pg = pg

    def execute(self, script, params=()):
        return self.conn.execute(script.replace("?", "%s") if self.pg else script, params)

    def one(self, script, params=()):
        row = self.execute(script, params).fetchone()
        return dict(row) if row is not None else None

    def many(self, script, params=()):
        return [dict(row) for row in self.execute(script, params).fetchall()]

    def now(self):
        return self.one(
            "SELECT floor(extract(epoch from clock_timestamp())*1000)::bigint AS t"
            if self.pg
            else "SELECT CAST((julianday('now') - 2440587.5)*86400000 AS INTEGER) AS t"
        )["t"]

    def lock(self, skip=False):
        return (" FOR UPDATE SKIP LOCKED" if skip else " FOR UPDATE") if self.pg else ""


class Database:
    def __init__(self, dsn: str, root: Path):
        self.pg = bool(dsn)
        self.path = root / "state.db"
        self.pool = None
        root.mkdir(parents=True, exist_ok=True)
        if self.pg:
            if not dsn.startswith(("postgresql://", "postgres://")):
                raise ValueError("DATABASE_URL must use PostgreSQL")
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            self.pool = ConnectionPool(
                dsn,
                min_size=1,
                max_size=10,
                timeout=8,
                open=False,
                kwargs=dict(
                    row_factory=dict_row,
                    connect_timeout=5,
                    options="-c statement_timeout=15000 -c lock_timeout=6000",
                ),
            )
            self.pool.open(wait=True, timeout=15)
        else:
            db = self.sqlite()
            try:
                db.execute("PRAGMA journal_mode=WAL")
            finally:
                db.close()
        self.migrate()

    def sqlite(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def tx(self, write=True):
        if self.pool:
            with self.pool.connection() as conn, conn.transaction():
                yield Transaction(conn, True)
        else:
            db = self.sqlite()
            try:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield Transaction(db, False)
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    def migrate(self):
        with self.tx() as tx:
            if tx.pg:
                tx.execute("SELECT pg_advisory_xact_lock(337111)")
            tx.execute(
                "CREATE TABLE IF NOT EXISTS pf_schema (version TEXT PRIMARY KEY,installed_ms BIGINT NOT NULL)"
            )
            for path in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
                if tx.one("SELECT version FROM pf_schema WHERE version=?", (path.name,)):
                    continue
                # Migrations are plain DDL with no embedded semicolons.
                for statement in path.read_text("utf8").split(";"):
                    if statement.strip():
                        tx.execute(statement)
                tx.execute("INSERT INTO pf_schema VALUES(?,?)", (path.name, tx.now()))

    def close(self):
        if self.pool:
            self.pool.close()
