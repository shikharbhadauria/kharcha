"""Evaluation runner for extraction, categorization, and dedupe on data/eval/alerts.jsonl."""

from __future__ import annotations

import json
import tempfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel

from kharcha.categorize import categorize_transaction
from kharcha.ingest.llm_parser import extract_alert
from kharcha.ingest.pipeline import ingest_alert
from kharcha.llm import LLMProvider, NoopProvider, get_llm_provider
from kharcha.models import RawAlert, Source
from kharcha.store import KharchaStore

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVAL_PATH = REPO_ROOT / "data" / "eval" / "alerts.jsonl"


class FieldAccuracy(BaseModel):
    matched: int
    total: int
    accuracy_pct: float


class EvalReport(BaseModel):
    dataset_size: int
    llm_enabled: bool
    txn_alerts: int
    non_txn_alerts: int
    txn_detected: int
    non_txn_rejected: int
    regex_parsed: int
    llm_parsed: int
    amount: FieldAccuracy
    direction: FieldAccuracy
    merchant: FieldAccuracy
    occurred_at: FieldAccuracy
    channel: FieldAccuracy
    category: FieldAccuracy
    dedupe_expected_unique: int
    dedupe_actual_unique: int
    dedupe_accuracy_pct: float


def _acc(matched: int, total: int) -> FieldAccuracy:
    pct = round((matched / total) * 100.0, 1) if total > 0 else 0.0
    return FieldAccuracy(matched=matched, total=total, accuracy_pct=pct)


def run_eval(
    eval_path: Path | str = DEFAULT_EVAL_PATH,
    *,
    llm: LLMProvider | None = None,
    use_llm: bool = False,
) -> EvalReport:
    path = Path(eval_path)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    provider = llm if llm is not None else (get_llm_provider() if use_llm else NoopProvider())

    txn_alerts = non_txn_alerts = 0
    txn_detected = non_txn_rejected = 0
    regex_parsed = llm_parsed = 0
    amt_ok = dir_ok = merch_ok = dt_ok = ch_ok = cat_ok = 0

    for row in rows:
        now = datetime.fromisoformat(row["received_at"])
        parsed = extract_alert(row["raw_text"], now=now, llm=provider)
        if not row["is_txn"]:
            non_txn_alerts += 1
            if parsed is None:
                non_txn_rejected += 1
            continue

        txn_alerts += 1
        if parsed is None:
            continue
        txn_detected += 1
        if parsed.parser == "regex":
            regex_parsed += 1
        else:
            llm_parsed += 1

        exp = row["expected"]
        if parsed.amount == Decimal(exp["amount"]):
            amt_ok += 1
        if parsed.direction.value == exp["direction"]:
            dir_ok += 1
        if (parsed.merchant or "").strip().lower() == (exp["merchant"] or "").strip().lower():
            merch_ok += 1
        if exp["occurred_at"] is None or (
            parsed.occurred_at is not None and parsed.occurred_at.isoformat() == exp["occurred_at"]
        ):
            dt_ok += 1
        if parsed.channel.value == exp["channel"]:
            ch_ok += 1

        cat, _, _ = categorize_transaction(
            parsed.merchant,
            parsed.direction,
            parsed.channel,
            llm=provider,
            raw_text=row["raw_text"],
        )
        if cat == exp["category"]:
            cat_ok += 1

    # Dedupe evaluation over the alerts that belong to explicit dedupe groups (or all detected txns)
    with tempfile.TemporaryDirectory() as tmpdir:
        store = KharchaStore(Path(tmpdir) / "eval.db")
        expected_groups: set[str] = set()
        for row in rows:
            if not row["is_txn"]:
                continue
            outcome = ingest_alert(
                RawAlert(
                    source=Source(row["source"]),
                    raw_text=row["raw_text"],
                    received_at=datetime.fromisoformat(row["received_at"]),
                ),
                store,
                llm=provider,
            )
            if outcome.transaction is not None:
                expected_groups.add(row.get("dedupe_group") or row["id"])

        actual_unique = store.count_transactions()
        expected_unique = len(expected_groups)
        dedupe_pct = (
            round(max(0.0, 1.0 - abs(actual_unique - expected_unique) / expected_unique) * 100.0, 1)
            if expected_unique > 0
            else 0.0
        )

    return EvalReport(
        dataset_size=len(rows),
        llm_enabled=provider.available,
        txn_alerts=txn_alerts,
        non_txn_alerts=non_txn_alerts,
        txn_detected=txn_detected,
        non_txn_rejected=non_txn_rejected,
        regex_parsed=regex_parsed,
        llm_parsed=llm_parsed,
        amount=_acc(amt_ok, txn_alerts),
        direction=_acc(dir_ok, txn_alerts),
        merchant=_acc(merch_ok, txn_alerts),
        occurred_at=_acc(dt_ok, txn_alerts),
        channel=_acc(ch_ok, txn_alerts),
        category=_acc(cat_ok, txn_alerts),
        dedupe_expected_unique=expected_unique,
        dedupe_actual_unique=actual_unique,
        dedupe_accuracy_pct=dedupe_pct,
    )


def main() -> None:
    report = run_eval(use_llm=True)
    print(f"Kharcha Eval Report ({report.dataset_size} alerts, LLM enabled={report.llm_enabled})")
    print(
        f"  Txn detection:    {report.txn_detected}/{report.txn_alerts} "
        f"(regex={report.regex_parsed}, llm={report.llm_parsed})"
    )
    print(f"  Non-txn rejected: {report.non_txn_rejected}/{report.non_txn_alerts}")
    for name in ("amount", "direction", "merchant", "occurred_at", "channel", "category"):
        fa: FieldAccuracy = getattr(report, name)
        print(f"  {name:<16}  {fa.matched}/{fa.total} ({fa.accuracy_pct}%)")
    print(
        f"  Dedupe unique:    {report.dedupe_actual_unique} actual vs "
        f"{report.dedupe_expected_unique} expected ({report.dedupe_accuracy_pct}%)"
    )


if __name__ == "__main__":
    main()
