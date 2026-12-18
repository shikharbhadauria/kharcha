"""Grounded AI spending coach: pure-code numbers first, LLM writes & validates against facts."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from pydantic import BaseModel

from kharcha.agent.tools import build_data_tools, grounded_numbers, ungrounded_amounts
from kharcha.agent.graph import END, START, KharchaAgentState, StateGraph
from kharcha.analytics import (
    SIP_ASSUMPTION,
    AnalyticsSummary,
    compute_analytics,
    format_inr,
    sip_future_value,
)
from kharcha.ingest.pipeline import ingest_alert
from kharcha.llm import AgentStep, LLMProvider, get_llm_provider
from kharcha.models import RawAlert
from kharcha.store import KharchaStore

log = logging.getLogger("kharcha.coach")


class CoachInsight(BaseModel):
    id: str
    title: str
    severity: str  # "warning", "opportunity", "positive", "info"
    headline: str
    detail: str
    numbers: dict[str, Any]
    assumption: str | None = None


class InsightsResponse(BaseModel):
    month: str
    analytics: AnalyticsSummary
    insights: list[CoachInsight]
    coach_mode: str  # "llm_grounded" or "deterministic"


class AgentStepView(BaseModel):
    tool: str
    input: dict[str, Any]
    ok: bool


class CoachAnswer(BaseModel):
    month: str
    question: str
    answer: str
    numbers_used: dict[str, Any]
    grounded: bool
    mode: str  # "agent" (tool-using LLM), "llm_grounded", or "deterministic"
    steps: list[AgentStepView] = []


COACH_SYSTEM = f"""You are Kharcha, a sharp, friendly personal-finance coach for someone in India.
You answer questions about the user's own spending using tools that read their transactions.

How to work:
- Look things up before answering. Pick the tools the question needs (start with get_month_summary
  for most questions; drill into get_transactions, compare_months or get_recurring when useful).
- Every rupee amount you write must come from a tool result. For any sum, difference or yearly
  figure, use the calculate tool first, then quote its result.
- If the data can't answer the question, say so plainly instead of guessing.
- SIP projections assume {SIP_ASSUMPTION}; mention that when you cite one.

Answer in 2-5 short sentences of plain text (no markdown headings or tables). Use ₹ with Indian
digit grouping (₹1,23,456). Be specific and practical: name merchants, categories and months.
"""


def _collect_allowed_numbers(summary: AnalyticsSummary) -> set[float]:
    """Every numeric value the coach is allowed to cite without inventing math."""
    allowed: set[float] = {
        summary.income,
        summary.total_spend,
        summary.investments,
        summary.transfers,
        summary.net_savings,
        summary.savings_rate_pct,
        summary.bucket_split.needs,
        summary.bucket_split.wants,
        summary.bucket_split.avoidable,
        summary.bucket_split.needs_pct,
        summary.bucket_split.wants_pct,
        summary.bucket_split.avoidable_pct,
        float(summary.txn_count),
        12.0,
        10.0,
        5.0,
        50.0,
        30.0,
        20.0,
    }
    for c in summary.categories:
        allowed.update({c.amount, c.prev_month_amount, c.trailing_avg, c.pct_of_spend, float(c.count)})
        if c.delta_vs_avg_pct is not None:
            allowed.add(abs(c.delta_vs_avg_pct))
    for r in summary.recurring:
        allowed.update({r.avg_amount, r.annual_run_rate, float(r.months_seen)})
    for s in summary.spikes:
        allowed.update({s.current_amount, s.baseline_avg, s.increase_pct, s.extra_amount})
    for o in summary.sip_opportunities:
        allowed.update({o.monthly_amount, o.fv_5yr, o.fv_10yr})
        # Also allow Lakh shorthand values like 9.7 from 970,000
        allowed.add(round(o.fv_10yr / 100_000.0, 1))
        allowed.add(round(o.fv_5yr / 100_000.0, 1))
    return {round(x, 2) for x in allowed}


def validate_grounded_numbers(text: str, summary: AnalyticsSummary) -> bool:
    """Verify every currency amount mentioned in coach text maps to computed analytics."""
    allowed = _collect_allowed_numbers(summary)
    for match in re.finditer(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)\s*([Lk])?", text, re.I):
        num = float(match.group(1).replace(",", ""))
        unit = (match.group(2) or "").lower()
        scaled = num * 100_000.0 if unit == "l" else num * 1_000.0 if unit == "k" else num
        # Check exact match or Lakh rounding match (within 2% tolerance)
        matched = any(
            abs(a - num) <= max(1.0, abs(a) * 0.02) or abs(a - scaled) <= max(1.0, abs(a) * 0.02)
            for a in allowed
        )
        if not matched:
            return False
    return True


def build_deterministic_insights(summary: AnalyticsSummary) -> list[CoachInsight]:
    """Generate structured coaching cards directly from computed analytics facts."""
    if summary.txn_count == 0:
        return [
            CoachInsight(
                id="empty",
                title="No transactions yet",
                severity="info",
                headline="Ingest alerts or load synthetic demo data to unlock insights.",
                detail="Paste bank SMS alerts, upload a statement CSV, or click Load Demo Data.",
                numbers={},
            )
        ]

    insights: list[CoachInsight] = []

    # 1. Avoidable spend + SIP opportunity cost
    if summary.bucket_split.avoidable > 0:
        avoid_amt = summary.bucket_split.avoidable
        fv_10 = sip_future_value(avoid_amt, 10)
        fv_5 = sip_future_value(avoid_amt, 5)
        insights.append(
            CoachInsight(
                id="sip-avoidable",
                title="Avoidable Spend -> SIP Opportunity",
                severity="opportunity",
                headline=f"{format_inr(avoid_amt)} in avoidable spend = {format_inr(fv_10)} in a 10-yr SIP",
                detail=(
                    f"Redirecting {format_inr(avoid_amt)}/month into an index SIP compounds to "
                    f"{format_inr(fv_5)} in 5 years and {format_inr(fv_10)} in 10 years."
                ),
                numbers={
                    "monthly_avoidable": avoid_amt,
                    "fv_5yr": fv_5,
                    "fv_10yr": fv_10,
                },
                assumption=SIP_ASSUMPTION,
            )
        )

    # 2. Category spikes vs trailing average
    for idx, spike in enumerate(summary.spikes[:2]):
        extra_fv10 = sip_future_value(spike.extra_amount, 10)
        insights.append(
            CoachInsight(
                id=f"spike-{idx}",
                title=f"{spike.category} Spike",
                severity="warning",
                headline=(
                    f"{spike.category} jumped +{spike.increase_pct:.0f}% vs your prior average "
                    f"({format_inr(spike.current_amount)} vs {format_inr(spike.baseline_avg)})"
                ),
                detail=(
                    f"That extra {format_inr(spike.extra_amount)} this month alone equals "
                    f"{format_inr(extra_fv10)} over 10 years if invested monthly."
                ),
                numbers={
                    "category": spike.category,
                    "current": spike.current_amount,
                    "baseline_avg": spike.baseline_avg,
                    "increase_pct": spike.increase_pct,
                    "extra_amount": spike.extra_amount,
                    "extra_fv_10yr": extra_fv10,
                },
                assumption=SIP_ASSUMPTION,
            )
        )

    # 3. Recurring / subscriptions
    subs = [r for r in summary.recurring if r.category == "Subscriptions"]
    if subs:
        sub_monthly = round(sum(r.avg_amount for r in subs), 2)
        sub_annual = round(sub_monthly * 12.0, 2)
        names = ", ".join(r.merchant for r in subs[:4])
        insights.append(
            CoachInsight(
                id="subscriptions",
                title="Recurring Subscriptions",
                severity="info",
                headline=f"{len(subs)} subscriptions total {format_inr(sub_monthly)}/mo ({format_inr(sub_annual)}/yr)",
                detail=f"Detected recurring charges: {names}.",
                numbers={
                    "count": len(subs),
                    "monthly_total": sub_monthly,
                    "annual_run_rate": sub_annual,
                },
            )
        )

    # 4. Savings rate & Needs / Wants / Avoidable split
    if summary.income > 0:
        sev = "positive" if summary.savings_rate_pct >= 20 else "warning"
        insights.append(
            CoachInsight(
                id="savings-rate",
                title="Savings & 50/30/20 Split",
                severity=sev,
                headline=(
                    f"Saved {format_inr(summary.net_savings)} ({summary.savings_rate_pct:.1f}% of income) "
                    f"with {format_inr(summary.investments)} invested"
                ),
                detail=(
                    f"Spend split: Needs {summary.bucket_split.needs_pct:.0f}% ({format_inr(summary.bucket_split.needs)}), "
                    f"Wants {summary.bucket_split.wants_pct:.0f}% ({format_inr(summary.bucket_split.wants)}), "
                    f"Avoidable {summary.bucket_split.avoidable_pct:.0f}% ({format_inr(summary.bucket_split.avoidable)})."
                ),
                numbers={
                    "income": summary.income,
                    "total_spend": summary.total_spend,
                    "net_savings": summary.net_savings,
                    "savings_rate_pct": summary.savings_rate_pct,
                    "investments": summary.investments,
                },
            )
        )

    return insights


def _deterministic_answer(question: str, summary: AnalyticsSummary) -> str:
    if summary.txn_count == 0:
        return "There are no transactions recorded yet. Ingest bank alerts or load demo data first."

    q = question.lower()
    top_cats = ", ".join(f"{c.category} ({format_inr(c.amount)})" for c in summary.categories[:3])

    if "sip" in q or "invest" in q or "compound" in q or "avoidable" in q or "delivery" in q:
        avoid = summary.bucket_split.avoidable
        target_amt = avoid if avoid > 0 else (summary.categories[0].amount if summary.categories else 0)
        fv10 = sip_future_value(target_amt, 10)
        fv5 = sip_future_value(target_amt, 5)
        return (
            f"In {summary.month}, avoidable spend (such as food delivery) was {format_inr(avoid)}. "
            f"Investing {format_inr(target_amt)}/month in a SIP grows to {format_inr(fv5)} in 5 years "
            f"and {format_inr(fv10)} in 10 years (assuming {SIP_ASSUMPTION})."
        )

    if "subscri" in q or "recurr" in q:
        subs = [r for r in summary.recurring if r.category == "Subscriptions"]
        if not subs:
            return f"No recurring subscriptions were detected across multiple months in {summary.month}."
        total = sum(r.avg_amount for r in subs)
        items = ", ".join(f"{r.merchant} ({format_inr(r.avg_amount)}/mo)" for r in subs)
        return f"Detected {len(subs)} recurring subscriptions totalling {format_inr(total)}/mo ({format_inr(total * 12)}/yr): {items}."

    if "spike" in q or "unusual" in q or "high" in q:
        if not summary.spikes:
            return f"No category spiked by 25%+ vs your prior average in {summary.month}. Top categories: {top_cats}."
        s = summary.spikes[0]
        return (
            f"{s.category} spiked +{s.increase_pct:.0f}% in {summary.month}: "
            f"{format_inr(s.current_amount)} vs {format_inr(s.baseline_avg)} prior average "
            f"(+{format_inr(s.extra_amount)} extra)."
        )

    if "save" in q or "saving" in q or "income" in q:
        return (
            f"In {summary.month}, income was {format_inr(summary.income)}, spend was {format_inr(summary.total_spend)}, "
            f"and investments were {format_inr(summary.investments)}. Net savings: {format_inr(summary.net_savings)} "
            f"({summary.savings_rate_pct:.1f}% savings rate)."
        )

    return (
        f"Summary for {summary.month}: Income {format_inr(summary.income)}, Spend {format_inr(summary.total_spend)} "
        f"(Needs {summary.bucket_split.needs_pct:.0f}%, Wants {summary.bucket_split.wants_pct:.0f}%, "
        f"Avoidable {summary.bucket_split.avoidable_pct:.0f}%), Net savings {format_inr(summary.net_savings)} "
        f"({summary.savings_rate_pct:.1f}%). Top spend: {top_cats}."
    )


def build_pipeline_graph(store: KharchaStore, llm: LLMProvider | None = None):
    """Build the 4-node graph: extract -> categorize -> analyze -> coach."""
    provider = llm or get_llm_provider()

    def extract_and_categorize(state: KharchaAgentState) -> dict[str, Any]:
        alerts = state.get("raw_alerts") or []
        outcomes = [ingest_alert(alert, store, llm=provider) for alert in alerts]
        return {"outcomes": outcomes}

    def analyze_node(state: KharchaAgentState) -> dict[str, Any]:
        txns = store.list_transactions(limit=2000)
        summary = compute_analytics(txns, month=state.get("month"))
        return {"analytics": summary}

    def coach_node(state: KharchaAgentState) -> dict[str, Any]:
        summary = state["analytics"]
        insights = build_deterministic_insights(summary)
        return {"insights": [ins.model_dump() for ins in insights]}

    graph = StateGraph(KharchaAgentState)
    graph.add_node("extract_categorize", extract_and_categorize)
    graph.add_node("analyze", analyze_node)
    graph.add_node("coach", coach_node)
    graph.add_edge(START, "extract_categorize")
    graph.add_edge("extract_categorize", "analyze")
    graph.add_edge("analyze", "coach")
    graph.add_edge("coach", END)
    return graph.compile()


def generate_insights(
    store: KharchaStore,
    *,
    month: str | None = None,
    llm: LLMProvider | None = None,
) -> InsightsResponse:
    provider = llm or get_llm_provider()
    txns = store.list_transactions(limit=2000)
    summary = compute_analytics(txns, month=month)
    insights = build_deterministic_insights(summary)
    mode = "deterministic"

    # Optionally let Sonnet polish the headline/detail while strictly validating numbers
    if provider.available and summary.txn_count > 0:
        facts_json = json.dumps(
            {
                "month": summary.month,
                "income": summary.income,
                "total_spend": summary.total_spend,
                "net_savings": summary.net_savings,
                "savings_rate_pct": summary.savings_rate_pct,
                "spikes": [s.model_dump() for s in summary.spikes],
                "sip_opportunities": [o.model_dump() for o in summary.sip_opportunities],
            }
        )
        # Keep deterministic cards intact; only enrich lead headline if numbers validate
        polished = provider.complete_text(
            "You are Kharcha, a concise Indian personal-finance coach. Rewrite the top takeaway in 2 sentences "
            "using ONLY exact numbers from the provided JSON facts. State the 12% p.a. SIP assumption if citing SIP FV.",
            f"Facts:\n{facts_json}",
            role="coach",
        )
        if polished and validate_grounded_numbers(polished, summary):
            insights[0].detail = polished
            mode = "llm_grounded"

    return InsightsResponse(
        month=summary.month,
        analytics=summary,
        insights=insights,
        coach_mode=mode,
    )


def answer_coach_question(
    question: str,
    store: KharchaStore,
    *,
    month: str | None = None,
    llm: LLMProvider | None = None,
) -> CoachAnswer:
    provider = llm or get_llm_provider()
    txns = store.list_transactions(limit=2000)
    summary = compute_analytics(txns, month=month)

    numbers_used = {
        "month": summary.month,
        "income": summary.income,
        "total_spend": summary.total_spend,
        "investments": summary.investments,
        "net_savings": summary.net_savings,
        "savings_rate_pct": summary.savings_rate_pct,
        "avoidable": summary.bucket_split.avoidable,
    }

    if provider.available and summary.txn_count > 0:
        def validate(text: str, steps: list[AgentStep]) -> str | None:
            bad = ungrounded_amounts(text, grounded_numbers(steps))
            if not bad:
                return None
            return (
                f"These amounts in your answer don't appear in any tool result: {', '.join(bad)}. "
                "Use the calculate tool for sums or differences, or drop those figures, then answer again."
            )

        user_msg = (
            f"Question: {question}\n\nThe dashboard is showing {summary.month}; "
            f"months with data: {', '.join(summary.available_months)}."
        )
        try:
            run = provider.run_agent(COACH_SYSTEM, user_msg, build_data_tools(store), role="coach", validate=validate)
        except Exception:  # network/provider errors fall back to the deterministic coach
            log.exception("coach agent failed; answering deterministically")
            run = None
        if run is not None and run.text and run.stop == "end_turn":
            return CoachAnswer(
                month=summary.month,
                question=question,
                answer=run.text,
                numbers_used=numbers_used,
                grounded=True,
                mode="agent",
                steps=[AgentStepView(tool=st.tool, input=st.input, ok=st.ok) for st in run.steps],
            )

    return CoachAnswer(
        month=summary.month,
        question=question,
        answer=_deterministic_answer(question, summary),
        numbers_used=numbers_used,
        grounded=True,
        mode="deterministic",
    )

