"""CSV bank statement importer and multi-alert paste splitter."""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from dateutil import parser as dateparser

from kharcha.categorize import categorize_transaction
from kharcha.ingest.parser import _clean_merchant, _find_channel
from kharcha.ingest.pipeline import ingest_alert
from kharcha.llm import LLMProvider, get_llm_provider
from kharcha.models import Direction, IngestOutcome, ParsedTxn, RawAlert, Source
from kharcha.store import KharchaStore

_UPI_NARRATION = re.compile(r"UPI/(?:P2M|P2A)/(\d{10,16})/([^/]+)", re.I)
# Matches the VPA inside statement narrations, e.g. HDFC "UPI-ZOMATO-zomato@hdfcbank-HDFC0000001-123..."
_NARRATION_VPA = re.compile(r"([A-Za-z0-9._]+@[A-Za-z][A-Za-z0-9]+)")


def parse_pasted_alerts(text: str, received_at: datetime | None = None) -> list[RawAlert]:
    """Split a pasted block of SMS/email alerts into individual RawAlert entries."""
    now = received_at or datetime.now()
    # Prefer blank-line separation when present; otherwise split non-empty lines.
    blocks = [b.strip() for b in re.split(r"\n\s*\n+", text.strip()) if b.strip()]
    if len(blocks) == 1 and "\n" in blocks[0]:
        lines = [line.strip() for line in blocks[0].splitlines() if len(line.strip()) >= 15]
        if len(lines) > 1:
            blocks = lines
    return [RawAlert(source=Source.PASTE, raw_text=b, received_at=now) for b in blocks]


def ingest_pasted_text(
    text: str,
    store: KharchaStore,
    *,
    received_at: datetime | None = None,
    llm: LLMProvider | None = None,
) -> list[IngestOutcome]:
    alerts = parse_pasted_alerts(text, received_at=received_at)
    return [ingest_alert(alert, store, llm=llm) for alert in alerts]


def _pick_col(headers: list[str], candidates: tuple[str, ...]) -> str | None:
    lower_map = {h.strip().lower(): h for h in headers}
    for c in candidates:
        if c in lower_map:
            return lower_map[c]
    for h_low, orig in lower_map.items():
        if any(c in h_low for c in candidates):
            return orig
    return None


def _parse_money(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    cleaned = re.sub(r"[^\d.\-]", "", raw.replace(",", ""))
    if not cleaned:
        return None
    try:
        val = abs(Decimal(cleaned))
    except InvalidOperation:
        return None
    return val if val > 0 else None


def _extract_csv_merchant(narration: str) -> str | None:
    # Prefer the VPA so statement rows share a merchant key with SMS/email alerts
    # (lets remembered corrections and rules apply across sources).
    vpa = _NARRATION_VPA.search(narration)
    if vpa and narration.upper().startswith("UPI"):
        return vpa.group(1).lower()
    m = _UPI_NARRATION.search(narration)
    if m:
        return _clean_merchant(m.group(2))
    return _clean_merchant(narration)


def _extract_csv_ref(narration: str, ref_val: str | None) -> str | None:
    if ref_val:
        digits = re.search(r"\d{10,16}", ref_val)
        if digits:
            return digits.group(0)
    m = _UPI_NARRATION.search(narration)
    return m.group(1) if m else None


def ingest_csv_bytes(
    data: bytes,
    store: KharchaStore,
    *,
    llm: LLMProvider | None = None,
) -> list[IngestOutcome]:
    """Parse an Indian bank statement CSV and save/dedupe transactions."""
    provider = llm or get_llm_provider()
    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return []

    headers = list(reader.fieldnames)
    date_col = _pick_col(headers, ("txn date", "transaction date", "value date", "date"))
    desc_col = _pick_col(headers, ("narration", "description", "particulars", "remarks", "details"))
    debit_col = _pick_col(headers, ("withdrawal", "debit", "dr amount", "dr"))
    credit_col = _pick_col(headers, ("deposit", "credit", "cr amount", "cr"))
    amt_col = _pick_col(headers, ("amount",))
    type_col = _pick_col(headers, ("type", "dr/cr", "direction"))
    ref_col = _pick_col(headers, ("ref", "utr", "reference", "chq./ref.no.", "chq no"))

    outcomes: list[IngestOutcome] = []
    now = datetime.now()
    user_rules = store.get_user_rules()

    for row in reader:
        narration = (row.get(desc_col) or "").strip() if desc_col else ""
        raw_date = (row.get(date_col) or "").strip() if date_col else ""
        if not narration and not raw_date:
            continue

        occurred_at: datetime | None = None
        if raw_date:
            try:
                occurred_at = dateparser.parse(raw_date, dayfirst=not raw_date[:4].isdigit())
            except (ValueError, OverflowError):
                occurred_at = None

        debit_amt = _parse_money(row.get(debit_col)) if debit_col else None
        credit_amt = _parse_money(row.get(credit_col)) if credit_col else None
        direction: Direction | None = None
        amount: Decimal | None = None

        if debit_amt is not None and credit_amt is None:
            amount, direction = debit_amt, Direction.DEBIT
        elif credit_amt is not None and debit_amt is None:
            amount, direction = credit_amt, Direction.CREDIT
        elif amt_col:
            raw_amt = row.get(amt_col) or ""
            amount = _parse_money(raw_amt)
            t_val = (row.get(type_col) or "").strip().lower() if type_col else ""
            if "cr" in t_val or "credit" in t_val:
                direction = Direction.CREDIT
            elif "dr" in t_val or "debit" in t_val:
                direction = Direction.DEBIT
            elif raw_amt.strip().startswith("-"):
                direction = Direction.DEBIT
            else:
                direction = Direction.DEBIT

        if amount is None or direction is None:
            outcomes.append(IngestOutcome(status="ignored", reason="Missing amount or direction in CSV row."))
            continue

        ref = _extract_csv_ref(narration, row.get(ref_col) if ref_col else None)
        merchant = _extract_csv_merchant(narration)
        channel = _find_channel(narration)
        parsed = ParsedTxn(
            amount=amount,
            direction=direction,
            channel=channel,
            merchant=merchant,
            ref=ref,
            occurred_at=occurred_at,
            parser="csv",
            confidence=0.95,
        )
        raw = RawAlert(
            source=Source.CSV,
            raw_text=f"{raw_date} | {narration} | {direction.value} {amount}",
            received_at=occurred_at or now,
        )
        category, bucket, cat_source = categorize_transaction(
            parsed.merchant,
            parsed.direction,
            parsed.channel,
            user_rules=user_rules,
            llm=provider,
            raw_text=narration,
        )
        record, deduped = store.save_transaction(parsed, raw, category, bucket, cat_source)
        outcomes.append(IngestOutcome(status="deduped" if deduped else "created", transaction=record))

    return outcomes
