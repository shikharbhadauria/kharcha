"""Read-only tools for the coach/watcher agents, plus the number guard that keeps them honest.

Every tool is bound to one user's ``KharchaStore`` when built, so the model can never choose
whose data it reads: there is no user_id parameter anywhere in these schemas.
"""

from __future__ import annotations

import ast
import operator
import re
from typing import Any, Iterable

from kharcha.analytics import SIP_ASSUMPTION, compute_analytics, sip_future_value
from kharcha.llm import AgentStep, AgentTool
from kharcha.store import KharchaStore

MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
AMOUNT_RE = re.compile(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)\s*(lakh|lakhs|L|k|K|cr|crore)?\b", re.I)


def _month_arg(args: dict[str, Any], key: str = "month") -> str | None:
    month = args.get(key)
    if month in (None, "", "latest"):
        return None
    if not isinstance(month, str) or not MONTH_RE.match(month):
        raise ValueError(f"{key} must look like YYYY-MM")
    return month


def _summary_payload(summary: Any) -> dict[str, Any]:
    return {
        "month": summary.month,
        "available_months": summary.available_months,
        "txn_count": summary.txn_count,
        "income": summary.income,
        "total_spend": summary.total_spend,
        "investments": summary.investments,
        "net_savings": summary.net_savings,
        "savings_rate_pct": summary.savings_rate_pct,
        "bucket_split": summary.bucket_split.model_dump(),
        "categories": [c.model_dump() for c in summary.categories],
        "spikes": [s.model_dump() for s in summary.spikes],
    }


# --------------------------------------------------------------------------- safe calculator
_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def safe_calculate(expression: str) -> float:
    """Evaluate + - * / and parentheses on numbers only (no names, calls, or powers)."""
    if len(expression) > 200:
        raise ValueError("expression too long")

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        raise ValueError("only numbers, + - * / and parentheses are allowed")

    try:
        tree = ast.parse(expression.replace(",", ""), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"invalid expression: {exc.msg}") from exc
    try:
        return round(ev(tree), 2)
    except ZeroDivisionError as exc:
        raise ValueError("division by zero") from exc


# --------------------------------------------------------------------------- tools
def build_data_tools(store: KharchaStore) -> list[AgentTool]:
    def all_txns() -> list[Any]:
        return store.list_transactions(limit=2000)

    def get_month_summary(args: dict[str, Any]) -> dict[str, Any]:
        return _summary_payload(compute_analytics(all_txns(), month=_month_arg(args)))

    def get_transactions(args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(args.get("limit") or 25), 60))
        txns = store.list_transactions(
            month=_month_arg(args),
            category=args.get("category") or None,
            direction=args.get("direction") or None,
            q=args.get("merchant") or None,
            limit=limit,
        )
        rows = [
            {
                "date": t.occurred_at.date().isoformat(),
                "amount": float(t.amount),
                "direction": t.direction.value,
                "merchant": t.merchant,
                "category": t.category,
                "bucket": t.bucket.value,
                "channel": t.channel.value,
            }
            for t in txns
        ]
        total = round(sum(r["amount"] for r in rows), 2)
        return {"count": len(rows), "total_amount": total, "transactions": rows}

    def compare_months(args: dict[str, Any]) -> dict[str, Any]:
        a, b = _month_arg(args, "month_a"), _month_arg(args, "month_b")
        if not a or not b:
            raise ValueError("month_a and month_b are required (YYYY-MM)")
        txns = all_txns()
        sa, sb = compute_analytics(txns, month=a), compute_analytics(txns, month=b)
        amounts_a = {c.category: c.amount for c in sa.categories}
        amounts_b = {c.category: c.amount for c in sb.categories}
        rows = []
        for cat in sorted(set(amounts_a) | set(amounts_b)):
            va, vb = amounts_a.get(cat, 0.0), amounts_b.get(cat, 0.0)
            rows.append({"category": cat, a: va, b: vb, "change": round(vb - va, 2)})
        rows.sort(key=lambda r: abs(r["change"]), reverse=True)
        return {
            "month_a": a,
            "month_b": b,
            "total_spend": {a: sa.total_spend, b: sb.total_spend, "change": round(sb.total_spend - sa.total_spend, 2)},
            "income": {a: sa.income, b: sb.income},
            "by_category": rows,
        }

    def get_recurring(args: dict[str, Any]) -> dict[str, Any]:
        summary = compute_analytics(all_txns(), month=None)
        items = [r.model_dump() for r in summary.recurring]
        monthly = round(sum(r["avg_amount"] for r in items), 2)
        return {"recurring": items, "monthly_total": monthly, "annual_total": round(monthly * 12, 2)}

    def sip_value(args: dict[str, Any]) -> dict[str, Any]:
        monthly = float(args["monthly_amount"])
        years = int(args.get("years") or 10)
        if monthly < 0 or not 1 <= years <= 40:
            raise ValueError("monthly_amount must be >= 0 and years between 1 and 40")
        fv = sip_future_value(monthly, years)
        return {
            "monthly_amount": monthly,
            "years": years,
            "total_invested": round(monthly * 12 * years, 2),
            "future_value": fv,
            "assumption": SIP_ASSUMPTION,
        }

    def calculate(args: dict[str, Any]) -> dict[str, Any]:
        expr = str(args.get("expression", ""))
        return {"expression": expr, "result": safe_calculate(expr)}

    month_prop = {"type": "string", "description": "Month as YYYY-MM. Omit for the latest month with data."}
    return [
        AgentTool(
            name="get_month_summary",
            description=(
                "Totals for one month: income, total spend, investments, net savings and savings rate, the "
                "needs/wants/avoidable split, spend per category (with previous month and trailing average), and "
                "categories that spiked. Also lists which months have data. Start here for most questions."
            ),
            parameters={"type": "object", "properties": {"month": month_prop}},
            fn=get_month_summary,
        ),
        AgentTool(
            name="get_transactions",
            description=(
                "List individual transactions, newest first, filtered by month, category, merchant text, or "
                "direction (debit = money out, credit = money in). Returns the rows and their total amount."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "month": month_prop,
                    "category": {"type": "string", "description": "Exact category name, e.g. 'Food Delivery'."},
                    "merchant": {"type": "string", "description": "Case-insensitive text to match in the merchant."},
                    "direction": {"type": "string", "enum": ["debit", "credit"]},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 60},
                },
            },
            fn=get_transactions,
        ),
        AgentTool(
            name="compare_months",
            description="Compare spend per category between two months (month_b minus month_a), largest changes first.",
            parameters={
                "type": "object",
                "properties": {"month_a": month_prop, "month_b": month_prop},
                "required": ["month_a", "month_b"],
            },
            fn=compare_months,
        ),
        AgentTool(
            name="get_recurring",
            description="Recurring charges and subscriptions seen across months, with monthly and yearly totals.",
            parameters={"type": "object", "properties": {}},
            fn=get_recurring,
        ),
        AgentTool(
            name="sip_future_value",
            description=f"What a monthly SIP grows to after N years, assuming {SIP_ASSUMPTION}.",
            parameters={
                "type": "object",
                "properties": {
                    "monthly_amount": {"type": "number", "minimum": 0},
                    "years": {"type": "integer", "minimum": 1, "maximum": 40},
                },
                "required": ["monthly_amount", "years"],
            },
            fn=sip_value,
        ),
        AgentTool(
            name="calculate",
            description=(
                "Exact arithmetic on numbers you got from other tools, e.g. '1200 + 960' or '(649 * 12)'. "
                "Use it for any sum, difference, ratio or yearly figure you want to quote."
            ),
            parameters={
                "type": "object",
                "properties": {"expression": {"type": "string", "description": "Numbers with + - * / ( )"}},
                "required": ["expression"],
            },
            fn=calculate,
        ),
    ]


# --------------------------------------------------------------------------- number guard
def _walk_numbers(value: Any, out: set[float]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.add(round(float(value), 2))
    elif isinstance(value, dict):
        for v in value.values():
            _walk_numbers(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _walk_numbers(v, out)


def grounded_numbers(steps: Iterable[AgentStep], extra: Iterable[float] = ()) -> set[float]:
    """Every number that appeared in a successful tool result (the only ones the agent may quote)."""
    allowed: set[float] = {round(float(x), 2) for x in extra}
    for step in steps:
        if step.ok:
            _walk_numbers(step.output, allowed)
    return allowed


def ungrounded_amounts(text: str, allowed: set[float]) -> list[str]:
    """Return the ₹ amounts in ``text`` that match no allowed number (allowing rounding and L/k/cr units)."""
    bad: list[str] = []
    for match in AMOUNT_RE.finditer(text):
        num = float(match.group(1).replace(",", ""))
        unit = (match.group(2) or "").lower()
        scale = {"l": 1e5, "lakh": 1e5, "lakhs": 1e5, "k": 1e3, "cr": 1e7, "crore": 1e7}.get(unit, 1.0)
        value = num * scale
        # Rounded figures like "₹9.7 L" are fine if within the rounding of the shown digits.
        tolerance = max(1.0, value * 0.01, (0.05 * scale) if scale > 1 else 0)
        if not any(abs(a - value) <= tolerance for a in allowed):
            bad.append(match.group(0).strip())
    return bad
