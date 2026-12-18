"""Deterministic parser for Indian bank / UPI / card alert text (SMS or email body).

Regex handles the common formats cheaply and predictably. Anything it can't parse with
enough confidence goes to the LLM fallback (kharcha.ingest.llm_parser), so this module
should prefer returning None over guessing.
"""

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from dateutil import parser as dateparser

from kharcha.models import Channel, Direction, ParsedTxn

# Alerts that mention money but are not a completed transaction.
_NOT_A_TXN = re.compile(
    r"\bOTP\b|one[- ]time password|will be (?:debited|deducted)|is due|due date|"
    r"has requested|requested money|collect request|declined|failed|unsuccessful|"
    r"reversed|e-?mandate.*(?:created|registered)|minimum amount",
    re.I,
)

_AMOUNT = re.compile(r"(?:Rs\.?|INR|₹)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
# SBI style: "debited by 120.0" (no currency marker)
_AMOUNT_BARE = re.compile(r"\b(?:debited|credited)\s+(?:by|with)\s+([\d,]+(?:\.\d{1,2})?)", re.I)
_BALANCE_CTX = re.compile(r"(?:bal(?:ance)?|limit|avl|available)[\s:.]*$", re.I)

_DEBIT_WORDS = re.compile(r"\b(debited|spent|sent|paid|withdrawn|purchase|transferred|auto-?debit)\b", re.I)
_CREDIT_WORDS = re.compile(r"\b(credited|received|deposited|refund(?:ed)?)\b", re.I)

_ACCOUNT = re.compile(
    r"(?:A/?c|Acct|Account|Card)\s*(?:no\.?|ending(?:\s+with)?)?\s*[xX*]+\s*(\d{3,4})\b", re.I
)
_REF = re.compile(
    r"(?:Ref(?:\s*No)?\.?|Refno|UPI\s*Ref|UPI[:/]|UTR(?:\s*No)?[:.]?|RRN)\s*:?\s*(\d{10,16})\b",
    re.I,
)
_UPI_PATH = re.compile(r"UPI/[A-Z0-9]+/(\d{10,16})/([A-Z0-9][\w&' -]*?)(?=\.|/|\s+Avl|\s*$)", re.I)
_VPA = re.compile(r"\bVPA\s+([\w.\-]+@[\w]+)", re.I)

# Merchant / counterparty patterns, most specific first. Group 1 is the name.
_MERCHANT_PATTERNS = [
    re.compile(r";\s*([A-Za-z0-9][\w &.'-]*?)\s+credited\b", re.I),  # ICICI: "; AMAZON PAY credited"
    re.compile(r"\btrf to\s+(.+?)\s+(?:Ref(?:no)?|on)\b", re.I),  # SBI
    re.compile(r"\bat\s+(.+?)\s+(?:on|via)\b", re.I),  # card: "at SWIGGY on ..." or "at CHAI POINT via ..."
    re.compile(
        r"\bto\s+(?!(?:your\s+)?(?:a/?c|acct|account|hdfc|icici|sbi|axis|kotak|yes|idfc|pnb)\b)(.+?)\s+(?:on|ref|via)\b",
        re.I,
    ),  # HDFC UPI
    re.compile(
        r"\bfrom\s+(?!(?:your\s+)?(?:a/?c|acct|account|hdfc|icici|sbi|axis|kotak|yes|idfc|pnb)\b)(.+?)\s+(?:on|ref|via|credited)\b",
        re.I,
    ),
    re.compile(r"\btowards\s+(.+?)(?:\.\s*(?:Avl|Clear|Bal|Ref)|\.|$)", re.I),
    # card with date first: "on 10-Dec-26 at AMAZON PAY. Avl Lmt ..."
    re.compile(r"\bat\s+([A-Za-z0-9][\w &'-]*?)(?:\.\s|\.$|\s+Avl\b|$)", re.I),
    re.compile(r"\bby\s+((?:NEFT|IMPS|RTGS)[-/ ].+?)(?:\.|\s+on\b|$)", re.I),
]

_DATE_PATTERNS = [
    re.compile(r"\d{4}-\d{2}-\d{2}(?:[: ]\d{2}:\d{2}(?::\d{2})?)?"),
    re.compile(r"\d{1,2}[-/ ]?[A-Za-z]{3}[-/ ]?\d{2,4}(?:,?\s+\d{1,2}:\d{2}(?::\d{2})?)?"),
    re.compile(r"\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}(?:\s+(?:at\s+)?\d{1,2}:\d{2}(?::\d{2})?)?"),
]

_MIN_CONFIDENCE = 0.6


def parse_alert(text: str, now: datetime | None = None) -> ParsedTxn | None:
    """Parse one alert. Returns None if it isn't a completed transaction or can't be read."""
    text = " ".join(text.split())
    if _NOT_A_TXN.search(text):
        return None

    amount = _find_amount(text)
    direction = _find_direction(text)
    if amount is None or direction is None:
        return None

    merchant, ref = _find_merchant_and_ref(text)
    occurred_at = _find_date(text, now)
    acct = _ACCOUNT.search(text)

    confidence = 0.5 + 0.2 * bool(merchant) + 0.15 * bool(occurred_at) + 0.15 * bool(ref)
    if confidence < _MIN_CONFIDENCE:
        return None

    return ParsedTxn(
        amount=amount,
        direction=direction,
        channel=_find_channel(text),
        merchant=merchant,
        account_last4=acct.group(1) if acct else None,
        ref=ref,
        occurred_at=occurred_at,
        confidence=round(confidence, 2),
    )


def _find_amount(text: str) -> Decimal | None:
    for m in _AMOUNT.finditer(text):
        if _BALANCE_CTX.search(text[max(0, m.start() - 25) : m.start()]):
            continue  # "Avl Bal Rs 12,000" is not the transaction amount
        return _to_decimal(m.group(1))
    m = _AMOUNT_BARE.search(text)
    return _to_decimal(m.group(1)) if m else None


def _to_decimal(s: str) -> Decimal | None:
    try:
        value = Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None
    return value if value > 0 else None


def _find_direction(text: str) -> Direction | None:
    # Use the earliest keyword: "A/c debited ...; AMAZON credited" is a debit for us.
    d = _DEBIT_WORDS.search(text)
    c = _CREDIT_WORDS.search(text)
    if d and (not c or d.start() < c.start()):
        return Direction.DEBIT
    if c:
        return Direction.CREDIT
    return None


def _find_merchant_and_ref(text: str) -> tuple[str | None, str | None]:
    ref_m = _REF.search(text)
    ref = ref_m.group(1) if ref_m else None

    vpa = _VPA.search(text)  # "from VPA friend@okicici" beats generic to/from patterns
    if vpa:
        return vpa.group(1).lower(), ref

    upi = _UPI_PATH.search(text)  # Axis: "UPI/P2M/433512345681/BLINKIT"
    if upi:
        return _clean_merchant(upi.group(2)), ref or upi.group(1)

    for pattern in _MERCHANT_PATTERNS:
        m = pattern.search(text)
        if m:
            name = _clean_merchant(m.group(1))
            if name:
                return name, ref

    return None, ref


_MERCHANT_JUNK = re.compile(r"^(?:VPA\s+)?|\s*(?:Not you\??|If not.*)$", re.I)


def _clean_merchant(raw: str) -> str | None:
    name = _MERCHANT_JUNK.sub("", raw).strip(" .,:;-")
    name = re.sub(r"\s+", " ", name)
    if not name or len(name) > 60 or name.replace(" ", "").isdigit():
        return None
    return name.upper() if "@" not in name else name.lower()


def _find_date(text: str, now: datetime | None) -> datetime | None:
    for pattern in _DATE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        raw = re.sub(r"^(\d{4}-\d{2}-\d{2}):", r"\1 ", m.group(0)).replace(" at ", " ")
        try:
            dt = dateparser.parse(raw, dayfirst=not raw[:4].isdigit(), fuzzy=False)
        except (ValueError, OverflowError):
            continue
        if now and dt > now.replace(tzinfo=None):
            continue  # parsed something odd as a future date
        return dt
    return None


def _find_channel(text: str) -> Channel:
    if re.search(r"\bUPI\b|\bVPA\b|\b(?:PhonePe|Google\s*Pay|GPay|BHIM)\b|@ok|@ybl|@paytm|@upi", text, re.I):
        return Channel.UPI
    if re.search(r"\bATM\b|withdrawn", text, re.I):
        return Channel.ATM
    if re.search(r"\bcard\b", text, re.I):
        return Channel.CARD
    if re.search(r"\b(?:NEFT|IMPS|RTGS)\b", text, re.I):
        return Channel.NETBANKING
    return Channel.OTHER
