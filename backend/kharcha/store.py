"""SQLite persistence, cross-channel deduplication, and remembered merchant rules."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Iterator

from kharcha.categorize import bucket_for_category, normalize_merchant
from kharcha.models import (
    Bucket,
    Channel,
    Direction,
    ParsedTxn,
    RawAlert,
    Source,
    TransactionRecord,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = REPO_ROOT / "data" / "kharcha.db"
DEDUPE_WINDOW = timedelta(minutes=10)


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_path = os.getenv("KHARCHA_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


class KharchaStore:
    """Thread-safe SQLite store for transactions, dedupe logs, and user tag rules."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = resolve_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                    confidence REAL NOT NULL,
                    category TEXT NOT NULL,
                    bucket TEXT NOT NULL,
                    category_source TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_txn_ref ON transactions(ref);
                CREATE INDEX IF NOT EXISTS idx_txn_occurred ON transactions(occurred_at);
                CREATE INDEX IF NOT EXISTS idx_txn_category ON transactions(category);

                CREATE TABLE IF NOT EXISTS merchant_rules (
                    merchant_norm TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    bucket TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ingest_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    txn_id INTEGER,
                    received_at TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    FOREIGN KEY (txn_id) REFERENCES transactions(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_ingest_fingerprint ON ingest_logs(fingerprint);
                """
            )

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> TransactionRecord:
        sources = [Source(s) for s in json.loads(row["sources_json"])]
        return TransactionRecord(
            id=row["id"],
            amount=Decimal(row["amount"]),
            direction=Direction(row["direction"]),
            channel=Channel(row["channel"]),
            merchant=row["merchant"],
            merchant_norm=row["merchant_norm"],
            account_last4=row["account_last4"],
            ref=row["ref"],
            occurred_at=datetime.fromisoformat(row["occurred_at"]),
            received_at=datetime.fromisoformat(row["received_at"]),
            sources=sources,
            parser=row["parser"],
            confidence=float(row["confidence"]),
            category=row["category"],
            bucket=Bucket(row["bucket"]),
            category_source=row["category_source"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    @staticmethod
    def _fingerprint(raw: RawAlert) -> str:
        payload = f"{raw.source.value}|{raw.received_at.isoformat()}|{' '.join(raw.raw_text.split())}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    def get_user_rules(self) -> dict[str, tuple[str, Bucket]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT merchant_norm, category, bucket FROM merchant_rules").fetchall()
        return {row["merchant_norm"]: (row["category"], Bucket(row["bucket"])) for row in rows}

    def save_user_rule(self, merchant: str, category: str) -> None:
        norm = normalize_merchant(merchant)
        if not norm:
            return
        bucket = bucket_for_category(category)
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO merchant_rules (merchant_norm, category, bucket, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(merchant_norm) DO UPDATE SET
                    category = excluded.category,
                    bucket = excluded.bucket,
                    updated_at = excluded.updated_at
                """,
                (norm, category, bucket.value, now),
            )

    def _find_duplicate(
        self,
        conn: sqlite3.Connection,
        parsed: ParsedTxn,
        raw: RawAlert,
    ) -> sqlite3.Row | None:
        amt_val = parsed.amount
        dir_val = parsed.direction.value

        # 1. Exact ref + amount + direction match
        if parsed.ref:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE ref = ? AND direction = ?",
                (parsed.ref, dir_val),
            ).fetchall()
            for row in rows:
                if Decimal(row["amount"]) == amt_val:
                    return row

        # 2. Same amount + direction within +-10 minutes
        anchor = parsed.occurred_at or raw.received_at
        candidates = conn.execute(
            "SELECT * FROM transactions WHERE direction = ?",
            (dir_val,),
        ).fetchall()
        new_norm = normalize_merchant(parsed.merchant)

        for row in candidates:
            if Decimal(row["amount"]) != amt_val:
                continue
            existing_occurred = datetime.fromisoformat(row["occurred_at"])
            existing_received = datetime.fromisoformat(row["received_at"])
            # Compare occurred_at if both have non-midnight timestamps or match exactly;
            # also check received_at proximity for SMS + Gmail arriving together.
            delta_occurred = abs((anchor - existing_occurred).total_seconds())
            delta_received = abs((raw.received_at - existing_received).total_seconds())
            within_window = delta_occurred <= DEDUPE_WINDOW.total_seconds() or (
                delta_received <= DEDUPE_WINDOW.total_seconds()
                and existing_occurred.date() == anchor.date()
            )
            if not within_window:
                continue

            # Guard against merging genuinely distinct merchants at the exact same minute
            existing_norm = row["merchant_norm"] or ""
            if new_norm and existing_norm and new_norm != existing_norm:
                # Allow VPA vs plain merchant match if handle contains merchant or vice versa
                plain_new = new_norm.replace("VPA:", "")
                plain_old = existing_norm.replace("VPA:", "")
                if plain_new not in plain_old and plain_old not in plain_new:
                    continue

            return row

        return None

    def save_transaction(
        self,
        parsed: ParsedTxn,
        raw: RawAlert,
        category: str,
        bucket: Bucket,
        category_source: str,
    ) -> tuple[TransactionRecord, bool]:
        """Insert or dedupe a parsed transaction. Returns (record, was_deduped)."""
        occurred_at = (parsed.occurred_at or raw.received_at).replace(tzinfo=None)
        received_at = raw.received_at.replace(tzinfo=None)
        norm = normalize_merchant(parsed.merchant)
        fp = self._fingerprint(raw)

        with self._conn() as conn:
            dup = self._find_duplicate(conn, parsed, raw)
            if dup is not None:
                sources = json.loads(dup["sources_json"])
                if raw.source.value not in sources:
                    sources.append(raw.source.value)

                merged_ref = dup["ref"] or parsed.ref
                merged_acct = dup["account_last4"] or parsed.account_last4
                merged_merchant = dup["merchant"] or parsed.merchant
                # Prefer non-VPA merchant label when both exist
                if dup["merchant"] and "@" in dup["merchant"] and parsed.merchant and "@" not in parsed.merchant:
                    merged_merchant = parsed.merchant
                merged_norm = normalize_merchant(merged_merchant)

                conn.execute(
                    """
                    UPDATE transactions
                    SET sources_json = ?, ref = ?, account_last4 = ?, merchant = ?, merchant_norm = ?
                    WHERE id = ?
                    """,
                    (
                        json.dumps(sources),
                        merged_ref,
                        merged_acct,
                        merged_merchant,
                        merged_norm,
                        dup["id"],
                    ),
                )
                conn.execute(
                    "INSERT INTO ingest_logs (source, status, txn_id, received_at, fingerprint) VALUES (?, ?, ?, ?, ?)",
                    (raw.source.value, "deduped", dup["id"], received_at.isoformat(timespec="seconds"), fp),
                )
                updated = conn.execute("SELECT * FROM transactions WHERE id = ?", (dup["id"],)).fetchone()
                return self._row_to_record(updated), True

            now_str = datetime.now().isoformat(timespec="seconds")
            cur = conn.execute(
                """
                INSERT INTO transactions (
                    amount, direction, channel, merchant, merchant_norm, account_last4, ref,
                    occurred_at, received_at, sources_json, parser, confidence,
                    category, bucket, category_source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(parsed.amount),
                    parsed.direction.value,
                    parsed.channel.value,
                    parsed.merchant,
                    norm,
                    parsed.account_last4,
                    parsed.ref,
                    occurred_at.isoformat(timespec="seconds"),
                    received_at.isoformat(timespec="seconds"),
                    json.dumps([raw.source.value]),
                    parsed.parser,
                    parsed.confidence,
                    category,
                    bucket.value,
                    category_source,
                    now_str,
                ),
            )
            txn_id = cur.lastrowid
            conn.execute(
                "INSERT INTO ingest_logs (source, status, txn_id, received_at, fingerprint) VALUES (?, ?, ?, ?, ?)",
                (raw.source.value, "created", txn_id, received_at.isoformat(timespec="seconds"), fp),
            )
            created = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
            return self._row_to_record(created), False

    def log_ignored(self, raw: RawAlert) -> None:
        fp = self._fingerprint(raw)
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO ingest_logs (source, status, txn_id, received_at, fingerprint) VALUES (?, ?, NULL, ?, ?)",
                (raw.source.value, "ignored", raw.received_at.replace(tzinfo=None).isoformat(timespec="seconds"), fp),
            )

    def list_transactions(
        self,
        *,
        month: str | None = None,
        category: str | None = None,
        bucket: str | None = None,
        direction: str | None = None,
        q: str | None = None,
        limit: int = 500,
    ) -> list[TransactionRecord]:
        clauses: list[str] = []
        params: list[object] = []

        if month and month.lower() != "all":
            clauses.append("substr(occurred_at, 1, 7) = ?")
            params.append(month)
        if category:
            clauses.append("category = ?")
            params.append(category)
        if bucket:
            clauses.append("bucket = ?")
            params.append(bucket)
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        if q:
            clauses.append("(UPPER(COALESCE(merchant, '')) LIKE ? OR UPPER(category) LIKE ? OR COALESCE(ref, '') LIKE ?)")
            like = f"%{q.strip().upper()}%"
            params.extend([like, like, like])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM transactions {where} ORDER BY occurred_at DESC, id DESC LIMIT ?"
        params.append(limit)

        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_record(r) for r in rows]

    def update_transaction_category(
        self,
        txn_id: int,
        category: str,
        *,
        remember_merchant: bool = True,
    ) -> TransactionRecord | None:
        bucket = bucket_for_category(category)
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE transactions SET category = ?, bucket = ?, category_source = 'user' WHERE id = ?",
                (category, bucket.value, txn_id),
            )
            merchant = row["merchant"]
            if remember_merchant and merchant:
                norm = normalize_merchant(merchant)
                if norm:
                    now = datetime.now().isoformat(timespec="seconds")
                    conn.execute(
                        """
                        INSERT INTO merchant_rules (merchant_norm, category, bucket, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(merchant_norm) DO UPDATE SET
                            category = excluded.category,
                            bucket = excluded.bucket,
                            updated_at = excluded.updated_at
                        """,
                        (norm, category, bucket.value, now),
                    )
            updated = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        return self._row_to_record(updated)

    def available_months(self) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT substr(occurred_at, 1, 7) AS m FROM transactions ORDER BY m DESC"
            ).fetchall()
        return [r["m"] for r in rows if r["m"]]

    def count_transactions(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()
        return int(row["c"]) if row else 0

    def ingest_stats(self) -> dict[str, int]:
        with self._conn() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS c FROM ingest_logs GROUP BY status").fetchall()
        stats = {"created": 0, "deduped": 0, "ignored": 0}
        for r in rows:
            stats[r["status"]] = int(r["c"])
        return stats
