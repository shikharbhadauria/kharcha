"""Pure-code spending analytics and SIP opportunity cost math (no LLM)."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from kharcha.models import Bucket, Direction, TransactionRecord

SIP_ANNUAL_RATE = 0.12
SIP_ASSUMPTION = "12% p.a. compounded monthly (SIP)"


class CategoryBreakdown(BaseModel):
    category: str
    bucket: Bucket
    amount: float
    count: int
    pct_of_spend: float
    prev_month_amount: float
    trailing_avg: float
    delta_vs_avg_pct: float | None = None


class RecurringItem(BaseModel):
    merchant: str
    category: str
    avg_amount: float
    months_seen: int
    annual_run_rate: float


class SpikeAlert(BaseModel):
    category: str
    current_amount: float
    baseline_avg: float
    increase_pct: float
    extra_amount: float


class SipOpportunity(BaseModel):
    label: str
    monthly_amount: float
    fv_5yr: float
    fv_10yr: float
    assumption: str = SIP_ASSUMPTION


class BucketSplit(BaseModel):
    needs: float
    wants: float
    avoidable: float
    needs_pct: float
    wants_pct: float
    avoidable_pct: float


class AnalyticsSummary(BaseModel):
    month: str
    available_months: list[str]
    txn_count: int
    income: float
    total_spend: float
    investments: float
    transfers: float
    net_savings: float
    savings_rate_pct: float
    bucket_split: BucketSplit
    categories: list[CategoryBreakdown]
    recurring: list[RecurringItem]
    spikes: list[SpikeAlert]
    sip_opportunities: list[SipOpportunity]


def sip_future_value(monthly_amount: float, years: int, annual_rate: float = SIP_ANNUAL_RATE) -> float:
    """Future value of a monthly SIP invested at the start of each month."""
    if monthly_amount <= 0 or years <= 0:
        return 0.0
    r = annual_rate / 12.0
    n = years * 12
    fv = monthly_amount * (((1.0 + r) ** n - 1.0) / r) * (1.0 + r)
    return round(fv, 2)


def format_inr(amount: float) -> str:
    """Format INR with readable Lakh shorthand for large numbers."""
    if amount >= 100_000:
        return f"₹{amount / 100_000:.1f}L"
    return f"₹{round(amount):,}"


def _month_key(txn: TransactionRecord) -> str:
    return txn.occurred_at.strftime("%Y-%m")


def _to_float(val: Decimal) -> float:
    return float(round(val, 2))


def compute_analytics(
    transactions: list[TransactionRecord],
    *,
    month: str | None = None,
) -> AnalyticsSummary:
    """Compute monthly totals, trends, recurring charges, spikes, and SIP math."""
    months = sorted({_month_key(t) for t in transactions}, reverse=True)
    if not months:
        empty_split = BucketSplit(needs=0, wants=0, avoidable=0, needs_pct=0, wants_pct=0, avoidable_pct=0)
        return AnalyticsSummary(
            month=month or "all",
            available_months=[],
            txn_count=0,
            income=0,
            total_spend=0,
            investments=0,
            transfers=0,
            net_savings=0,
            savings_rate_pct=0,
            bucket_split=empty_split,
            categories=[],
            recurring=[],
            spikes=[],
            sip_opportunities=[],
        )

    target_month = month if month in months or month == "all" else months[0]

    # Group spend by month & category across all transactions for baseline/recurring calculations
    spend_by_month_cat: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    merchant_monthly: dict[tuple[str, str], dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))

    for t in transactions:
        m = _month_key(t)
        amt = _to_float(t.amount)
        if t.direction == Direction.DEBIT and t.bucket in (Bucket.NEEDS, Bucket.WANTS, Bucket.AVOIDABLE):
            spend_by_month_cat[m][t.category] += amt
            merch_key = t.merchant_norm or (t.merchant or "UNKNOWN").upper()
            merchant_monthly[(merch_key, t.category)][m].append(amt)

    scoped = transactions if target_month == "all" else [t for t in transactions if _month_key(t) == target_month]

    income = 0.0
    total_spend = 0.0
    investments = 0.0
    transfers = 0.0
    needs = wants = avoidable = 0.0

    cat_totals: dict[str, float] = defaultdict(float)
    cat_counts: dict[str, int] = defaultdict(int)
    cat_bucket: dict[str, Bucket] = {}

    for t in scoped:
        amt = _to_float(t.amount)
        if t.direction == Direction.CREDIT:
            if t.bucket == Bucket.INCOME:
                income += amt
            elif t.category == "Transfers":
                transfers += amt
            else:
                # Refund offsets spend or counts as inflow
                income += amt
            continue

        # Debits
        if t.category == "Investments":
            investments += amt
            continue
        if t.bucket == Bucket.TRANSFER:
            transfers += amt
            continue

        total_spend += amt
        cat_totals[t.category] += amt
        cat_counts[t.category] += 1
        cat_bucket[t.category] = t.bucket

        if t.bucket == Bucket.NEEDS:
            needs += amt
        elif t.bucket == Bucket.AVOIDABLE:
            avoidable += amt
        else:
            wants += amt

    net_savings = round(income - total_spend, 2)
    savings_rate_pct = round((net_savings / income) * 100.0, 1) if income > 0 else 0.0

    def _pct(part: float, whole: float) -> float:
        return round((part / whole) * 100.0, 1) if whole > 0 else 0.0

    bucket_split = BucketSplit(
        needs=round(needs, 2),
        wants=round(wants, 2),
        avoidable=round(avoidable, 2),
        needs_pct=_pct(needs, total_spend),
        wants_pct=_pct(wants, total_spend),
        avoidable_pct=_pct(avoidable, total_spend),
    )

    # Prior months for trailing 3-month comparison
    prior_months = [m for m in sorted(months) if target_month == "all" or m < target_month][-3:]
    prev_month = prior_months[-1] if prior_months else None

    categories: list[CategoryBreakdown] = []
    spikes: list[SpikeAlert] = []

    for cat, amt in sorted(cat_totals.items(), key=lambda kv: kv[1], reverse=True):
        prev_amt = round(spend_by_month_cat[prev_month].get(cat, 0.0), 2) if prev_month else 0.0
        if prior_months:
            hist = [spend_by_month_cat[pm].get(cat, 0.0) for pm in prior_months]
            # Average over prior months where there is history
            non_zero_hist = [h for h in hist if h > 0]
            trailing_avg = round(sum(non_zero_hist) / len(non_zero_hist), 2) if non_zero_hist else 0.0
        else:
            trailing_avg = 0.0

        delta_pct: float | None = None
        if trailing_avg > 0 and target_month != "all":
            delta_pct = round(((amt - trailing_avg) / trailing_avg) * 100.0, 1)
            if delta_pct >= 25.0 and (amt - trailing_avg) >= 300.0:
                spikes.append(
                    SpikeAlert(
                        category=cat,
                        current_amount=round(amt, 2),
                        baseline_avg=trailing_avg,
                        increase_pct=delta_pct,
                        extra_amount=round(amt - trailing_avg, 2),
                    )
                )

        categories.append(
            CategoryBreakdown(
                category=cat,
                bucket=cat_bucket[cat],
                amount=round(amt, 2),
                count=cat_counts[cat],
                pct_of_spend=_pct(amt, total_spend),
                prev_month_amount=prev_amt,
                trailing_avg=trailing_avg,
                delta_vs_avg_pct=delta_pct,
            )
        )

    # Recurring / subscriptions across months
    recurring: list[RecurringItem] = []
    for (merch_key, cat), per_month in merchant_monthly.items():
        if len(per_month) < 2:
            continue
        monthly_sums = [sum(v) for v in per_month.values()]
        avg_amt = sum(monthly_sums) / len(monthly_sums)
        # Consistent recurring charge (within 35% of mean) or known fixed category
        consistent = all(abs(x - avg_amt) <= max(avg_amt * 0.35, 150.0) for x in monthly_sums)
        if consistent or cat in ("Subscriptions", "Rent & Housing", "Bills & Utilities", "EMI & Loans"):
            display_name = merch_key.replace("VPA:", "").title() if len(merch_key) > 4 else merch_key
            recurring.append(
                RecurringItem(
                    merchant=display_name,
                    category=cat,
                    avg_amount=round(avg_amt, 2),
                    months_seen=len(per_month),
                    annual_run_rate=round(avg_amt * 12.0, 2),
                )
            )
    recurring.sort(key=lambda r: r.avg_amount, reverse=True)

    # SIP opportunity cost scenarios
    sip_opportunities: list[SipOpportunity] = []
    month_divisor = max(len(months), 1) if target_month == "all" else 1
    monthly_avoidable = round(avoidable / month_divisor, 2)
    if monthly_avoidable > 0:
        sip_opportunities.append(
            SipOpportunity(
                label="Avoidable spend (e.g. food delivery)",
                monthly_amount=monthly_avoidable,
                fv_5yr=sip_future_value(monthly_avoidable, 5),
                fv_10yr=sip_future_value(monthly_avoidable, 10),
            )
        )

    sub_total = round(sum(r.avg_amount for r in recurring if r.category == "Subscriptions"), 2)
    if sub_total > 0:
        sip_opportunities.append(
            SipOpportunity(
                label="Monthly subscriptions",
                monthly_amount=sub_total,
                fv_5yr=sip_future_value(sub_total, 5),
                fv_10yr=sip_future_value(sub_total, 10),
            )
        )

    if spikes:
        top_spike = spikes[0]
        sip_opportunities.append(
            SipOpportunity(
                label=f"{top_spike.category} spike vs baseline",
                monthly_amount=top_spike.extra_amount,
                fv_5yr=sip_future_value(top_spike.extra_amount, 5),
                fv_10yr=sip_future_value(top_spike.extra_amount, 10),
            )
        )

    return AnalyticsSummary(
        month=target_month,
        available_months=months,
        txn_count=len(scoped),
        income=round(income, 2),
        total_spend=round(total_spend, 2),
        investments=round(investments, 2),
        transfers=round(transfers, 2),
        net_savings=net_savings,
        savings_rate_pct=savings_rate_pct,
        bucket_split=bucket_split,
        categories=categories,
        recurring=recurring,
        spikes=spikes,
        sip_opportunities=sip_opportunities,
    )
