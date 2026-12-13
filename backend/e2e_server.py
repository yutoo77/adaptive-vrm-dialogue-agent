"""Browser-test entrypoint; never open the owner's persistent memory database."""

import asyncio
import os
from collections.abc import AsyncIterator
from unittest.mock import patch

from fastapi import FastAPI

from app.config import Settings
from app.conversation import DialogueContext
from app.interaction import ResponseStyle
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, ProviderStreamCompleted, ProviderStreamEvent


class PendingTurnMock(MockProvider):
    """Pause before provider completion, *not* after FastAPI has already committed."""

    def __init__(self) -> None:
        super().__init__()
        self.pending: dict[str, asyncio.Event] = {}

    async def stream_reply(
        self,
        message: str,
        context: DialogueContext,
        response_style: ResponseStyle,
        request_id: str,
    ) -> AsyncIterator[ProviderStreamEvent]:
        async for event in super().stream_reply(message, context, response_style, request_id):
            if isinstance(event, ProviderStreamCompleted) and message.endswith("〔保留〕"):
                ready = self.pending[request_id] = asyncio.Event()
                try:
                    await asyncio.wait_for(ready.wait(), timeout=25)
                finally:
                    self.pending.pop(request_id, None)
            yield event


def create_app() -> FastAPI:
    # main also creates its default app at import time. Isolate that instance too.
    with patch(
        "app.persistent_memory.PersistentMemoryStore",
        side_effect=lambda *_args, **_kwargs: PersistentMemoryStore(":memory:"),
    ):
        from app.main import create_app as create_application

    provider = PendingTurnMock()
    app = create_application(
        provider=provider,
        settings=Settings(
            provider="mock",
            voicevox_base_url="http://127.0.0.1:59999",
            voicevox_timeout_seconds=15 if os.getenv("ADAPTIVE_E2E_REAL_VOICEVOX") == "1" else 3,
        ),
        persistent_memory_store=PersistentMemoryStore(":memory:"),
    )

    @app.post("/api/e2e/release")
    async def release() -> bool:
        # Single-worker suite. Never unblock an arbitrary request in case of overlap.
        if len(provider.pending) != 1:
            return False
        next(iter(provider.pending.values())).set()
        return True

    return app
