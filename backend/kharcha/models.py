from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field


class Direction(str, Enum):
    DEBIT = "debit"
    CREDIT = "credit"


class Channel(str, Enum):
    UPI = "upi"
    CARD = "card"
    NETBANKING = "netbanking"  # NEFT / IMPS / RTGS
    ATM = "atm"
    OTHER = "other"


class Source(str, Enum):
    GMAIL = "gmail"
    SMS = "sms"
    PASTE = "paste"
    CSV = "csv"
    SEED = "seed"


class Bucket(str, Enum):
    NEEDS = "needs"
    WANTS = "wants"
    AVOIDABLE = "avoidable"
    INCOME = "income"
    TRANSFER = "transfer"


class ParsedTxn(BaseModel):
    """One transaction pulled out of a bank/UPI/card alert."""

    amount: Decimal = Field(gt=0)
    direction: Direction
    channel: Channel = Channel.OTHER
    merchant: str | None = None  # payee for debits, payer for credits
    account_last4: str | None = None
    ref: str | None = None  # UPI ref / UTR, used for dedupe
    occurred_at: datetime | None = None
    parser: str = "regex"  # "regex", "llm", or "csv"
    confidence: float = Field(ge=0, le=1)


class RawAlert(BaseModel):
    source: Source
    raw_text: str
    received_at: datetime


class TransactionRecord(BaseModel):
    """Persisted transaction with category, bucket, and deduped source provenance."""

    id: int
    amount: Decimal
    direction: Direction
    channel: Channel
    merchant: str | None = None
    merchant_norm: str = ""
    account_last4: str | None = None
    ref: str | None = None
    occurred_at: datetime
    received_at: datetime
    sources: list[Source]
    parser: str
    confidence: float
    category: str
    bucket: Bucket
    category_source: str  # "user", "rule", or "llm"
    created_at: datetime


class IngestOutcome(BaseModel):
    status: str  # "created", "deduped", or "ignored"
    transaction: TransactionRecord | None = None
    reason: str | None = None
