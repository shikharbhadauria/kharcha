"""End-to-end single-alert ingestion pipeline: extract -> categorize -> dedupe/save."""

from __future__ import annotations

from kharcha.categorize import categorize_transaction
from kharcha.ingest.llm_parser import extract_alert
from kharcha.llm import LLMProvider, get_llm_provider
from kharcha.models import IngestOutcome, RawAlert
from kharcha.store import KharchaStore


def ingest_alert(
    raw: RawAlert,
    store: KharchaStore,
    llm: LLMProvider | None = None,
) -> IngestOutcome:
    """Process one raw alert into a categorized, deduped transaction."""
    provider = llm or get_llm_provider()
    parsed = extract_alert(raw.raw_text, now=raw.received_at, llm=provider)
    if parsed is None:
        store.log_ignored(raw)
        return IngestOutcome(
            status="ignored",
            reason="Alert is not a completed transaction or could not be parsed confidently.",
        )

    user_rules = store.get_user_rules()
    category, bucket, cat_source = categorize_transaction(
        parsed.merchant,
        parsed.direction,
        parsed.channel,
        user_rules=user_rules,
        llm=provider,
        raw_text=raw.raw_text,
    )
    record, deduped = store.save_transaction(parsed, raw, category, bucket, cat_source)
    return IngestOutcome(
        status="deduped" if deduped else "created",
        transaction=record,
    )
