from datetime import datetime
from decimal import Decimal

import pytest

from kharcha.ingest.parser import parse_alert
from kharcha.models import Channel, Direction

NOW = datetime(2026, 12, 2, 12, 0)

# Synthetic alerts modelled on common Indian bank formats (no real account data).
CASES = [
    (
        "INR 1,299.00 spent on ICICI Bank Card XX4455 on 01-Dec-26 at AMAZON PAY. Avl Lmt: INR 50,000",
        dict(amount="1299.00", direction=Direction.DEBIT, merchant="AMAZON PAY", channel=Channel.CARD,
             account_last4="4455", date=datetime(2026, 12, 1)),
    ),
    (
        "Rs.450.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-01:20:15:32. Not You? Call 18002586161",
        dict(amount="450.00", direction=Direction.DEBIT, merchant="SWIGGY", channel=Channel.CARD,
             account_last4="4821", date=datetime(2026, 12, 1, 20, 15, 32)),
    ),
    (
        "Sent Rs.250.00 From HDFC Bank A/C *4821 To ZOMATO On 01/12/26 Ref 433512345678 Not You? Call 18002586161/SMS BLOCK UPI to 7308080808",
        dict(amount="250.00", direction=Direction.DEBIT, merchant="ZOMATO", ref="433512345678",
             account_last4="4821", date=datetime(2026, 12, 1)),
    ),
    (
        "ICICI Bank Acct XX739 debited for Rs 1,299.00 on 01-Dec-26; AMAZON PAY credited. UPI:433512345679. Call 18002662 for dispute. SMS BLOCK 739 to 9215676766.",
        dict(amount="1299.00", direction=Direction.DEBIT, merchant="AMAZON PAY", ref="433512345679",
             account_last4="739", channel=Channel.UPI, date=datetime(2026, 12, 1)),
    ),
    (
        "Dear UPI user A/C X5512 debited by 120.0 on date 01Dec26 trf to UBER INDIA Refno 433512345680. If not u? call 1800111109. -SBI",
        dict(amount="120.0", direction=Direction.DEBIT, merchant="UBER INDIA", ref="433512345680",
             account_last4="5512", channel=Channel.UPI, date=datetime(2026, 12, 1)),
    ),
    (
        "INR 2,500.00 debited from A/c no. XX3301 on 01-12-2026 at 18:30:11 IST. Info- UPI/P2M/433512345681/BLINKIT. Avl Bal- INR 41,220.50 -Axis Bank",
        dict(amount="2500.00", direction=Direction.DEBIT, merchant="BLINKIT", ref="433512345681",
             account_last4="3301", channel=Channel.UPI, date=datetime(2026, 12, 1, 18, 30, 11)),
    ),
    (
        "Rs 85,000.00 credited to A/c XX4821 on 01-12-26 by NEFT-ACME TECH PVT LTD-SALARY NOV. Avl Bal Rs 1,02,340.00",
        dict(amount="85000.00", direction=Direction.CREDIT, channel=Channel.NETBANKING,
             account_last4="4821", date=datetime(2026, 12, 1)),
    ),
    (
        "Rs.500.00 credited to HDFC Bank A/c XX4821 on 30-11-26 from VPA friend.name@okicici (UPI Ref No 433412345600)",
        dict(amount="500.00", direction=Direction.CREDIT, merchant="friend.name@okicici",
             ref="433412345600", channel=Channel.UPI, date=datetime(2026, 11, 30)),
    ),
    (
        "Rs.2000.00 withdrawn at ATM S1ANBG12 on 29-11-26 from A/c XX4821. Avl bal Rs 40,000",
        dict(amount="2000.00", direction=Direction.DEBIT, channel=Channel.ATM),
    ),
]


@pytest.mark.parametrize("text,expected", CASES)
def test_parses_known_formats(text, expected):
    txn = parse_alert(text, now=NOW)
    assert txn is not None, text
    assert txn.amount == Decimal(expected["amount"])
    assert txn.direction == expected["direction"]
    for field in ("merchant", "ref", "account_last4", "channel"):
        if field in expected:
            assert getattr(txn, field) == expected[field], field
    if "date" in expected:
        assert txn.occurred_at == expected["date"]


@pytest.mark.parametrize(
    "text",
    [
        "123456 is your OTP for txn of Rs 1,499.00 at FLIPKART. Do not share it with anyone.",
        "Your A/c XX4821 will be debited Rs 199 on 05-12-26 towards NETFLIX e-mandate.",
        "Your HDFC Bank Credit Card bill of Rs 12,400 is due on 10-12-26.",
        "PAYEE has requested money of Rs 300 from you on UPI. Pay via app.",
        "Txn of Rs 999.00 on your card x4821 at MYNTRA was declined due to insufficient limit.",
        "Hi! Get flat 50% off on your next order. Use code SAVE50.",
    ],
)
def test_ignores_non_transactions(text):
    assert parse_alert(text, now=NOW) is None


def test_balance_amount_is_not_the_transaction_amount():
    txn = parse_alert("Avl Bal Rs 50,000. Rs 300 debited from A/c XX1111 to CHAI POINT on 01-12-26", now=NOW)
    assert txn is not None and txn.amount == Decimal("300")
