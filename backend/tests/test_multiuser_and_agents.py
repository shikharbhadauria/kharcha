"""Multi-user isolation, auth, sync/cron, and the tool-using coach/watcher agents.

Runs against SQLite always, and also against Postgres when KHARCHA_TEST_DATABASE_URL is set.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kharcha import auth
from kharcha.agent.coach import answer_coach_question
from kharcha.agent.tools import build_data_tools, safe_calculate, ungrounded_amounts
from kharcha.agent.watcher import find_signals, run_watcher
from kharcha.api import create_app
from kharcha.db import Database
from kharcha.ingest.seed import seed_demo_data
from kharcha.llm import AgentRun, AgentStep, AgentTool
from kharcha.store import KharchaStore, UserStore

PG_URL = os.getenv("KHARCHA_TEST_DATABASE_URL", "").strip()


@pytest.fixture(params=["sqlite"] + (["postgres"] if PG_URL else []))
def database(request, tmp_path: Path):
    if request.param == "sqlite":
        db = Database(tmp_path / "multi.db")
        yield db
        return
    db = Database(PG_URL)
    yield db
    with db.connect() as conn:  # tests create random user ids; clean up everything they touched
        for table in ("transactions", "merchant_rules", "ingest_logs", "gmail_seen", "notifications", "users"):
            conn.execute(f"DELETE FROM {table}")
    db.close()


def _guest(client: TestClient) -> tuple[dict[str, str], dict[str, Any]]:
    session = client.post("/auth/guest").json()
    return {"Authorization": f"Bearer {session['token']}"}, session["user"]


# --------------------------------------------------------------------------- isolation
def test_users_cannot_see_or_edit_each_others_data(database):
    client = TestClient(create_app(db=database))
    alice, _ = _guest(client)
    bob, _ = _guest(client)

    assert client.post("/seed", headers=alice).json()["created"] > 40
    assert client.get("/transactions", headers=bob).json() == []
    assert client.get("/analytics", headers=bob).json()["txn_count"] == 0

    alice_txn = client.get("/transactions", headers=alice).json()[0]
    resp = client.patch(f"/transactions/{alice_txn['id']}/category", json={"category": "Shopping"}, headers=bob)
    assert resp.status_code == 404

    # Bob's remembered rule must not leak into Alice's categorisation
    client.post("/ingest/paste", json={"raw_text": "Rs.199.00 spent on HDFC Bank Card x1111 at NEWSHOP on 2026-12-10:10:00:00."}, headers=bob)
    bob_txn = client.get("/transactions", headers=bob).json()[0]
    client.patch(f"/transactions/{bob_txn['id']}/category", json={"category": "Health"}, headers=bob)
    client.post("/ingest/paste", json={"raw_text": "Rs.250.00 spent on HDFC Bank Card x2222 at NEWSHOP on 2026-12-11:10:00:00."}, headers=alice)
    alice_newshop = client.get("/transactions", params={"q": "NEWSHOP"}, headers=alice).json()[0]
    assert alice_newshop["category"] != "Health"

    # Deleting Bob leaves Alice untouched
    assert client.delete("/me", headers=bob).json()["status"] == "deleted"
    assert client.get("/me", headers=bob).status_code == 401
    assert len(client.get("/transactions", headers=alice).json()) > 40


def test_session_tokens_are_tamper_proof_and_expire(monkeypatch):
    token = auth.issue_session("user-1")
    assert auth.session_user_id(token) == "user-1"
    raw, sig = token.rsplit(".", 1)
    assert auth.session_user_id(raw + "." + sig[:-2] + "AA") is None
    assert auth.verify(token, purpose="oauth_state") is None  # purpose-bound
    expired = auth.sign({"uid": "user-1"}, ttl=-5, purpose="session")
    assert auth.session_user_id(expired) is None
    assert auth.decrypt(auth.encrypt("refresh-abc")) == "refresh-abc"

    monkeypatch.setenv("KHARCHA_ENV", "production")
    monkeypatch.delenv("KHARCHA_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError):
        auth.issue_session("user-1")


def test_google_callback_links_gmail_and_signs_in(database, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    monkeypatch.setattr(auth, "exchange_code", lambda code: {
        "access_token": "at", "refresh_token": "rt-123",
        "scope": f"openid email {auth.GMAIL_READONLY_SCOPE}",
    })
    monkeypatch.setattr(auth, "fetch_userinfo", lambda at: {"sub": "g-1", "email": "a@example.com", "name": "A",
                                                             "email_verified": True})
    client = TestClient(create_app(db=database), follow_redirects=False)

    state = auth.sign({"mode": "login", "uid": None}, ttl=60, purpose="oauth_state")
    resp = client.get("/auth/google/callback", params={"code": "c", "state": state})
    assert resp.status_code in (302, 307) and "#token=" in resp.headers["location"]
    token = resp.headers["location"].split("#token=")[1].split("&")[0]
    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/me", headers=headers).json()
    assert me["email"] == "a@example.com" and me["gmail_connected"] is False

    gstate = auth.sign({"mode": "gmail", "uid": me["id"]}, ttl=60, purpose="oauth_state")
    resp = client.get("/auth/google/callback", params={"code": "c", "state": gstate})
    assert "gmail=connected" in resp.headers["location"]
    assert client.get("/me", headers=headers).json()["gmail_connected"] is True
    enc = UserStore(database).get_gmail_token_enc(me["id"])
    assert enc and "rt-123" not in enc and auth.decrypt(enc) == "rt-123"  # stored encrypted

    bad = client.get("/auth/google/callback", params={"code": "c", "state": "forged.state"})
    assert "error=invalid_state" in bad.headers["location"]


def test_cron_sync_requires_secret_and_syncs_gmail_users(database, monkeypatch):
    from kharcha import api as api_mod

    monkeypatch.setenv("CRON_SECRET", "cron-s3cret")
    monkeypatch.setattr(auth, "refresh_access_token", lambda rt: "access")
    calls: list[str] = []

    def fake_sync(store, *, access_token, **_):
        calls.append(store.user_id)
        seed_demo_data(store)
        from kharcha.ingest.gmail import GmailSyncResult
        return GmailSyncResult(configured=True, fetched=1, created=47, message="ok")

    monkeypatch.setattr(api_mod, "sync_gmail_alerts", fake_sync)
    users = UserStore(database)
    connected = users.create(email=f"{uuid.uuid4().hex}@x.com")
    users.set_gmail(connected.id, refresh_token_enc=auth.encrypt("rt"), gmail_email="x@x.com")
    users.create(is_guest=True)

    client = TestClient(create_app(db=database))
    assert client.post("/cron/sync-all").status_code == 401
    assert client.post("/cron/sync-all", headers={"X-Cron-Secret": "nope"}).status_code == 401
    out = client.post("/cron/sync-all", headers={"X-Cron-Secret": "cron-s3cret"}).json()
    assert out["users"] == 1 and calls == [connected.id] and out["errors"] == 0
    assert out["notifications"] >= 1  # watcher ran after the sync


# --------------------------------------------------------------------------- agent tools + guard
def test_calculator_is_safe():
    assert safe_calculate("649 * 12") == 7788.0
    assert safe_calculate("(1,200 + 960) / 2") == 1080.0
    for evil in ("__import__('os')", "2 ** 999999", "open('x')", "a + 1"):
        with pytest.raises(ValueError):
            safe_calculate(evil)


def test_number_guard_accepts_tool_numbers_and_rounding():
    allowed = {7788.0, 970093.45, 649.0}
    assert ungrounded_amounts("Netflix is ₹649/mo, ₹7,788 a year, or ₹9.7 L in 10 years.", allowed) == []
    assert ungrounded_amounts("You spent ₹12,345 on food.", allowed) == ["₹12,345"]


def test_data_tools_are_bound_to_one_user(database):
    users = UserStore(database)
    a, b = users.create(is_guest=True), users.create(is_guest=True)
    seed_demo_data(KharchaStore(database, user_id=a.id))
    tools_b = {t.name: t for t in build_data_tools(KharchaStore(database, user_id=b.id))}
    assert tools_b["get_transactions"].fn({})["count"] == 0
    for tool in tools_b.values():  # no schema lets the model pick a user
        assert "user" not in str(tool.parameters).lower()
    tools_a = {t.name: t for t in build_data_tools(KharchaStore(database, user_id=a.id))}
    assert tools_a["get_month_summary"].fn({"month": "2026-12"})["income"] == 95000.0
    cmp = tools_a["compare_months"].fn({"month_a": "2026-11", "month_b": "2026-12"})
    assert cmp["by_category"][0]["change"] != 0
    with pytest.raises(ValueError):
        tools_a["get_month_summary"].fn({"month": "December"})


class ScriptedAgentLLM:
    """Fake provider that drives run_agent like a model would: call tools, then answer."""

    available = True
    provider_name = "scripted"

    def __init__(self, plan: list[tuple[str, dict[str, Any]]], answers: list[str]) -> None:
        self.plan, self.answers = plan, answers
        self.feedback: list[str] = []

    def complete_json(self, *a, **k):
        return None

    def complete_text(self, *a, **k):
        return None

    def run_agent(self, system, user, tools: list[AgentTool], *, role="coach", max_steps=8, validate=None):
        by_name = {t.name: t for t in tools}
        steps: list[AgentStep] = []
        for name, args in self.plan:
            steps.append(AgentStep(tool=name, input=args, ok=True, output=by_name[name].fn(args)))
        for i, answer in enumerate(self.answers):
            fb = validate(answer, steps) if validate else None
            if not fb:
                return AgentRun(text=answer, steps=steps)
            self.feedback.append(fb)
        return AgentRun(text=self.answers[-1], steps=steps, stop="invalid")


def test_coach_agent_answers_from_tools_and_self_corrects(tmp_path: Path):
    store = KharchaStore(tmp_path / "coach_agent.db")
    seed_demo_data(store)
    llm = ScriptedAgentLLM(
        plan=[("get_month_summary", {"month": "2026-12"}), ("calculate", {"expression": "1200 + 960"})],
        answers=[
            "You spent ₹99,999 on food delivery.",  # invented -> rejected with feedback
            "Food delivery jumped; two Zomato/Swiggy orders alone came to ₹2,160 this month.",
        ],
    )
    ans = answer_coach_question("Why is food delivery high?", store, month="2026-12", llm=llm)
    assert ans.mode == "agent" and "₹2,160" in ans.answer
    assert [s.tool for s in ans.steps] == ["get_month_summary", "calculate"]
    assert llm.feedback and "₹99,999" in llm.feedback[0]

    stubborn = ScriptedAgentLLM(plan=[("get_month_summary", {})], answers=["₹1 crore lost!", "₹42,42,424 gone"])
    fallback = answer_coach_question("How am I doing?", store, month="2026-12", llm=stubborn)
    assert fallback.mode == "deterministic"  # never ships an ungrounded number


def test_watcher_deterministic_notifies_once(database):
    users = UserStore(database)
    st = KharchaStore(database, user_id=users.create(is_guest=True).id)
    seed_demo_data(st)
    kinds = {s.kind for s in find_signals(st)}
    assert "spike" in kinds and "subscriptions" in kinds

    first = run_watcher(st, llm=_NoLLM())
    assert first.mode == "deterministic" and 1 <= len(first.notifications) <= 2
    again = run_watcher(st, llm=_NoLLM())
    assert {n.id for n in again.notifications}.isdisjoint({n.id for n in first.notifications})
    assert len(st.list_notifications()) == len(first.notifications) + len(again.notifications)


def test_watcher_agent_notify_tool_rejects_invented_amounts(database):
    users = UserStore(database)
    st = KharchaStore(database, user_id=users.create(is_guest=True).id)
    seed_demo_data(st)
    results: list[Any] = []

    class WatcherLLM(ScriptedAgentLLM):
        def run_agent(self, system, user, tools, **kw):
            by_name = {t.name: t for t in tools}
            signals = by_name["get_signals"].fn({})["signals"]
            spike = next(s for s in signals if s["kind"] == "spike")
            for args in (
                {"title": "Food spike", "body": "You spent ₹55,555 on food!", "key": spike["key"]},
                {"title": "Food delivery is up", "body": f"₹{spike['numbers']['current_amount']:,.0f} this month.",
                 "key": spike["key"], "severity": "warning"},
            ):
                try:
                    results.append(by_name["notify_user"].fn(args))
                except ValueError as exc:
                    results.append(str(exc))
            return AgentRun(text="sent 1")

    out = run_watcher(st, llm=WatcherLLM([], []))
    assert out.mode == "agent"
    assert "Rejected" in results[0] and results[1]["status"] == "sent"
    assert [n.title for n in st.list_notifications()] == ["Food delivery is up"]


class _NoLLM:
    available = False
    provider_name = "none"


def test_notifications_api(database):
    client = TestClient(create_app(db=database))
    headers, _ = _guest(client)
    client.post("/seed", headers=headers)
    notes = client.get("/notifications", headers=headers).json()
    assert notes and all(not n["read"] for n in notes)
    assert client.get("/me", headers=headers).json()["unread_notifications"] == len(notes)
    client.post("/notifications/read", headers=headers)
    assert client.get("/me", headers=headers).json()["unread_notifications"] == 0


# --------------------------------------------------------------------------- provider loops (mocked HTTP/SDK)
def _echo_tool(calls: list[dict[str, Any]]) -> AgentTool:
    def fn(args: dict[str, Any]) -> dict[str, Any]:
        calls.append(args)
        return {"total": 2160.0}

    return AgentTool(name="lookup", description="d", parameters={"type": "object", "properties": {}}, fn=fn)


def test_openai_compatible_agent_loop(monkeypatch):
    import json as _json

    import httpx

    from kharcha.llm import OpenAICompatibleProvider

    sent: list[dict[str, Any]] = []
    replies = [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": '{"x": 1}'}}]},
        {"role": "assistant", "content": "It was ₹9,999."},
        {"role": "assistant", "content": "It was ₹2,160."},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(_json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": replies[len(sent) - 1]}]})

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    calls: list[dict[str, Any]] = []
    provider = OpenAICompatibleProvider(api_key="k", base_url="https://example.test/v1")

    def validate(text, steps):
        return None if "2,160" in text else "use the tool number"

    run = provider.run_agent("sys", "q", [_echo_tool(calls)], validate=validate)
    assert run.text == "It was ₹2,160." and run.stop == "end_turn" and calls == [{"x": 1}]
    assert sent[0]["tools"][0]["function"]["name"] == "lookup"
    assert sent[1]["messages"][-1] == {"role": "tool", "tool_call_id": "c1", "content": '{"total": 2160.0}'}
    assert sent[2]["messages"][-1] == {"role": "user", "content": "use the tool number"}


def test_anthropic_agent_loop_uses_fallbacks_and_echoes_content():
    from types import SimpleNamespace as NS

    from kharcha.llm import FALLBACK_BETA, AnthropicProvider

    provider = AnthropicProvider(api_key="k")
    requests: list[dict[str, Any]] = []
    responses = [
        NS(stop_reason="tool_use", content=[NS(type="thinking", thinking=""),
                                            NS(type="tool_use", id="tu1", name="lookup", input={"x": 2})]),
        NS(stop_reason="end_turn", content=[NS(type="text", text="Total ₹2,160.")]),
    ]

    def create(**kwargs):
        requests.append(kwargs)
        return responses[len(requests) - 1]

    provider._client = NS(beta=NS(messages=NS(create=create)), messages=NS(create=create))
    calls: list[dict[str, Any]] = []
    run = provider.run_agent("sys", "q", [_echo_tool(calls)])
    assert run.text == "Total ₹2,160." and [s.tool for s in run.steps] == ["lookup"]
    first = requests[0]
    assert first["model"] == "claude-opus-5-5" and first["betas"] == [FALLBACK_BETA] and first["fallbacks"] == "default"
    assert first["output_config"] == {"effort": "medium"} and "temperature" not in first
    second_msgs = requests[1]["messages"]
    assert second_msgs[1]["content"] is responses[0].content  # thinking + tool_use echoed unchanged
    assert second_msgs[2]["content"][0] == {"type": "tool_result", "tool_use_id": "tu1",
                                            "content": '{"total": 2160.0}', "is_error": False}

    refused = AnthropicProvider(api_key="k")
    refused._client = NS(beta=NS(messages=NS(create=lambda **k: NS(stop_reason="refusal", content=[]))))
    assert refused.run_agent("s", "q", []).stop == "refusal"
