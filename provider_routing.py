"""Provider discovery and per-provider cooldowns for the LLM runner.

This module deliberately does not make requests or read any secret values into logs.
The caller supplies its environment mapping and owns SDK/client construction.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import time
from typing import Mapping


GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
XAI_BASE_URL = "https://api.x.ai/v1"
COMMAND_CODE_BASE_URL = "https://api.commandcode.ai/provider/v1"


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    model: str
    base_url: str | None
    key_env: str
    protocol: str  # anthropic-messages, openai-chat, or openai-responses


def _spec(name: str, env: Mapping[str, str]) -> ProviderSpec | None:
    name = name.strip().lower()
    if name in {"anthropic", "claude"}:
        if not env.get("ANTHROPIC_API_KEY", "").strip():
            return None
        return ProviderSpec("anthropic", env.get("CLAUDE_MODEL", "claude-haiku-5-5"), None,
                            "ANTHROPIC_API_KEY", "anthropic-messages")
    if name == "gemini":
        if not env.get("GEMINI_API_KEY", "").strip():
            return None
        return ProviderSpec("gemini", env.get("GEMINI_MODEL", "gemini-2.5-flash"),
                            env.get("GEMINI_BASE_URL", GEMINI_BASE_URL), "GEMINI_API_KEY", "openai-chat")
    if name in {"xai", "grok"}:
        if not env.get("XAI_API_KEY", "").strip():
            return None
        return ProviderSpec("xai", env.get("XAI_MODEL", "grok-4.3"),
                            XAI_BASE_URL, "XAI_API_KEY", "openai-chat")
    if name in {"command-code", "commandcode"}:
        if not env.get("COMMAND_CODE_API_KEY", "").strip() or not env.get("COMMAND_CODE_MODEL", "").strip():
            return None
        return ProviderSpec("command-code", env["COMMAND_CODE_MODEL"], COMMAND_CODE_BASE_URL,
                            "COMMAND_CODE_API_KEY", "openai-chat")
    if name == "openai":
        if not env.get("LLM_API_KEY", "").strip():
            return None
        return ProviderSpec("openai", env.get("LLM_MODEL", "gpt-5-mini"),
                            env.get("LLM_BASE_URL", "https://aipipe.org/openai/v1"), "LLM_API_KEY",
                            "openai-chat")
    return None


def build_candidates(env: Mapping[str, str] | None = None,
                     order: str | None = None) -> list[ProviderSpec]:
    """Return configured providers in order; defaults to Claude alone.

    Set ``LLM_FALLBACK_PROVIDERS=gemini,xai`` to opt in to those providers.
    ``LLM_PROVIDER_ORDER`` can explicitly set the full order. The legacy
    ``LLM_PROVIDER=openai`` setting remains supported for the existing runner.
    """
    values = os.environ if env is None else env
    if order is None:
        order = values.get("LLM_PROVIDER_ORDER")
    if order is None:
        primary = values.get("LLM_PROVIDER", "anthropic").strip().lower()
        fallbacks = values.get("LLM_FALLBACK_PROVIDERS", "")
        order = ",".join([primary, fallbacks])
    result: list[ProviderSpec] = []
    seen: set[str] = set()
    for name in order.split(","):
        spec = _spec(name, values)
        if spec and spec.name not in seen:
            result.append(spec)
            seen.add(spec.name)
    return result


def auth_path_hint(provider: str) -> str:
    """Safe diagnostics for common wrong-key/wrong-endpoint 401/403 errors."""
    provider = provider.strip().lower()
    if provider in {"gemini", "google"}:
        return "Gemini OpenAI-compatible endpoint needs a Gemini API key as Bearer auth; check key and endpoint."
    if provider in {"xai", "grok"}:
        return "xAI endpoint needs an xAI API key as Bearer auth; check key and https://api.x.ai/v1."
    if provider in {"anthropic", "claude"}:
        return "Claude Messages API needs an Anthropic API key; check key and account permissions."
    return "Check this provider's API key, endpoint, and account permissions."


def failure_cooldown(exc: Exception) -> tuple[float, str]:
    """Return (seconds, category), avoiding exception text that may contain data."""
    status = getattr(exc, "status_code", None)
    code = str(getattr(exc, "code", "") or "").lower()
    if status == 402 or code in {"insufficient_quota", "billing_error", "credit_balance_too_low"}:
        return 1800.0, "billing"
    if status in {401, 403}:
        return 3600.0, "auth"
    if status == 429:
        return 60.0, "rate_limit"
    if status in {400, 404}:
        return 900.0, "configuration"
    if isinstance(status, int) and status >= 500:
        return 45.0, "server"
    return 20.0, "connection"


class ProviderRouter:
    """Round-robin eligible providers with independent monotonic cooldowns."""

    def __init__(self, candidates: list[ProviderSpec], clock=time.monotonic):
        self._candidates = list(candidates)
        self._clock = clock
        self._cooldowns: dict[str, float] = {}
        self._cursor = 0

    def candidates(self) -> list[ProviderSpec]:
        return list(self._candidates)

    def next_candidate(self) -> ProviderSpec | None:
        now = self._clock()
        count = len(self._candidates)
        for offset in range(count):
            index = (self._cursor + offset) % count
            candidate = self._candidates[index]
            if self._cooldowns.get(candidate.name, 0.0) <= now:
                self._cursor = (index + 1) % count
                return candidate
        return None

    def mark_failure(self, provider: str, exc: Exception) -> tuple[str, float]:
        seconds, category = failure_cooldown(exc)
        self._cooldowns[provider] = self._clock() + seconds
        return category, seconds

    def mark_success(self, provider: str) -> None:
        self._cooldowns.pop(provider, None)

    def cooldown_remaining(self, provider: str) -> float:
        return max(0.0, self._cooldowns.get(provider, 0.0) - self._clock())
