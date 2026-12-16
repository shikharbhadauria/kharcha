"""Unified LLM provider interface (Haiku for fast extract/tag, Sonnet for coaching)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Literal, Protocol, TypeVar

import anthropic
import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)
Role = Literal["fast", "coach"]

DEFAULT_FAST_MODEL = "claude-haiku-4-5-20251001"
DEFAULT_COACH_MODEL = "claude-sonnet-4-5-20250929"


class LLMProvider(Protocol):
    """Minimal provider contract so tests and callers stay decoupled from SDKs."""

    @property
    def available(self) -> bool: ...

    @property
    def provider_name(self) -> str: ...

    def complete_json(self, system: str, user: str, schema: type[T], *, role: Role = "fast") -> T | None: ...

    def complete_text(self, system: str, user: str, *, role: Role = "coach") -> str | None: ...


def _extract_json_block(raw: str) -> str:
    """Strip optional markdown code fences before JSON validation."""
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        return fenced.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


@dataclass
class AnthropicProvider:
    api_key: str
    fast_model: str = DEFAULT_FAST_MODEL
    coach_model: str = DEFAULT_COACH_MODEL
    timeout_seconds: float = 20.0

    def __post_init__(self) -> None:
        self._client = anthropic.Anthropic(api_key=self.api_key, timeout=self.timeout_seconds)

    @property
    def available(self) -> bool:
        return True

    @property
    def provider_name(self) -> str:
        return "anthropic"

    def _model_for(self, role: Role) -> str:
        return self.fast_model if role == "fast" else self.coach_model

    def complete_text(self, system: str, user: str, *, role: Role = "coach") -> str | None:
        resp = self._client.messages.create(
            model=self._model_for(role),
            max_tokens=900,
            temperature=0.0 if role == "fast" else 0.2,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        parts = [block.text for block in resp.content if getattr(block, "type", None) == "text"]
        text = "\n".join(parts).strip()
        return text or None

    def complete_json(self, system: str, user: str, schema: type[T], *, role: Role = "fast") -> T | None:
        schema_hint = json.dumps(schema.model_json_schema(), indent=2)
        raw = self.complete_text(
            f"{system}\n\nReturn ONLY valid JSON matching this JSON schema:\n{schema_hint}",
            user,
            role=role,
        )
        if not raw:
            return None
        try:
            payload = json.loads(_extract_json_block(raw))
            return schema.model_validate(payload)
        except (json.JSONDecodeError, ValidationError):
            return None


@dataclass
class OpenAICompatibleProvider:
    api_key: str
    base_url: str = "https://api.openai.com/v1"
    fast_model: str = "gpt-4o-mini"
    coach_model: str = "gpt-4o"
    timeout_seconds: float = 20.0

    @property
    def available(self) -> bool:
        return True

    @property
    def provider_name(self) -> str:
        return "openai"

    def _model_for(self, role: Role) -> str:
        return self.fast_model if role == "fast" else self.coach_model

    def complete_text(self, system: str, user: str, *, role: Role = "coach") -> str | None:
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        body = {
            "model": self._model_for(role),
            "temperature": 0.0 if role == "fast" else 0.2,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        with httpx.Client(timeout=self.timeout_seconds) as client:
            resp = client.post(f"{self.base_url.rstrip('/')}/chat/completions", headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
        return data["choices"][0]["message"]["content"].strip() or None

    def complete_json(self, system: str, user: str, schema: type[T], *, role: Role = "fast") -> T | None:
        schema_hint = json.dumps(schema.model_json_schema(), indent=2)
        raw = self.complete_text(
            f"{system}\n\nReturn ONLY valid JSON matching this JSON schema:\n{schema_hint}",
            user,
            role=role,
        )
        if not raw:
            return None
        try:
            payload = json.loads(_extract_json_block(raw))
            return schema.model_validate(payload)
        except (json.JSONDecodeError, ValidationError):
            return None


class NoopProvider:
    """Used when no API key is configured so deterministic flows still work."""

    @property
    def available(self) -> bool:
        return False

    @property
    def provider_name(self) -> str:
        return "none"

    def complete_json(self, system: str, user: str, schema: type[T], *, role: Role = "fast") -> T | None:
        return None

    def complete_text(self, system: str, user: str, *, role: Role = "coach") -> str | None:
        return None


def get_llm_provider() -> LLMProvider:
    """Instantiate the configured LLM provider from environment variables."""
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if anthropic_key:
        return AnthropicProvider(
            api_key=anthropic_key,
            fast_model=os.getenv("KHARCHA_FAST_MODEL", DEFAULT_FAST_MODEL),
            coach_model=os.getenv("KHARCHA_COACH_MODEL", DEFAULT_COACH_MODEL),
        )
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if openai_key:
        return OpenAICompatibleProvider(
            api_key=openai_key,
            base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            fast_model=os.getenv("KHARCHA_FAST_MODEL", "gpt-4o-mini"),
            coach_model=os.getenv("KHARCHA_COACH_MODEL", "gpt-4o"),
        )
    return NoopProvider()
