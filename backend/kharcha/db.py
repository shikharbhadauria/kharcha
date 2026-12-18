"""Tiny database layer: SQLite for local dev/tests, Postgres (DATABASE_URL) in production.

Callers write SQL with ``?`` placeholders and read rows by column name; this module
translates placeholders for Postgres and owns schema creation/migration.
"""

from __future__ import annotations

import atexit
import os
import sqlite3
import threading
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = REPO_ROOT / "data" / "kharcha.db"


def _is_pg_url(value: str) -> bool:
    return value.startswith(("postgres://", "postgresql://"))


def resolve_db_target(target: str | Path | None = None) -> str:
    """Pick the DB: explicit arg > DATABASE_URL > KHARCHA_DB_PATH > data/kharcha.db."""
    if target is not None:
        return str(target)
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        return url
    path = os.getenv("KHARCHA_DB_PATH", "").strip()
    return path or str(DEFAULT_DB_PATH)


class Conn:
    """Uniform wrapper over a sqlite3 / psycopg connection."""

    def __init__(self, raw: Any, is_pg: bool) -> None:
        self._raw = raw
        self.is_pg = is_pg

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        if self.is_pg:
            sql = sql.replace("?", "%s")
        return self._raw.execute(sql, tuple(params))

    def executescript(self, script: str) -> None:
        for stmt in (s.strip() for s in script.split(";")):
            if stmt:
                self.execute(stmt)


def _schema(is_pg: bool) -> str:
    pk = "BIGSERIAL PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    real = "DOUBLE PRECISION" if is_pg else "REAL"
    return f"""
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        email TEXT UNIQUE,
        name TEXT,
        google_sub TEXT UNIQUE,
        is_guest INTEGER NOT NULL DEFAULT 0,
        gmail_refresh_token_enc TEXT,
        gmail_email TEXT,
        gmail_connected_at TEXT,
        gmail_last_sync_at TEXT,
        sms_token TEXT UNIQUE NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS transactions (
        id {pk},
        user_id TEXT NOT NULL DEFAULT 'local',
        amount TEXT NOT NULL,
        direction TEXT NOT NULL,
        channel TEXT NOT NULL,
        merchant TEXT,
        merchant_norm TEXT NOT NULL DEFAULT '',
        account_last4 TEXT,
        ref TEXT,
        occurred_at TEXT NOT NULL,
        received_at TEXT NOT NULL,
        sources_json TEXT NOT NULL,
        parser TEXT NOT NULL,
        confidence {real} NOT NULL,
        category TEXT NOT NULL,
        bucket TEXT NOT NULL,
        category_source TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_txn_user_occurred ON transactions(user_id, occurred_at);
    CREATE INDEX IF NOT EXISTS idx_txn_user_ref ON transactions(user_id, ref);

    CREATE TABLE IF NOT EXISTS merchant_rules (
        user_id TEXT NOT NULL DEFAULT 'local',
        merchant_norm TEXT NOT NULL,
        category TEXT NOT NULL,
        bucket TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, merchant_norm)
    );

    CREATE TABLE IF NOT EXISTS ingest_logs (
        id {pk},
        user_id TEXT NOT NULL DEFAULT 'local',
        source TEXT NOT NULL,
        status TEXT NOT NULL,
        txn_id BIGINT,
        received_at TEXT NOT NULL,
        fingerprint TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_ingest_user ON ingest_logs(user_id);

    CREATE TABLE IF NOT EXISTS gmail_seen (
        user_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        seen_at TEXT NOT NULL,
        PRIMARY KEY (user_id, message_id)
    );

    CREATE TABLE IF NOT EXISTS notifications (
        id {pk},
        user_id TEXT NOT NULL,
        dedupe_key TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        severity TEXT NOT NULL,
        source TEXT NOT NULL,
        created_at TEXT NOT NULL,
        read_at TEXT,
        UNIQUE (user_id, dedupe_key)
    );
    """


def _migrate_legacy_sqlite(conn: Conn) -> None:
    """Upgrade a pre-multi-user SQLite file in place (adds user_id, re-keys merchant_rules)."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
    if cols and "user_id" not in cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN user_id TEXT NOT NULL DEFAULT 'local'")
    log_cols = {r["name"] for r in conn.execute("PRAGMA table_info(ingest_logs)").fetchall()}
    if log_cols and "user_id" not in log_cols:
        conn.execute("ALTER TABLE ingest_logs ADD COLUMN user_id TEXT NOT NULL DEFAULT 'local'")
    rule_cols = {r["name"] for r in conn.execute("PRAGMA table_info(merchant_rules)").fetchall()}
    if rule_cols and "user_id" not in rule_cols:
        conn.execute("ALTER TABLE merchant_rules RENAME TO merchant_rules_legacy")


class Database:
    """Connection factory + schema owner. One instance per DB target (see get_database)."""

    def __init__(self, target: str | Path | None = None) -> None:
        self.target = resolve_db_target(target)
        self.is_pg = _is_pg_url(self.target)
        self._pool: Any = None
        self._lock = threading.Lock()
        if self.is_pg:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            url = self.target.replace("postgres://", "postgresql://", 1)
            self._pool = ConnectionPool(
                url,
                min_size=1,
                max_size=int(os.getenv("KHARCHA_DB_POOL_SIZE", "5")),
                # Serverless Postgres (Neon) drops idle connections when it scales to
                # zero; test each connection before handing it out and recycle idle ones.
                check=ConnectionPool.check_connection,
                max_idle=120,
                kwargs={"row_factory": dict_row, "autocommit": False},
                open=True,
            )
        else:
            Path(self.target).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[Conn]:
        if self.is_pg:
            with self._pool.connection() as raw:  # commits on success, rolls back on error
                yield Conn(raw, True)
            return
        raw = sqlite3.connect(self.target, timeout=15.0)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA journal_mode=WAL;")
        raw.execute("PRAGMA foreign_keys=ON;")
        try:
            yield Conn(raw, False)
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        finally:
            raw.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            if not self.is_pg:
                _migrate_legacy_sqlite(conn)
            conn.executescript(_schema(self.is_pg))
            if not self.is_pg:
                legacy = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='merchant_rules_legacy'"
                ).fetchone()
                if legacy:
                    conn.execute(
                        "INSERT OR IGNORE INTO merchant_rules (user_id, merchant_norm, category, bucket, updated_at) "
                        "SELECT 'local', merchant_norm, category, bucket, updated_at FROM merchant_rules_legacy"
                    )
                    conn.execute("DROP TABLE merchant_rules_legacy")

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()


@lru_cache(maxsize=8)
def _cached_database(target: str) -> Database:
    db = Database(target)
    atexit.register(db.close)
    return db


def get_database(target: str | Path | None = None) -> Database:
    """Shared Database per target so schema init and the Postgres pool happen once."""
    return _cached_database(resolve_db_target(target))
