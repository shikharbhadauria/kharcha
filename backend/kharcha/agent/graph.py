"""Lightweight LangGraph-compatible state graph for extract -> categorize -> analyze -> coach."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict

from kharcha.analytics import AnalyticsSummary
from kharcha.models import IngestOutcome, RawAlert

START = "__start__"
END = "__end__"


class KharchaAgentState(TypedDict, total=False):
    raw_alerts: list[RawAlert]
    outcomes: list[IngestOutcome]
    month: str | None
    analytics: AnalyticsSummary
    insights: list[dict[str, Any]]
    question: str | None
    answer: str | None


class CompiledGraph:
    def __init__(
        self,
        nodes: dict[str, Callable[[dict[str, Any]], dict[str, Any]]],
        edges: dict[str, str],
    ) -> None:
        self._nodes = nodes
        self._edges = edges

    def invoke(self, initial_state: dict[str, Any]) -> dict[str, Any]:
        state = dict(initial_state)
        current = self._edges.get(START, END)
        steps = 0
        while current != END:
            if steps > 32:
                raise RuntimeError("Cycle detected in agent graph")
            node_fn = self._nodes[current]
            updates = node_fn(state)
            if updates:
                state.update(updates)
            current = self._edges.get(current, END)
            steps += 1
        return state


class StateGraph:
    """Minimal StateGraph matching LangGraph's compile/invoke API."""

    def __init__(self, _state_schema: type[Any]) -> None:
        self._nodes: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
        self._edges: dict[str, str] = {}

    def add_node(self, name: str, fn: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self._nodes[name] = fn

    def add_edge(self, src: str, dst: str) -> None:
        self._edges[src] = dst

    def compile(self) -> CompiledGraph:
        return CompiledGraph(self._nodes, self._edges)
