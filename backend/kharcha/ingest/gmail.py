"""Read-only Gmail ingestion (gmail.readonly) for bank / UPI / card alert emails."""

from __future__ import annotations

import base64
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel

from kharcha.ingest.pipeline import ingest_alert
from kharcha.llm import LLMProvider
from kharcha.models import RawAlert, Source
from kharcha.store import KharchaStore

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_BANK_QUERY = (
    "from:(hdfcbank.net OR icicibank.com OR sbi.co.in OR axisbank.com OR kotak.com "
    "OR idfcfirstbank.com OR yesbank.in OR paytm.com OR phonepe.com) "
    "(debited OR credited OR spent OR UPI OR transaction) newer_than:90d"
)


class GmailSyncResult(BaseModel):
    configured: bool
    fetched: int = 0
    created: int = 0
    deduped: int = 0
    ignored: int = 0
    message: str


def _decode_body_text(payload: dict) -> str:
    """Extract compact plain text from a Gmail message payload without persisting raw HTML."""
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        raw = base64.urlsafe_b64decode(payload["body"]["data"] + "==").decode("utf-8", errors="replace")
        return re.sub(r"\s+", " ", raw).strip()[:1000]

    for part in payload.get("parts") or []:
        text = _decode_body_text(part)
        if text:
            return text

    if payload.get("body", {}).get("data"):
        raw = base64.urlsafe_b64decode(payload["body"]["data"] + "==").decode("utf-8", errors="replace")
        stripped = re.sub(r"<[^>]+>", " ", raw)
        return re.sub(r"\s+", " ", stripped).strip()[:1000]
    return ""


def sync_gmail_alerts(
    store: KharchaStore,
    *,
    access_token: str | None,
    max_results: int = 50,
    query: str = DEFAULT_BANK_QUERY,
    llm: LLMProvider | None = None,
) -> GmailSyncResult:
    """Fetch recent bank/UPI alert emails for one user and run unseen ones through ingest_alert.

    Only the parsed fields are stored; message ids are remembered so re-syncs are cheap.
    """
    if not access_token:
        return GmailSyncResult(configured=False, message="Gmail is not connected for this account.")

    base = "https://gmail.googleapis.com/gmail/v1/users/me"
    created = deduped = ignored = 0

    with httpx.Client(timeout=20.0, headers={"Authorization": f"Bearer {access_token}"}) as client:
        list_resp = client.get(f"{base}/messages", params={"q": query, "maxResults": max_results})
        list_resp.raise_for_status()
        refs = list_resp.json().get("messages") or []
        new_ids = store.filter_unseen_gmail([r["id"] for r in refs])

        for msg_id in new_ids:
            msg_resp = client.get(f"{base}/messages/{msg_id}", params={"format": "full"})
            msg_resp.raise_for_status()
            msg = msg_resp.json()

            internal_ms = int(msg.get("internalDate", "0") or 0)
            received_at = (
                datetime.fromtimestamp(internal_ms / 1000, tz=timezone.utc).astimezone(IST).replace(tzinfo=None)
                if internal_ms
                else datetime.now()
            )
            body_text = _decode_body_text(msg.get("payload") or {}) or (msg.get("snippet") or "")
            if body_text:
                outcome = ingest_alert(
                    RawAlert(source=Source.GMAIL, raw_text=body_text, received_at=received_at),
                    store,
                    llm=llm,
                )
                status = outcome.status
            else:
                status = "ignored"
            store.mark_gmail_seen(msg_id)
            if status == "created":
                created += 1
            elif status == "deduped":
                deduped += 1
            else:
                ignored += 1

    return GmailSyncResult(
        configured=True,
        fetched=len(new_ids),
        created=created,
        deduped=deduped,
        ignored=ignored,
        message=(
            f"Checked {len(refs)} bank email(s), {len(new_ids)} new: "
            f"{created} added, {deduped} merged, {ignored} skipped."
        ),
    )
