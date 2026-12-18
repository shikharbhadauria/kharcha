"""Watcher agent: after new transactions arrive, decide whether anything deserves a notification.

Code finds candidate signals (spikes, subscriptions, unusually large payments). With an LLM
configured, an agent reviews them with the read-only data tools and decides what is worth
the user's attention, writing the message itself through ``notify_user``. Every amount in a
notification must come from a tool result, or the tool rejects it. Without an LLM, the top
signals are sent as-is. Dedupe keys stop the same alert from being sent twice.
"""

from __future__ import annotations

import logging
import statistics
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel

from kharcha.agent.tools import build_data_tools, grounded_numbers, ungrounded_amounts
from kharcha.analytics import compute_analytics, format_inr
from kharcha.llm import AgentStep, AgentTool, LLMProvider, get_llm_provider
from kharcha.store import KharchaStore, Notification

log = logging.getLogger("kharcha.watcher")

MAX_NOTIFICATIONS_PER_RUN = 2
SKIP_BUCKETS = {"transfer", "income"}
SKIP_CATEGORIES = {"Investments", "Rent", "Transfers"}


class Signal(BaseModel):
    key: str
    kind: str  # spike | subscriptions | large_payment
    title: str
    body: str
    severity: str
    numbers: dict[str, Any]


class WatcherResult(BaseModel):
    mode: str  # "agent" | "deterministic" | "skipped"
    signals: int
    notifications: list[Notification]


def find_signals(store: KharchaStore) -> list[Signal]:
    txns = store.list_transactions(limit=2000)
    if not txns:
        return []
    summary = compute_analytics(txns, month=None)
    signals: list[Signal] = []

    for spike in summary.spikes[:3]:
        signals.append(
            Signal(
                key=f"spike:{summary.month}:{spike.category}",
                kind="spike",
                title=f"{spike.category} is up {spike.increase_pct:.0f}% this month",
                body=(
                    f"You've spent {format_inr(spike.current_amount)} on {spike.category} in {_month_name(summary.month)}, "
                    f"against a usual {format_inr(spike.baseline_avg)}. That's {format_inr(spike.extra_amount)} extra."
                ),
                severity="warning",
                numbers=spike.model_dump(),
            )
        )

    subs = [r for r in summary.recurring if r.category == "Subscriptions"]
    if subs:
        monthly = round(sum(r.avg_amount for r in subs), 2)
        names = ", ".join(r.merchant for r in subs[:5])
        signals.append(
            Signal(
                key=f"subscriptions:{len(subs)}:{int(monthly)}",
                kind="subscriptions",
                title=f"{len(subs)} subscriptions cost you {format_inr(monthly)} a month",
                body=f"That's {format_inr(round(monthly * 12, 2))} a year across {names}. Still using all of them?",
                severity="info",
                numbers={"count": len(subs), "monthly": monthly, "annual": round(monthly * 12, 2)},
            )
        )

    debits = [t for t in txns if t.direction.value == "debit" and t.bucket.value not in SKIP_BUCKETS
              and t.category not in SKIP_CATEGORIES]
    if len(debits) >= 5:
        median = statistics.median(float(t.amount) for t in debits)
        threshold = max(5000.0, 4 * median)
        newest = max(t.occurred_at for t in txns)
        for t in debits:
            if float(t.amount) >= threshold and t.occurred_at >= newest - timedelta(days=7):
                signals.append(
                    Signal(
                        key=f"large:{t.id}",
                        kind="large_payment",
                        title=f"Large payment: {format_inr(float(t.amount))} to {t.merchant or 'unknown'}",
                        body=(
                            f"On {t.occurred_at:%d %b} you paid {format_inr(float(t.amount))} to "
                            f"{t.merchant or 'an unknown merchant'} ({t.category}), about "
                            f"{float(t.amount) / median:.0f}x your typical payment."
                        ),
                        severity="warning",
                        numbers={"amount": float(t.amount), "median_payment": round(median, 2)},
                    )
                )
    return [s for s in signals if not store.has_notification(s.key)]


WATCHER_SYSTEM = """You are Kharcha's watcher. New transactions just arrived for this user. Your job is
to decide whether anything deserves a notification on their phone, and if so, to write it.

- Call get_signals first. Each signal is something code flagged; you may also look into the data
  with the other tools to judge whether it really matters (e.g. is a spike a one-off? is a large
  payment a known yearly bill?).
- Notify only about things the user would genuinely want to know today. Sending nothing is fine
  and often right. At most 2 notifications.
- Each notification: a short title (under 60 characters) and a 1-2 sentence body with a concrete,
  friendly suggestion. Every ₹ amount must come from a tool result (use calculate for sums).
- Reuse the signal's key when your notification is about that signal.
When done, reply with one line saying what you sent and why."""


def run_watcher(store: KharchaStore, *, llm: LLMProvider | None = None) -> WatcherResult:
    signals = find_signals(store)
    if not signals:
        return WatcherResult(mode="skipped", signals=0, notifications=[])
    provider = llm or get_llm_provider()

    if provider.available:
        sent: list[Notification] = []
        steps_ref: list[AgentStep] = []

        def get_signals(_: dict[str, Any]) -> dict[str, Any]:
            return {"signals": [s.model_dump() for s in signals]}

        def notify_user(args: dict[str, Any]) -> dict[str, Any]:
            if len(sent) >= MAX_NOTIFICATIONS_PER_RUN:
                raise ValueError("Notification limit reached for this run.")
            title, body = str(args.get("title", "")).strip(), str(args.get("body", "")).strip()
            if not title or not body:
                raise ValueError("title and body are required")
            allowed = grounded_numbers(steps_ref, extra=[n for s in signals for n in _numbers(s.numbers)])
            bad = ungrounded_amounts(f"{title} {body}", allowed)
            if bad:
                raise ValueError(f"Rejected: {', '.join(bad)} not found in any tool result. Fix the amounts.")
            key = str(args.get("key") or f"agent:{title.lower()}")
            note = store.add_notification(
                key=key, title=title, body=body, severity=str(args.get("severity") or "info"), source="watcher"
            )
            if note is None:
                return {"status": "already_sent"}
            sent.append(note)
            return {"status": "sent", "id": note.id}

        data_tools = build_data_tools(store)
        tools = [
            AgentTool(
                name="get_signals",
                description="Things code flagged in the user's latest transactions (spikes, subscriptions, large payments).",
                parameters={"type": "object", "properties": {}},
                fn=get_signals,
            ),
            *[_recording(t, steps_ref) for t in data_tools],
            AgentTool(
                name="notify_user",
                description="Send the user one notification. Amounts must come from tool results.",
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "maxLength": 80},
                        "body": {"type": "string", "maxLength": 400},
                        "severity": {"type": "string", "enum": ["info", "warning", "opportunity", "positive"]},
                        "key": {"type": "string", "description": "The signal key this is about, if any."},
                    },
                    "required": ["title", "body"],
                },
                fn=notify_user,
            ),
        ]
        try:
            provider.run_agent(WATCHER_SYSTEM, "New transactions were just synced. Review and decide.", tools,
                               role="coach")
            return WatcherResult(mode="agent", signals=len(signals), notifications=sent)
        except Exception:  # provider/network failure: fall back to rule-based notifications
            log.exception("watcher agent failed; using deterministic notifications")

    sent = []
    for sig in signals[:MAX_NOTIFICATIONS_PER_RUN]:
        note = store.add_notification(key=sig.key, title=sig.title, body=sig.body, severity=sig.severity,
                                      source="watcher")
        if note:
            sent.append(note)
    return WatcherResult(mode="deterministic", signals=len(signals), notifications=sent)


def _month_name(month: str) -> str:
    try:
        return datetime.strptime(month, "%Y-%m").strftime("%B")
    except ValueError:
        return month


def _numbers(values: dict[str, Any]) -> list[float]:
    return [float(v) for v in values.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _recording(tool: AgentTool, steps: list[AgentStep]) -> AgentTool:
    """Wrap a data tool so notify_user can check amounts against what was actually looked up."""

    def call(args: dict[str, Any]) -> Any:
        out = tool.fn(args)
        steps.append(AgentStep(tool=tool.name, input=args, ok=True, output=out))
        return out

    return AgentTool(name=tool.name, description=tool.description, parameters=tool.parameters, fn=call)
