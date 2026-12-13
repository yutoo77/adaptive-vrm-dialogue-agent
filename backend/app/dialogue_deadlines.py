from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter

from pydantic import BaseModel, ConfigDict

from app.config import ProviderName, Settings
from app.providers import ProviderError

_CONTEXT_ALLOWANCE_SECONDS = 30


class DialogueTiming(BaseModel):
    """Server hard lifetime and browser progress window; both bounded independently."""

    model_config = ConfigDict(frozen=True)

    total_ms: int
    idle_ms: int

    def remaining(self, started_at: float) -> float:
        return self.total_ms / 1000 - (perf_counter() - started_at)

    def require_remaining(self, started_at: float) -> None:
        if self.remaining(started_at) <= 0:
            raise _deadline_error()

    @asynccontextmanager
    async def enforce(self, started_at: float) -> AsyncIterator[None]:
        remaining = self.remaining(started_at)
        if remaining <= 0:
            raise _deadline_error()
        window = asyncio.timeout(remaining)
        try:
            async with window:
                yield
        except TimeoutError as error:
            if not window.expired():
                raise
            raise _deadline_error() from error


def dialogue_deadlines(provider: ProviderName, settings: Settings) -> DialogueTiming:
    if provider == "ollama":
        # Ollama already puts a wall-clock deadline around availability and generation.
        # Context work happens outside that deadline and must not steal cold-start time.
        total = settings.ollama_dialogue_limit + _CONTEXT_ALLOWANCE_SECONDS
        idle = min(30, settings.ollama_dialogue_limit)
    elif provider == "openai":
        # The SDK timeout is per HTTP operation, not a whole turn. Leave room for
        # one bounded retry and context preparation without promising unlimited reads.
        upstream = max(1.0, min(settings.request_timeout_seconds, 120.0))
        total = 2 * upstream + _CONTEXT_ALLOWANCE_SECONDS
        idle = max(15, min(upstream + 5, 45))
    else:
        # Mock can still use bounded local context retrieval.
        total = _CONTEXT_ALLOWANCE_SECONDS
        idle = 15
    return DialogueTiming(total_ms=round(total * 1000), idle_ms=round(idle * 1000))


def _deadline_error() -> ProviderError:
    return ProviderError(
        504, "dialogue_deadline", "応答を完了できる時間を超えたよ。入力を短くして、もう一度試してね。",
    )
