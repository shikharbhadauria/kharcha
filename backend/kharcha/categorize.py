"""Transaction categorization: remembered user corrections -> merchant rules -> LLM fallback."""

from __future__ import annotations

import re

from pydantic import BaseModel

from kharcha.llm import LLMProvider, get_llm_provider
from kharcha.models import Bucket, Channel, Direction

CATEGORY_BUCKETS: dict[str, Bucket] = {
    "Income": Bucket.INCOME,
    "Transfers": Bucket.TRANSFER,
    "Investments": Bucket.TRANSFER,
    "Rent & Housing": Bucket.NEEDS,
    "Bills & Utilities": Bucket.NEEDS,
    "Groceries": Bucket.NEEDS,
    "Health & Pharmacy": Bucket.NEEDS,
    "Health & Insurance": Bucket.NEEDS,
    "EMI & Loans": Bucket.NEEDS,
    "Transport": Bucket.NEEDS,
    "Food Delivery": Bucket.AVOIDABLE,
    "Dining & Coffee": Bucket.WANTS,
    "Subscriptions": Bucket.WANTS,
    "Shopping": Bucket.WANTS,
    "Entertainment": Bucket.WANTS,
    "Health & Fitness": Bucket.WANTS,
    "Cash Withdrawal": Bucket.WANTS,
    "Other": Bucket.WANTS,
}

CATEGORIES: list[str] = list(CATEGORY_BUCKETS.keys())

# Ordered deterministic rules: (regex pattern, category). First match wins.
_MERCHANT_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(salary|payroll|stipend|dividend|interest\s+credit)\b", re.I), "Income"),
    (re.compile(r"\b(swiggy\s*instamart|instamart|blinkit|zepto|bigbasket|dmart|grofers|jiomart|nature'?s\s*basket)\b", re.I), "Groceries"),
    (re.compile(r"\b(swiggy|zomato|eatsure|faasos|magicpin|box8)\b", re.I), "Food Delivery"),
    (re.compile(r"\b(chai\s*point|blue\s*tokai|starbucks|third\s*wave|ccd|cafe\s*coffee|barista|mcdonald|kfc|domino|pizza\s*hut|burger\s*king|haldiram)\b", re.I), "Dining & Coffee"),
    (re.compile(r"\b(uber|ola|rapido|metro|bmrcl|dmrc|irctc|indigo|air\s*india|vistara|redbus|indian\s*oil|hpcl|bpcl|petrol|shell|fastag)\b", re.I), "Transport"),
    (re.compile(r"\b(netflix|spotify|youtube\s*premium|hotstar|jiohotstar|disney|prime\s*video|apple\.com|icloud|chatgpt|openai)\b", re.I), "Subscriptions"),
    (re.compile(r"\b(bescom|electricity|airtel|jio|vodafone|\bvi\b|bsnl|act\s*fibernet|broadband|indane|bharatgas|hp\s*gas|water\s*bill|tata\s*power|adani\s*elec|mseb)\b", re.I), "Bills & Utilities"),
    (re.compile(r"\b(apollo\s*pharmacy|pharmeasy|1mg|netmeds|medplus|hospital|clinic|diagnostics|thyrocare|lal\s*path)\b", re.I), "Health & Pharmacy"),
    (re.compile(r"\b(star\s*health|hdfc\s*ergo|icici\s*lombard|acko|lic\b|max\s*bupa|niva\s*bupa|insurance)\b", re.I), "Health & Insurance"),
    (re.compile(r"\b(cult\.?fit|cultfit|gold'?s\s*gym|anytime\s*fitness|fitness|decathlon\s*gym)\b", re.I), "Health & Fitness"),
    (re.compile(r"\b(landlord|rent|nobroker|nestaway|housing|maintenance)\b", re.I), "Rent & Housing"),
    (re.compile(r"\b(emi|home\s*loan|car\s*loan|personal\s*loan|bajaj\s*finserv)\b", re.I), "EMI & Loans"),
    (re.compile(r"\b(zerodha|groww|kuvera|coin|upstox|angel\s*one|mutual\s*fund|sip\b|ppf|nps)\b", re.I), "Investments"),
    (re.compile(r"\b(bookmyshow|pvr|inox|cinepolis|steam|playstation)\b", re.I), "Entertainment"),
    (re.compile(r"\b(amazon|flipkart|myntra|ajio|nykaa|decathlon|meesho|croma|reliance\s*digital|zara|uniqlo|h&m|ikea|razorpayx?\s*refund)\b", re.I), "Shopping"),
    (re.compile(r"\b(cc\s*bill|credit\s*card\s*bill|cred\.?club|cred\b)\b", re.I), "Transfers"),
    (re.compile(r"\b(atm)\b", re.I), "Cash Withdrawal"),
]


class LLMCategoryChoice(BaseModel):
    category: str


def normalize_merchant(merchant: str | None) -> str:
    """Canonical key used for matching merchant rules and remembered user corrections."""
    if not merchant:
        return ""
    text = merchant.strip().upper()
    if "@" in text:
        handle = text.split("@", 1)[0]
        handle = re.sub(r"[^A-Z0-9]+", " ", handle).strip()
        return f"VPA:{handle}" if handle else text
    return re.sub(r"\s+", " ", text)


def bucket_for_category(category: str) -> Bucket:
    return CATEGORY_BUCKETS.get(category, Bucket.WANTS)


def categorize_transaction(
    merchant: str | None,
    direction: Direction,
    channel: Channel = Channel.OTHER,
    *,
    user_rules: dict[str, tuple[str, Bucket]] | None = None,
    llm: LLMProvider | None = None,
    raw_text: str = "",
) -> tuple[str, Bucket, str]:
    """Return (category, bucket, category_source) using user rules -> rules -> LLM."""
    norm = normalize_merchant(merchant)
    if user_rules and norm and norm in user_rules:
        cat, bkt = user_rules[norm]
        return cat, bkt, "user"

    # Also allow matching the raw normalized uppercase merchant string if stored directly
    raw_norm = (merchant or "").strip().upper()
    if user_rules and raw_norm and raw_norm in user_rules:
        cat, bkt = user_rules[raw_norm]
        return cat, bkt, "user"

    haystack = " ".join(part for part in (merchant or "", raw_text) if part)
    for pattern, cat in _MERCHANT_RULES:
        if pattern.search(haystack):
            return cat, bucket_for_category(cat), "rule"

    if channel == Channel.ATM:
        return "Cash Withdrawal", Bucket.WANTS, "rule"

    if direction == Direction.CREDIT:
        if merchant and "@" in merchant:
            return "Transfers", Bucket.TRANSFER, "rule"
        return "Income", Bucket.INCOME, "rule"

    # P2P UPI transfer heuristic (e.g. name@okicici when not matched by merchant rules)
    if merchant and "@" in merchant:
        return "Transfers", Bucket.TRANSFER, "rule"

    provider = llm or get_llm_provider()
    if provider.available and merchant:
        allowed = ", ".join(CATEGORIES)
        choice = provider.complete_json(
            f"Classify this Indian personal-finance transaction into ONE category from: {allowed}.",
            f"Merchant: {merchant}\nDirection: {direction.value}\nChannel: {channel.value}",
            LLMCategoryChoice,
            role="fast",
        )
        if choice and choice.category in CATEGORY_BUCKETS:
            return choice.category, bucket_for_category(choice.category), "llm"

    return "Other", Bucket.WANTS, "rule"
