"""Unified LLM provider interface.

Two providers share one contract: Anthropic (Claude) and any OpenAI-compatible endpoint
(OpenAI, Gemini's OpenAI-compatible API, Ollama, ...). Besides one-shot completions, each
provider runs a tool-use agent loop (``run_agent``) so the coach/watcher agents are
provider-agnostic. With no key configured, NoopProvider keeps every flow deterministic.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Protocol, TypeVar

import anthropic
import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)
Role = Literal["fast", "coach"]

DEFAULT_FAST_MODEL = "claude-haiku-5-5"
DEFAULT_COACH_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept server-side refusal fallbacks (fallbacks="default").
_FALLBACK_PREFIXES = ("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5")
# Models that accept output_config.effort.
_EFFORT_PREFIXES = ("claude-opus-4-5", "claude-opus-4-6", "claude-opus-4-7", "claude-opus-4-8", "claude-opus-5",
                    "claude-sonnet-4-6", "claude-sonnet-5", "claude-haiku-5", "claude-fable-5")
MAX_AGENT_STEPS = 8


@dataclass
class AgentTool:
    """A tool the agent may call. ``fn`` receives the parsed JSON input and returns JSON-able data."""

    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[[dict[str, Any]], Any]


@dataclass
class AgentStep:
    tool: str
    input: dict[str, Any]
    ok: bool
    output: Any = None


@dataclass
class AgentRun:
    text: str | None
    steps: list[AgentStep] = field(default_factory=list)
    stop: str = "end_turn"  # end_turn | max_steps | refusal | invalid


# Given the final answer and the steps taken so far, return None if acceptable,
# otherwise feedback the agent gets for one more attempt.
AnswerValidator = Callable[[str, list[AgentStep]], "str | None"]


def _run_tool(tools: dict[str, AgentTool], name: str, args: Any) -> AgentStep:
    tool = tools.get(name)
    if tool is None:
        return AgentStep(tool=name, input={}, ok=False, output={"error": f"Unknown tool {name}"})
    if not isinstance(args, dict):
        return AgentStep(tool=name, input={}, ok=False, output={"error": "Tool input must be a JSON object"})
    try:
        return AgentStep(tool=name, input=args, ok=True, output=tool.fn(args))
    except (ValueError, TypeError, KeyError) as exc:
        return AgentStep(tool=name, input=args, ok=False, output={"error": str(exc)})


def _dump(output: Any) -> str:
    return json.dumps(output, default=str, ensure_ascii=False)[:12000]


class LLMProvider(Protocol):
    """Minimal provider contract so tests and callers stay decoupled from SDKs."""

    @property
    def available(self) -> bool: ...

    @property
    def provider_name(self) -> str: ...

    def complete_json(self, system: str, user: str, schema: type[T], *, role: Role = "fast") -> T | None: ...

    def complete_text(self, system: str, user: str, *, role: Role = "coach") -> str | None: ...

    def run_agent(
        self,
        system: str,
        user: str,
        tools: list[AgentTool],
        *,
        role: Role = "coach",
        max_steps: int = MAX_AGENT_STEPS,
        validate: AnswerValidator | None = None,
    ) -> AgentRun: ...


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
    timeout_seconds: float = 60.0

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

    def _create(self, role: Role, **kwargs: Any) -> Any:
        """One Messages call. Opts into refusal fallbacks and sets effort where the model supports it."""
        model = self._model_for(role)
        if model.startswith(_EFFORT_PREFIXES):
            kwargs["output_config"] = {"effort": "low" if role == "fast" else "medium"}
        if model.startswith(_FALLBACK_PREFIXES):
            return self._client.beta.messages.create(
                model=model, betas=[FALLBACK_BETA], fallbacks="default", **kwargs
            )
        return self._client.messages.create(model=model, **kwargs)

    def complete_text(self, system: str, user: str, *, role: Role = "coach") -> str | None:
        resp = self._create(role, max_tokens=4000, system=system, messages=[{"role": "user", "content": user}])
        if resp.stop_reason == "refusal":
            return None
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

    def run_agent(
        self,
        system: str,
        user: str,
        tools: list[AgentTool],
        *,
        role: Role = "coach",
        max_steps: int = MAX_AGENT_STEPS,
        validate: AnswerValidator | None = None,
    ) -> AgentRun:
        by_name = {t.name: t for t in tools}
        tool_defs = [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools]
        messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
        steps: list[AgentStep] = []
        retried = False

        for turn in range(max_steps + 2):
            last_turn = turn >= max_steps
            resp = self._create(
                role,
                max_tokens=8000,
                system=system,
                tools=tool_defs,
                tool_choice={"type": "none"} if last_turn else {"type": "auto"},
                messages=messages,
            )
            if resp.stop_reason == "refusal":
                return AgentRun(text=None, steps=steps, stop="refusal")
            # Echo the full content (incl. thinking blocks) back unchanged.
            messages.append({"role": "assistant", "content": resp.content})

            tool_uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if resp.stop_reason == "tool_use" and tool_uses and not last_turn:
                results = []
                for block in tool_uses:
                    step = _run_tool(by_name, block.name, block.input)
                    steps.append(step)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": _dump(step.output),
                            "is_error": not step.ok,
                        }
                    )
                messages.append({"role": "user", "content": results})
                continue

            text = "\n".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()
            if resp.stop_reason == "max_tokens" or not text:
                return AgentRun(text=None, steps=steps, stop="invalid")
            feedback = validate(text, steps) if validate else None
            if feedback and not retried and not last_turn:
                retried = True
                messages.append({"role": "user", "content": feedback})
                continue
            return AgentRun(text=text, steps=steps, stop="invalid" if feedback else "end_turn")

        return AgentRun(text=None, steps=steps, stop="max_steps")


@dataclass
class OpenAICompatibleProvider:
    api_key: str
    base_url: str = "https://api.openai.com/v1"
    fast_model: str = "gpt-4o-mini"
    coach_model: str = "gpt-4o"
    timeout_seconds: float = 60.0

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

    def run_agent(
        self,
        system: str,
        user: str,
        tools: list[AgentTool],
        *,
        role: Role = "coach",
        max_steps: int = MAX_AGENT_STEPS,
        validate: AnswerValidator | None = None,
    ) -> AgentRun:
        by_name = {t.name: t for t in tools}
        tool_defs = [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        steps: list[AgentStep] = []
        retried = False

        with httpx.Client(timeout=self.timeout_seconds) as client:
            for turn in range(max_steps + 2):
                last_turn = turn >= max_steps
                body = {
                    "model": self._model_for(role),
                    "messages": messages,
                    "tools": tool_defs,
                    "tool_choice": "none" if last_turn else "auto",
                }
                resp = client.post(f"{self.base_url.rstrip('/')}/chat/completions", headers=headers, json=body)
                resp.raise_for_status()
                msg = resp.json()["choices"][0]["message"]
                messages.append({k: v for k, v in msg.items() if v is not None})

                calls = msg.get("tool_calls") or []
                if calls and not last_turn:
                    for call in calls:
                        fn = call.get("function") or {}
                        try:
                            args = json.loads(fn.get("arguments") or "{}")
                        except json.JSONDecodeError:
                            args = None
                        step = _run_tool(by_name, fn.get("name", ""), args)
                        steps.append(step)
                        messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": _dump(step.output)})
                    continue

                text = (msg.get("content") or "").strip()
                if not text:
                    return AgentRun(text=None, steps=steps, stop="invalid")
                feedback = validate(text, steps) if validate else None
                if feedback and not retried and not last_turn:
                    retried = True
                    messages.append({"role": "user", "content": feedback})
                    continue
                return AgentRun(text=text, steps=steps, stop="invalid" if feedback else "end_turn")

        return AgentRun(text=None, steps=steps, stop="max_steps")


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

    def run_agent(self, system: str, user: str, tools: list[AgentTool], **_: Any) -> AgentRun:
        return AgentRun(text=None, stop="invalid")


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
