"""Read-only Gmail ingestion (gmail.readonly) for bank / UPI / card alert emails."""

from __future__ import annotations

import base64
import os
import re
from datetime import datetime, timezone

import httpx
from pydantic import BaseModel

from kharcha.ingest.pipeline import ingest_alert
from kharcha.llm import LLMProvider
from kharcha.models import RawAlert, Source
from kharcha.store import KharchaStore

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
DEFAULT_BANK_QUERY = (
    "from:(hdfcbank.net OR icicibank.com OR sbi.co.in OR axisbank.com OR kotak.com "
    "OR idfcfirstbank.com OR yesbank.in OR paytm.com OR phonepe.com) "
    "(debited OR credited OR spent OR UPI OR transaction)"
)


class GmailSyncResult(BaseModel):
    configured: bool
    fetched: int = 0
    created: int = 0
    deduped: int = 0
    ignored: int = 0
    message: str


def _resolve_access_token() -> str | None:
    direct = os.getenv("GMAIL_ACCESS_TOKEN", "").strip()
    if direct:
        return direct

    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("GOOGLE_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        return None

    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        return resp.json().get("access_token")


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
    max_results: int = 25,
    query: str = DEFAULT_BANK_QUERY,
    llm: LLMProvider | None = None,
) -> GmailSyncResult:
    """Fetch recent bank/UPI alert emails via gmail.readonly and run them through ingest_alert."""
    try:
        token = _resolve_access_token()
    except httpx.HTTPError as exc:
        return GmailSyncResult(
            configured=True,
            message=f"Gmail OAuth token refresh failed: {exc}",
        )

    if not token:
        return GmailSyncResult(
            configured=False,
            message=(
                "Gmail OAuth is not configured. Set GMAIL_ACCESS_TOKEN or "
                "(GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN) with scope "
                f"{GMAIL_READONLY_SCOPE}."
            ),
        )

    headers = {"Authorization": f"Bearer {token}"}
    base = "https://gmail.googleapis.com/gmail/v1/users/me"
    created = deduped = ignored = 0

    with httpx.Client(timeout=20.0, headers=headers) as client:
        list_resp = client.get(f"{base}/messages", params={"q": query, "maxResults": max_results})
        list_resp.raise_for_status()
        refs = list_resp.json().get("messages") or []

        for item in refs:
            msg_resp = client.get(f"{base}/messages/{item['id']}", params={"format": "full"})
            msg_resp.raise_for_status()
            msg = msg_resp.json()

            internal_ms = int(msg.get("internalDate", "0") or 0)
            received_at = (
                datetime.fromtimestamp(internal_ms / 1000, tz=timezone.utc).replace(tzinfo=None)
                if internal_ms
                else datetime.now()
            )
            body_text = _decode_body_text(msg.get("payload") or {}) or (msg.get("snippet") or "")
            if not body_text:
                ignored += 1
                continue

            outcome = ingest_alert(
                RawAlert(source=Source.GMAIL, raw_text=body_text, received_at=received_at),
                store,
                llm=llm,
            )
            if outcome.status == "created":
                created += 1
            elif outcome.status == "deduped":
                deduped += 1
            else:
                ignored += 1

    return GmailSyncResult(
        configured=True,
        fetched=len(refs),
        created=created,
        deduped=deduped,
        ignored=ignored,
        message=f"Synced {len(refs)} Gmail alert(s): {created} created, {deduped} deduped, {ignored} ignored.",
    )
