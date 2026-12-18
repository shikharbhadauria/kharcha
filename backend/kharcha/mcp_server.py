"""MCP server exposing Kharcha spending data and coach tools."""

from __future__ import annotations

try:  # mcp >= 2.0 renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

from kharcha.agent.coach import answer_coach_question, generate_insights
from kharcha.store import KharchaStore

mcp = MCPServer("kharcha")


def _store() -> KharchaStore:
    return KharchaStore()


@mcp.tool()
def list_transactions(
    month: str | None = None,
    category: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """List parsed transactions filtered by month (YYYY-MM) and/or category."""
    txns = _store().list_transactions(month=month, category=category, limit=limit)
    return [t.model_dump(mode="json") for t in txns]


@mcp.tool()
def spend_summary(month: str | None = None) -> dict:
    """Return computed monthly totals, category breakdown, recurring charges, spikes, and SIP math."""
    resp = generate_insights(_store(), month=month)
    return resp.model_dump(mode="json")


@mcp.tool()
def ask_coach(question: str, month: str | None = None) -> dict:
    """Ask the Kharcha AI coach a question grounded in your computed spending analytics."""
    ans = answer_coach_question(question, _store(), month=month)
    return ans.model_dump(mode="json")


if __name__ == "__main__":
    mcp.run()
