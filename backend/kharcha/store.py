"""Per-user persistence, cross-channel deduplication, and remembered merchant rules.

Every query is scoped by ``self.user_id``; a store instance can only ever see one user's rows.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

from pydantic import BaseModel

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

from kharcha.db import Conn, Database, get_database

LOCAL_USER_ID = "local"
DEDUPE_WINDOW = timedelta(minutes=10)


class KharchaStore:
    """User-scoped store for transactions, dedupe logs, tag rules, and notifications."""

    def __init__(
        self,
        db: Database | str | Path | None = None,
        *,
        user_id: str = LOCAL_USER_ID,
    ) -> None:
        self.db = db if isinstance(db, Database) else get_database(db)
        self.user_id = user_id

    def for_user(self, user_id: str) -> "KharchaStore":
        return KharchaStore(self.db, user_id=user_id)

    @contextmanager
    def _conn(self) -> Iterator[Conn]:
        with self.db.connect() as conn:
            yield conn

    @staticmethod
    def _row_to_record(row: Any) -> TransactionRecord:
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
            rows = conn.execute(
                "SELECT merchant_norm, category, bucket FROM merchant_rules WHERE user_id = ?", (self.user_id,)
            ).fetchall()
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
                INSERT INTO merchant_rules (user_id, merchant_norm, category, bucket, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, merchant_norm) DO UPDATE SET
                    category = excluded.category,
                    bucket = excluded.bucket,
                    updated_at = excluded.updated_at
                """,
                (self.user_id, norm, category, bucket.value, now),
            )

    def _find_duplicate(
        self,
        conn: Conn,
        parsed: ParsedTxn,
        raw: RawAlert,
    ) -> Any | None:
        amt_val = parsed.amount
        dir_val = parsed.direction.value

        # 1. Exact ref + amount + direction match
        if parsed.ref:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE user_id = ? AND ref = ? AND direction = ?",
                (self.user_id, parsed.ref, dir_val),
            ).fetchall()
            for row in rows:
                if Decimal(row["amount"]) == amt_val:
                    return row

        # 2. Same amount + direction within +-10 minutes
        anchor = parsed.occurred_at or raw.received_at
        lo = (anchor - timedelta(days=1)).replace(tzinfo=None).isoformat(timespec="seconds")
        hi = (anchor + timedelta(days=1)).replace(tzinfo=None).isoformat(timespec="seconds")
        candidates = conn.execute(
            "SELECT * FROM transactions WHERE user_id = ? AND direction = ? AND occurred_at BETWEEN ? AND ?",
            (self.user_id, dir_val, lo, hi),
        ).fetchall()
        new_norm = normalize_merchant(parsed.merchant)

        for row in candidates:
            if Decimal(row["amount"]) != amt_val:
                continue
            existing_occurred = datetime.fromisoformat(row["occurred_at"])
            existing_received = datetime.fromisoformat(row["received_at"])
            # Compare occurred_at if both have non-midnight timestamps or match exactly;
            # also check received_at proximity for SMS + Gmail arriving together.
            delta_occurred = abs((anchor.replace(tzinfo=None) - existing_occurred).total_seconds())
            delta_received = abs((raw.received_at.replace(tzinfo=None) - existing_received).total_seconds())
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
                    WHERE id = ? AND user_id = ?
                    """,
                    (
                        json.dumps(sources),
                        merged_ref,
                        merged_acct,
                        merged_merchant,
                        merged_norm,
                        dup["id"],
                        self.user_id,
                    ),
                )
                conn.execute(
                    "INSERT INTO ingest_logs (user_id, source, status, txn_id, received_at, fingerprint) VALUES (?, ?, ?, ?, ?, ?)",
                    (self.user_id, raw.source.value, "deduped", dup["id"], received_at.isoformat(timespec="seconds"), fp),
                )
                updated = conn.execute("SELECT * FROM transactions WHERE id = ?", (dup["id"],)).fetchone()
                return self._row_to_record(updated), True

            now_str = datetime.now().isoformat(timespec="seconds")
            cur = conn.execute(
                """
                INSERT INTO transactions (
                    user_id, amount, direction, channel, merchant, merchant_norm, account_last4, ref,
                    occurred_at, received_at, sources_json, parser, confidence,
                    category, bucket, category_source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    self.user_id,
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
            txn_id = cur.fetchone()["id"]
            conn.execute(
                "INSERT INTO ingest_logs (user_id, source, status, txn_id, received_at, fingerprint) VALUES (?, ?, ?, ?, ?, ?)",
                (self.user_id, raw.source.value, "created", txn_id, received_at.isoformat(timespec="seconds"), fp),
            )
            created = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
            return self._row_to_record(created), False

    def log_ignored(self, raw: RawAlert) -> None:
        fp = self._fingerprint(raw)
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO ingest_logs (user_id, source, status, txn_id, received_at, fingerprint) VALUES (?, ?, ?, NULL, ?, ?)",
                (self.user_id, raw.source.value, "ignored", raw.received_at.replace(tzinfo=None).isoformat(timespec="seconds"), fp),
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
        clauses: list[str] = ["user_id = ?"]
        params: list[object] = [self.user_id]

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

        where = f"WHERE {' AND '.join(clauses)}"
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
            row = conn.execute(
                "SELECT * FROM transactions WHERE id = ? AND user_id = ?", (txn_id, self.user_id)
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE transactions SET category = ?, bucket = ?, category_source = 'user' WHERE id = ? AND user_id = ?",
                (category, bucket.value, txn_id, self.user_id),
            )
            merchant = row["merchant"]
            if remember_merchant and merchant:
                norm = normalize_merchant(merchant)
                if norm:
                    now = datetime.now().isoformat(timespec="seconds")
                    conn.execute(
                        """
                        INSERT INTO merchant_rules (user_id, merchant_norm, category, bucket, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(user_id, merchant_norm) DO UPDATE SET
                            category = excluded.category,
                            bucket = excluded.bucket,
                            updated_at = excluded.updated_at
                        """,
                        (self.user_id, norm, category, bucket.value, now),
                    )
            updated = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        return self._row_to_record(updated)

    def available_months(self) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT substr(occurred_at, 1, 7) AS m FROM transactions WHERE user_id = ? ORDER BY m DESC",
                (self.user_id,),
            ).fetchall()
        return [r["m"] for r in rows if r["m"]]

    def count_transactions(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM transactions WHERE user_id = ?", (self.user_id,)).fetchone()
        return int(row["c"]) if row else 0

    def ingest_stats(self) -> dict[str, int]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM ingest_logs WHERE user_id = ? GROUP BY status", (self.user_id,)
            ).fetchall()
        stats = {"created": 0, "deduped": 0, "ignored": 0}
        for r in rows:
            stats[r["status"]] = int(r["c"])
        return stats

    # ------------------------------------------------------------------ gmail dedupe
    def filter_unseen_gmail(self, message_ids: list[str]) -> list[str]:
        if not message_ids:
            return []
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT message_id FROM gmail_seen WHERE user_id = ? AND message_id IN ({','.join('?' * len(message_ids))})",
                (self.user_id, *message_ids),
            ).fetchall()
        seen = {r["message_id"] for r in rows}
        return [m for m in message_ids if m not in seen]

    def mark_gmail_seen(self, message_id: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO gmail_seen (user_id, message_id, seen_at) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id, message_id) DO NOTHING",
                (self.user_id, message_id, now),
            )

    # ------------------------------------------------------------------ notifications
    def add_notification(self, *, key: str, title: str, body: str, severity: str, source: str) -> Notification | None:
        """Insert a notification unless one with the same dedupe key already exists."""
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn() as conn:
            row = conn.execute(
                "INSERT INTO notifications (user_id, dedupe_key, title, body, severity, source, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, dedupe_key) DO NOTHING RETURNING *",
                (self.user_id, key[:200], title[:200], body[:1000], severity, source, now),
            ).fetchone()
        return _row_to_notification(row) if row else None

    def has_notification(self, key: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 AS x FROM notifications WHERE user_id = ? AND dedupe_key = ?", (self.user_id, key[:200])
            ).fetchone()
        return row is not None

    def list_notifications(self, *, limit: int = 30) -> list[Notification]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
                (self.user_id, limit),
            ).fetchall()
        return [_row_to_notification(r) for r in rows]

    def mark_notifications_read(self, notification_id: int | None = None) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn() as conn:
            if notification_id is None:
                conn.execute(
                    "UPDATE notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL", (now, self.user_id)
                )
            else:
                conn.execute(
                    "UPDATE notifications SET read_at = ? WHERE user_id = ? AND id = ?",
                    (now, self.user_id, notification_id),
                )

    # ------------------------------------------------------------------ account
    def delete_all_data(self) -> None:
        with self._conn() as conn:
            for table in ("transactions", "merchant_rules", "ingest_logs", "gmail_seen", "notifications"):
                conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (self.user_id,))


class Notification(BaseModel):
    id: int
    title: str
    body: str
    severity: str
    source: str
    created_at: datetime
    read: bool


def _row_to_notification(row: Any) -> Notification:
    return Notification(
        id=row["id"],
        title=row["title"],
        body=row["body"],
        severity=row["severity"],
        source=row["source"],
        created_at=datetime.fromisoformat(row["created_at"]),
        read=row["read_at"] is not None,
    )


class User(BaseModel):
    id: str
    email: str | None = None
    name: str | None = None
    is_guest: bool = False
    gmail_connected: bool = False
    gmail_email: str | None = None
    gmail_last_sync_at: datetime | None = None
    sms_token: str
    created_at: datetime


def _row_to_user(row: Any) -> User:
    return User(
        id=row["id"],
        email=row["email"],
        name=row["name"],
        is_guest=bool(row["is_guest"]),
        gmail_connected=bool(row["gmail_refresh_token_enc"]),
        gmail_email=row["gmail_email"],
        gmail_last_sync_at=datetime.fromisoformat(row["gmail_last_sync_at"]) if row["gmail_last_sync_at"] else None,
        sms_token=row["sms_token"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


class UserStore:
    """Accounts: Google sign-in, guest accounts, encrypted Gmail tokens, SMS forwarding tokens."""

    def __init__(self, db: Database | str | Path | None = None) -> None:
        self.db = db if isinstance(db, Database) else get_database(db)

    def _one(self, sql: str, params: tuple) -> User | None:
        with self.db.connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return _row_to_user(row) if row else None

    def get(self, user_id: str) -> User | None:
        return self._one("SELECT * FROM users WHERE id = ?", (user_id,))

    def get_by_sms_token(self, token: str) -> User | None:
        return self._one("SELECT * FROM users WHERE sms_token = ?", (token,))

    def create(self, *, email: str | None = None, name: str | None = None, google_sub: str | None = None,
               is_guest: bool = False) -> User:
        user_id = secrets.token_hex(12)
        now = datetime.now().isoformat(timespec="seconds")
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO users (id, email, name, google_sub, is_guest, sms_token, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, email, name, google_sub, int(is_guest), secrets.token_urlsafe(18), now),
            )
        user = self.get(user_id)
        assert user is not None
        return user

    def upsert_google_user(self, *, google_sub: str, email: str, name: str | None) -> User:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM users WHERE google_sub = ? OR email = ? ORDER BY google_sub IS NULL LIMIT 1",
                (google_sub, email),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE users SET google_sub = ?, email = ?, name = COALESCE(?, name), is_guest = 0 WHERE id = ?",
                    (google_sub, email, name, row["id"]),
                )
                user_id = row["id"]
            else:
                user_id = None
        if user_id is None:
            return self.create(email=email, name=name, google_sub=google_sub)
        user = self.get(user_id)
        assert user is not None
        return user

    def set_gmail(self, user_id: str, *, refresh_token_enc: str | None, gmail_email: str | None) -> None:
        now = datetime.now().isoformat(timespec="seconds") if refresh_token_enc else None
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE users SET gmail_refresh_token_enc = ?, gmail_email = ?, gmail_connected_at = ? WHERE id = ?",
                (refresh_token_enc, gmail_email, now, user_id),
            )

    def get_gmail_token_enc(self, user_id: str) -> str | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT gmail_refresh_token_enc FROM users WHERE id = ?", (user_id,)).fetchone()
        return row["gmail_refresh_token_enc"] if row else None

    def touch_gmail_sync(self, user_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE users SET gmail_last_sync_at = ? WHERE id = ?",
                (datetime.now().isoformat(timespec="seconds"), user_id),
            )

    def rotate_sms_token(self, user_id: str) -> User | None:
        with self.db.connect() as conn:
            conn.execute("UPDATE users SET sms_token = ? WHERE id = ?", (secrets.token_urlsafe(18), user_id))
        return self.get(user_id)

    def gmail_user_ids(self) -> list[str]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT id FROM users WHERE gmail_refresh_token_enc IS NOT NULL").fetchall()
        return [r["id"] for r in rows]

    def all_user_ids(self) -> list[str]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT id FROM users").fetchall()
        return [r["id"] for r in rows]

    def delete(self, user_id: str) -> None:
        KharchaStore(self.db, user_id=user_id).delete_all_data()
        with self.db.connect() as conn:
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
