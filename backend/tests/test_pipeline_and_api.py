from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from kharcha.agent.coach import (
    answer_coach_question,
    build_pipeline_graph,
    generate_insights,
    validate_grounded_numbers,
)
from kharcha.analytics import compute_analytics, sip_future_value
from kharcha.api import create_app
from kharcha.categorize import categorize_transaction
from kharcha.eval import run_eval
from kharcha.ingest.csv_import import ingest_csv_bytes, ingest_pasted_text
from kharcha.ingest.llm_parser import LLMAlertExtraction, extract_alert
from kharcha.ingest.pipeline import ingest_alert
from kharcha.ingest.seed import seed_demo_data
from kharcha.models import Channel, Direction, RawAlert, Source
from kharcha.store import KharchaStore


class FakeLLM:
    available = True
    provider_name = "fake"

    def __init__(self) -> None:
        self.calls = 0

    def complete_json(self, system: str, user: str, schema, *, role: str = "fast"):
        self.calls += 1
        if schema is LLMAlertExtraction:
            if "425 INR" in user:
                return schema.model_validate(
                    {
                        "is_transaction": True,
                        "amount": "425",
                        "direction": "debit",
                        "channel": "card",
                        "merchant": "UBER",
                        "account_last4": "6712",
                        "ref": None,
                        "occurred_at": "2026-11-30T00:00:00",
                        "confidence": 0.88,
                    }
                )
            if "1850 rupees" in user:
                return schema.model_validate(
                    {
                        "is_transaction": True,
                        "amount": "1850",
                        "direction": "debit",
                        "channel": "other",
                        "merchant": "STAR HEALTH",
                        "account_last4": "2219",
                        "ref": None,
                        "occurred_at": "2026-11-29T00:00:00",
                        "confidence": 0.85,
                    }
                )
            return schema.model_validate({"is_transaction": False})
        # Categorizer fallback
        return schema.model_validate({"category": "Shopping"})

    def complete_text(self, system: str, user: str, *, role: str = "coach") -> str | None:
        return None


def test_regex_skips_llm_when_confident():
    llm = FakeLLM()
    txn = extract_alert(
        "Rs.450.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-01:20:15:32.",
        now=datetime(2026, 12, 2, 12, 0),
        llm=llm,
    )
    assert txn is not None
    assert txn.parser == "regex"
    assert llm.calls == 0


def test_llm_fallback_handles_conversational_alert():
    llm = FakeLLM()
    txn = extract_alert(
        "Paid 425 INR using Kotak Card ending 6712 for Uber trip on Nov 30, 2026.",
        now=datetime(2026, 12, 2, 12, 0),
        llm=llm,
    )
    assert txn is not None
    assert txn.parser == "llm"
    assert txn.amount == Decimal("425")
    assert txn.merchant == "UBER"
    assert llm.calls == 1


def test_store_dedupe_and_remembered_user_category(tmp_path: Path):
    store = KharchaStore(tmp_path / "test.db")

    # SMS and Gmail report the same Swiggy card spend 1 minute apart (no ref)
    r1 = ingest_alert(
        RawAlert(
            source=Source.SMS,
            raw_text="Rs.450.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-01:20:15:32.",
            received_at=datetime(2026, 12, 1, 20, 16, 0),
        ),
        store,
    )
    r2 = ingest_alert(
        RawAlert(
            source=Source.GMAIL,
            raw_text="Dear Customer, INR 450.00 has been spent on your HDFC Bank Credit Card ending 4821 at SWIGGY on 01-12-2026 at 20:15:32.",
            received_at=datetime(2026, 12, 1, 20, 17, 0),
        ),
        store,
    )
    assert r1.status == "created"
    assert r2.status == "deduped"
    assert store.count_transactions() == 1
    assert set(r2.transaction.sources) == {Source.SMS, Source.GMAIL}

    # Same amount > 10 minutes later is NOT deduped
    r3 = ingest_alert(
        RawAlert(
            source=Source.SMS,
            raw_text="Rs.450.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-01:21:30:00.",
            received_at=datetime(2026, 12, 1, 21, 31, 0),
        ),
        store,
    )
    assert r3.status == "created"
    assert store.count_transactions() == 2

    # Fix-a-tag remembers user correction for SWIGGY
    updated = store.update_transaction_category(r1.transaction.id, "Dining & Coffee", remember_merchant=True)
    assert updated is not None and updated.category == "Dining & Coffee"
    cat, _, src = categorize_transaction("SWIGGY", Direction.DEBIT, Channel.CARD, user_rules=store.get_user_rules())
    assert cat == "Dining & Coffee" and src == "user"


def test_sip_math_and_analytics_with_seed(tmp_path: Path):
    # Verify PLAN.md benchmark: ₹4,200/mo @ 12% p.a. over 10 yrs ≈ ₹9.76L
    fv = sip_future_value(4200, 10)
    assert 970_000 <= fv <= 980_000

    store = KharchaStore(tmp_path / "seed.db")
    res = seed_demo_data(store)
    assert res["created"] > 40
    assert res["deduped"] == 1  # Dec Swiggy SMS+Gmail pair

    txns = store.list_transactions(limit=500)
    summary = compute_analytics(txns, month="2026-12")
    assert summary.income == 95000.0
    assert summary.investments == 10000.0
    assert len(summary.recurring) >= 4
    assert any(s.category == "Food Delivery" for s in summary.spikes)
    assert any("12% p.a." in o.assumption for o in summary.sip_opportunities)


def test_coach_grounding_and_graph(tmp_path: Path):
    store = KharchaStore(tmp_path / "coach.db")
    seed_demo_data(store)
    summary = compute_analytics(store.list_transactions(), month="2026-12")

    assert validate_grounded_numbers("You spent ₹4,240 on Food Delivery in 2026-12.", summary)
    assert not validate_grounded_numbers("You spent ₹99,999 on yachts.", summary)

    insights = generate_insights(store, month="2026-12")
    assert len(insights.insights) >= 3
    ans = answer_coach_question("What is my SIP opportunity cost for avoidable spend?", store, month="2026-12")
    assert ans.grounded and "12% p.a." in ans.answer

    graph = build_pipeline_graph(store)
    out = graph.invoke(
        {
            "raw_alerts": [
                RawAlert(
                    source=Source.PASTE,
                    raw_text="Rs.299.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-16:13:00:00.",
                    received_at=datetime(2026, 12, 16, 13, 1, 0),
                )
            ],
            "month": "2026-12",
        }
    )
    assert out["outcomes"][0].status == "created"
    assert len(out["insights"]) >= 3


def test_csv_and_paste_ingestion(tmp_path: Path):
    store = KharchaStore(tmp_path / "import.db")
    pasted = (
        "Sent Rs.250.00 From HDFC Bank A/C *4821 To ZOMATO On 01/12/26 Ref 433512345678\n\n"
        "123456 is your OTP for txn of Rs 1,499.00 at FLIPKART."
    )
    paste_out = ingest_pasted_text(pasted, store, received_at=datetime(2026, 12, 1, 14, 0))
    assert [o.status for o in paste_out] == ["created", "ignored"]

    csv_data = (
        "Date,Narration,Withdrawal,Deposit,Ref\n"
        "02-12-2026,UPI/P2M/433600112233/BLINKIT,1250.00,,433600112233\n"
        "01-12-2026,NEFT-ACME TECH-SALARY,,85000.00,\n"
    ).encode("utf-8")
    csv_out = ingest_csv_bytes(csv_data, store)
    assert len(csv_out) == 2
    assert all(o.status == "created" for o in csv_out)
    assert store.count_transactions() == 3


def test_api_endpoints_with_guest_session(tmp_path: Path):
    store = KharchaStore(tmp_path / "api.db")
    app = create_app(store=store)
    client = TestClient(app)

    assert client.get("/health").status_code == 200
    assert client.get("/transactions").status_code == 401  # sign-in required

    session = client.post("/auth/guest").json()
    headers = {"Authorization": f"Bearer {session['token']}"}
    assert client.post("/seed", headers=headers).json()["created"] > 40

    sms_url = session["user"]["sms_forward_url"]
    sms_path = sms_url[sms_url.index("/ingest/sms/"):]
    ok = client.post(
        sms_path,
        json={"text": "Rs.310.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-16:12:00:00.",
              "received_at": "2026-12-16T12:01:00"},
    )
    assert ok.status_code == 200 and ok.json()["status"] == "created"
    assert client.post("/ingest/sms/not-a-real-token", json={"text": "x"}).status_code == 404

    txns = client.get("/transactions", params={"month": "2026-12"}, headers=headers).json()
    assert len(txns) > 5
    first_id = txns[0]["id"]
    patched = client.patch(f"/transactions/{first_id}/category", json={"category": "Shopping"}, headers=headers)
    assert patched.status_code == 200 and patched.json()["category"] == "Shopping"

    ins = client.get("/insights", params={"month": "2026-12"}, headers=headers)
    assert ins.status_code == 200 and len(ins.json()["insights"]) >= 1
    asked = client.post(
        "/coach/ask", json={"question": "How much did I spend on food delivery?", "month": "2026-12"}, headers=headers
    )
    assert asked.status_code == 200 and asked.json()["grounded"] is True


def test_eval_suite_with_fake_llm():
    report_det = run_eval(use_llm=False)
    assert report_det.non_txn_rejected == report_det.non_txn_alerts
    assert report_det.dedupe_accuracy_pct == 100.0
    assert report_det.amount.accuracy_pct >= 95.0

    report_llm = run_eval(llm=FakeLLM())
    assert report_llm.txn_detected == report_llm.txn_alerts
    assert report_llm.amount.accuracy_pct == 100.0
    assert report_llm.merchant.accuracy_pct == 100.0
    assert report_llm.category.accuracy_pct == 100.0
    assert report_llm.dedupe_accuracy_pct == 100.0


def test_mcp_server_tools(tmp_path: Path, monkeypatch):
    from kharcha import mcp_server

    db_file = tmp_path / "mcp.db"
    monkeypatch.setenv("KHARCHA_DB_PATH", str(db_file))
    seed_demo_data(KharchaStore(db_file))

    txns = mcp_server.list_transactions(month="2026-12", limit=10)
    assert len(txns) > 0
    summary = mcp_server.spend_summary(month="2026-12")
    assert summary["analytics"]["income"] == 95000.0
    ans = mcp_server.ask_coach("What are my recurring subscriptions?", month="2026-12")
    assert ans["grounded"] is True



def test_csv_upi_narration_uses_vpa_as_merchant():
    from kharcha.categorize import normalize_merchant
    from kharcha.ingest.csv_import import _extract_csv_merchant

    merchant = _extract_csv_merchant("UPI-ZOMATO-zomato@hdfcbank-HDFC0000001-123456789012-UPI")
    assert merchant == "zomato@hdfcbank"
    # Same key as the SMS parser's VPA, so remembered corrections apply across sources.
    assert normalize_merchant(merchant) == normalize_merchant("zomato@hdfcbank")
    assert _extract_csv_merchant("SALARY ACME") == "SALARY ACME"
