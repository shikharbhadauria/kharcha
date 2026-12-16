"""Synthetic 3-month seed alerts for demoing trends, spikes, subscriptions, and SIP coaching."""

from __future__ import annotations

from datetime import datetime

from kharcha.ingest.pipeline import ingest_alert
from kharcha.llm import LLMProvider
from kharcha.models import RawAlert, Source
from kharcha.store import KharchaStore

# 3 months (Oct, Nov, Dec 2026) of realistic synthetic Indian bank/UPI/card alerts.
# Deliberately includes:
# - Regular salary & rent & SIP investments
# - Recurring monthly subscriptions (Netflix, Spotify, YouTube Premium, Cult.fit, Airtel)
# - A Food Delivery spike in Dec 2026 (Swiggy/Zomato) vs Oct/Nov baseline
# - One SMS + Gmail duplicate pair to demonstrate cross-channel dedupe
DEMO_ALERTS: list[tuple[Source, str, str]] = [
    # --- October 2026 ---
    (Source.SEED, "2026-10-01T10:00:00", "Rs 95,000.00 credited to A/c XX4821 on 01-10-26 by NEFT-ACME TECH PVT LTD-SALARY OCT. Avl Bal Rs 1,22,000.00"),
    (Source.SEED, "2026-10-03T10:15:00", "Rs.24,000.00 transferred from A/c XX4821 to LANDLORD SHARMA on 03-10-26 via IMPS Ref 427600112201."),
    (Source.SEED, "2026-10-05T09:10:00", "INR 10,000.00 debited from A/c no. XX3301 on 05-10-2026 at 09:10:00. Info- UPI/P2M/427811223301/ZERODHA BROKING. -Axis Bank"),
    (Source.SEED, "2026-10-06T14:20:00", "YES BANK: INR 649.00 spent on Credit Card XX2219 at NETFLIX COM on 06-10-2026 14:20:00."),
    (Source.SEED, "2026-10-08T11:00:00", "Sent Rs.199.00 From HDFC Bank A/C *4821 To SPOTIFY INDIA On 08/10/26 Ref 428199887701."),
    (Source.SEED, "2026-10-10T18:30:00", "INR 2,200.00 debited from A/c no. XX3301 on 10-10-2026 at 18:30:00. Info- UPI/P2M/428312345601/BLINKIT. -Axis Bank"),
    (Source.SEED, "2026-10-11T11:10:00", "Rs.1,580.00 debited from A/c XX3301 on 11-10-26 to BESCOM ELECTRICITY Ref 428477889901."),
    (Source.SEED, "2026-10-12T09:05:00", "IDFC FIRST Bank: A/c XX6104 debited by INR 999.00 on 12-10-26 at 09:05 to AIRTEL PAYMENTS Ref 428511223301."),
    (Source.SEED, "2026-10-14T20:15:00", "Rs.420.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-10-14:20:15:00."),
    (Source.SEED, "2026-10-16T09:30:00", "Dear UPI user A/C X5512 debited by 280.0 on date 16Oct26 trf to UBER INDIA Refno 428912345601. -SBI"),
    (Source.SEED, "2026-10-18T14:00:00", "Sent Rs.299.00 From HDFC Bank A/C *4821 To YOUTUBE PREMIUM On 18/10/26 Ref 429199881101."),
    (Source.SEED, "2026-10-20T21:10:00", "Sent Rs.480.00 From HDFC Bank A/C *4821 To ZOMATO On 20/10/26 Ref 429312345601."),
    (Source.SEED, "2026-10-22T19:00:00", "INR 1,950.00 spent on ICICI Credit Card XX9901 at BIGBASKET on 22-Oct-26."),
    (Source.SEED, "2026-10-24T17:10:00", "Rs.340.00 debited from A/c XX3301 to BLUE TOKAI COFFEE on 24-10-26 Ref 429711229901."),
    (Source.SEED, "2026-10-26T16:40:00", "Rs.520.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-10-26:16:40:00."),

    # --- November 2026 ---
    (Source.SEED, "2026-11-01T10:00:00", "Rs 95,000.00 credited to A/c XX4821 on 01-11-26 by NEFT-ACME TECH PVT LTD-SALARY NOV. Avl Bal Rs 1,45,000.00"),
    (Source.SEED, "2026-11-03T10:15:00", "Rs.24,000.00 transferred from A/c XX4821 to LANDLORD SHARMA on 03-11-26 via IMPS Ref 430700112202."),
    (Source.SEED, "2026-11-05T09:10:00", "INR 10,000.00 debited from A/c no. XX3301 on 05-11-2026 at 09:10:00. Info- UPI/P2M/430911223302/ZERODHA BROKING. -Axis Bank"),
    (Source.SEED, "2026-11-06T14:20:00", "YES BANK: INR 649.00 spent on Credit Card XX2219 at NETFLIX COM on 06-11-2026 14:20:00."),
    (Source.SEED, "2026-11-08T11:00:00", "Sent Rs.199.00 From HDFC Bank A/C *4821 To SPOTIFY INDIA On 08/11/26 Ref 431299887702."),
    (Source.SEED, "2026-11-09T18:30:00", "INR 2,400.00 debited from A/c no. XX3301 on 09-11-2026 at 18:30:00. Info- UPI/P2M/431312345602/BLINKIT. -Axis Bank"),
    (Source.SEED, "2026-11-11T11:10:00", "Rs.1,720.00 debited from A/c XX3301 on 11-11-26 to BESCOM ELECTRICITY Ref 431577889902."),
    (Source.SEED, "2026-11-12T09:05:00", "IDFC FIRST Bank: A/c XX6104 debited by INR 999.00 on 12-11-26 at 09:05 to AIRTEL PAYMENTS Ref 431611223302."),
    (Source.SEED, "2026-11-14T20:15:00", "Rs.590.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-11-14:20:15:00."),
    (Source.SEED, "2026-11-15T17:45:00", "ICICI Bank Acct XX739 debited for Rs 2,899.00 on 15-Nov-26; AMAZON PAY credited. UPI:431912345602."),
    (Source.SEED, "2026-11-17T09:30:00", "Dear UPI user A/C X5512 debited by 340.0 on date 17Nov26 trf to UBER INDIA Refno 432112345602. -SBI"),
    (Source.SEED, "2026-11-18T14:00:00", "Sent Rs.299.00 From HDFC Bank A/C *4821 To YOUTUBE PREMIUM On 18/11/26 Ref 432299881102."),
    (Source.SEED, "2026-11-20T21:10:00", "Sent Rs.610.00 From HDFC Bank A/C *4821 To ZOMATO On 20/11/26 Ref 432412345602."),
    (Source.SEED, "2026-11-23T19:00:00", "INR 2,100.00 spent on ICICI Credit Card XX9901 at BIGBASKET on 23-Nov-26."),
    (Source.SEED, "2026-11-25T16:10:00", "Rs.680.00 debited from A/c XX3301 to APOLLO PHARMACY on 25-11-26 Ref 432955667702."),
    (Source.SEED, "2026-11-28T13:20:00", "Sent Rs.1,120.00 from SBI A/c X5512 to VPA bookmyshow@axisbank on 28-11-26 Ref 433298761202."),

    # --- December 2026 (current month with Food Delivery spike + cross-channel dedupe pair) ---
    (Source.SEED, "2026-12-01T10:00:00", "Rs 95,000.00 credited to A/c XX4821 on 01-12-26 by NEFT-ACME TECH PVT LTD-SALARY DEC. Avl Bal Rs 1,68,000.00"),
    (Source.SEED, "2026-12-03T10:15:00", "Rs.24,000.00 transferred from A/c XX4821 to LANDLORD SHARMA on 03-12-26 via IMPS Ref 433700112203."),
    (Source.SEED, "2026-12-04T09:10:00", "INR 10,000.00 debited from A/c no. XX3301 on 04-12-2026 at 09:10:00. Info- UPI/P2M/433811223303/ZERODHA BROKING. -Axis Bank"),
    (Source.SEED, "2026-12-05T14:20:00", "YES BANK: INR 649.00 spent on Credit Card XX2219 at NETFLIX COM on 05-12-2026 14:20:00."),
    (Source.SEED, "2026-12-06T20:16:00", "Rs.890.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-06:20:15:32. Not You? Call 18002586161"),
    # Duplicate Gmail alert for the same Swiggy order (should dedupe!)
    (Source.GMAIL, "2026-12-06T20:17:05", "Dear Customer, INR 890.00 has been spent on your HDFC Bank Credit Card ending 4821 at SWIGGY on 06-12-2026 at 20:15:32."),
    (Source.SEED, "2026-12-07T11:00:00", "Sent Rs.199.00 From HDFC Bank A/C *4821 To SPOTIFY INDIA On 07/12/26 Ref 434199887703."),
    (Source.SEED, "2026-12-08T18:30:00", "INR 2,650.00 debited from A/c no. XX3301 on 08-12-2026 at 18:30:00. Info- UPI/P2M/434212345603/BLINKIT. -Axis Bank"),
    (Source.SEED, "2026-12-09T21:10:00", "Sent Rs.1,150.00 From HDFC Bank A/C *4821 To ZOMATO On 09/12/26 Ref 434312345603."),
    (Source.SEED, "2026-12-10T11:10:00", "Rs.1,840.00 debited from A/c XX3301 on 10-12-26 to BESCOM ELECTRICITY Ref 434477889903."),
    (Source.SEED, "2026-12-11T09:05:00", "IDFC FIRST Bank: A/c XX6104 debited by INR 999.00 on 11-12-26 at 09:05 to AIRTEL PAYMENTS Ref 434511223303."),
    (Source.SEED, "2026-12-11T22:05:00", "Rs.1,240.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-11:22:04:00."),
    (Source.SEED, "2026-12-12T15:30:00", "ICICI Bank Acct XX739 debited for Rs 3,499.00 on 12-Dec-26; DECATHLON credited. UPI:434612345603."),
    (Source.SEED, "2026-12-13T20:40:00", "Sent Rs.960.00 From HDFC Bank A/C *4821 To ZOMATO On 13/12/26 Ref 434712345603."),
    (Source.SEED, "2026-12-14T14:00:00", "Sent Rs.299.00 From HDFC Bank A/C *4821 To YOUTUBE PREMIUM On 14/12/26 Ref 434899881103."),
    (Source.SEED, "2026-12-14T19:00:00", "Dear UPI user A/C X5512 debited by 460.0 on date 14Dec26 trf to UBER INDIA Refno 434812345603. -SBI"),
    (Source.SEED, "2026-12-15T18:10:00", "Rs.450.00 debited from A/c XX3301 to CHAI POINT on 15-12-26 Ref 434911229903."),
]


def seed_demo_data(
    store: KharchaStore,
    *,
    force: bool = False,
    llm: LLMProvider | None = None,
) -> dict[str, int]:
    """Load synthetic 3-month demo alerts into the store."""
    if not force and store.count_transactions() > 0:
        return {"created": 0, "deduped": 0, "ignored": 0, "existing": store.count_transactions()}

    created = deduped = ignored = 0
    for source, ts, text in DEMO_ALERTS:
        outcome = ingest_alert(
            RawAlert(source=source, raw_text=text, received_at=datetime.fromisoformat(ts)),
            store,
            llm=llm,
        )
        if outcome.status == "created":
            created += 1
        elif outcome.status == "deduped":
            deduped += 1
        else:
            ignored += 1

    return {"created": created, "deduped": deduped, "ignored": ignored, "existing": store.count_transactions()}
