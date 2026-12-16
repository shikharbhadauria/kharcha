"""LLM fallback parser for bank/UPI/card alerts that regex could not confidently extract."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal

from dateutil import parser as dateparser
from pydantic import BaseModel, Field

from kharcha.ingest.parser import _NOT_A_TXN, parse_alert
from kharcha.llm import LLMProvider, get_llm_provider
from kharcha.models import Channel, Direction, ParsedTxn

_MONEY_SIGNAL = re.compile(
    r"(?:(?:Rs\.?|INR|₹)\s*[\d,]+|[\d,]+(?:\.\d{1,2})?\s*(?:INR|rupees|rs\b))",
    re.I,
)

_SYSTEM_PROMPT = (
    "You extract Indian bank, UPI, and card transaction alerts into structured JSON. "
    "Set is_transaction=false for OTPs, upcoming e-mandate reminders, bill-due notices, "
    "UPI collect requests, failed/declined transactions, or promotional messages. "
    "Never guess or invent an amount that is not explicitly present in the alert."
)


class LLMAlertExtraction(BaseModel):
    """Strict schema returned by the fast LLM fallback parser."""

    is_transaction: bool
    amount: Decimal | None = Field(default=None, gt=0)
    direction: Direction | None = None
    channel: Channel = Channel.OTHER
    merchant: str | None = None
    account_last4: str | None = Field(default=None, pattern=r"^\d{3,4}$")
    ref: str | None = None
    occurred_at: str | None = Field(
        default=None,
        description="ISO 8601 timestamp/date extracted from the alert text, or null if absent.",
    )
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)


def has_money_signal(text: str) -> bool:
    """True when the text contains a monetary amount worth passing to the LLM fallback."""
    return bool(_MONEY_SIGNAL.search(text))


def _parse_iso_dt(raw: str | None, now: datetime | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = dateparser.parse(raw, fuzzy=False)
    except (ValueError, OverflowError):
        return None
    dt = dt.replace(tzinfo=None)
    if now and dt > now.replace(tzinfo=None):
        return None
    return dt


def llm_parse_alert(
    text: str,
    now: datetime | None = None,
    llm: LLMProvider | None = None,
) -> ParsedTxn | None:
    """Invoke the fast LLM fallback when text looks like a transaction alert with an amount."""
    cleaned = " ".join(text.split())
    if not cleaned or _NOT_A_TXN.search(cleaned) or not has_money_signal(cleaned):
        return None

    provider = llm or get_llm_provider()
    if not provider.available:
        return None

    user_prompt = f"Alert text:\n{cleaned}\n"
    if now:
        user_prompt += f"\nReference timestamp (alert received_at): {now.isoformat()}"

    extracted = provider.complete_json(_SYSTEM_PROMPT, user_prompt, LLMAlertExtraction, role="fast")
    if not extracted or not extracted.is_transaction:
        return None
    if extracted.amount is None or extracted.direction is None:
        return None

    merchant = extracted.merchant.strip() if extracted.merchant else None
    if merchant and "@" not in merchant:
        merchant = merchant.upper()
    elif merchant:
        merchant = merchant.lower()

    return ParsedTxn(
        amount=extracted.amount,
        direction=extracted.direction,
        channel=extracted.channel,
        merchant=merchant,
        account_last4=extracted.account_last4,
        ref=extracted.ref,
        occurred_at=_parse_iso_dt(extracted.occurred_at, now),
        parser="llm",
        confidence=round(extracted.confidence, 2),
    )


def extract_alert(
    text: str,
    now: datetime | None = None,
    llm: LLMProvider | None = None,
) -> ParsedTxn | None:
    """Regex-first extraction with strict-schema LLM fallback."""
    parsed = parse_alert(text, now=now)
    if parsed is not None:
        return parsed
    return llm_parse_alert(text, now=now, llm=llm)
