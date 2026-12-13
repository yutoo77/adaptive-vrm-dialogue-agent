from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.character_profile import DEFAULT_CHARACTER_PROFILE
from app.config import Settings
from app.conversation import DialogueContext
from app.dialogue_deadlines import DialogueTiming
from app.interaction import ResponseStyle
from app.ollama_dialogue import OllamaDialogueProvider
from app.providers import MockProvider, ProviderReply, ProviderStreamCompleted, ProviderStreamEvent, ProviderTextDelta

_SESSION = "deadline-regression"


def test_health_exposes_budget_from_the_configured_local_provider() -> None:
    settings = Settings(provider="ollama", ollama_dialogue_timeout_seconds=60, memory_db_path=":memory:")
    provider = OllamaDialogueProvider(settings, DEFAULT_CHARACTER_PROFILE, transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"models": [{"name": "qwen3.5:2b", "digest": "a" * 64, "size": 1024}]}),
    ))
    with TestClient(main_module.create_app(settings, provider=provider)) as client:
        health = client.get("/api/health").json()
        assert health["status"] == "ready"
        assert health["dialogue_timing"] == {"total_ms": 90_000, "idle_ms": 30_000}


@pytest.mark.parametrize("stream", [False, True])
def test_server_deadline_cancels_provider_without_committing_or_blocking_the_next_turn(
    monkeypatch: pytest.MonkeyPatch, stream: bool,
) -> None:
    class PausedProvider(MockProvider):
        paused = True
        interrupted = False

        async def generate_reply(
            self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
        ) -> ProviderReply:
            if self.paused:
                try:
                    await asyncio.Event().wait()
                finally:
                    self.interrupted = True
            return await super().generate_reply(message, context, response_style, request_id)

        async def stream_reply(
            self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
        ) -> AsyncIterator[ProviderStreamEvent]:
            if self.paused:
                yield ProviderTextDelta("準備中の一文。")
            yield ProviderStreamCompleted(await self.generate_reply(message, context, response_style, request_id))

    # Short server deadline to exercise the real route without waiting for a model/clock.
    monkeypatch.setattr(main_module, "dialogue_deadlines", lambda *_args: DialogueTiming(total_ms=250, idle_ms=100))
    provider = PausedProvider()
    app = main_module.create_app(Settings(memory_db_path=":memory:"), provider=provider)

    async def exercise() -> None:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client,
            asyncio.timeout(3),
        ):
            reply = await client.post("/api/dialogue/stream" if stream else "/api/dialogue", json={
                "session_id": _SESSION, "message": "覚えておいて：青い栞を選んだ",
            })
            if stream:
                assert reply.headers["x-adaptive-dialogue-timing"] == "250,100"
                events = [json.loads(row) for row in reply.text.splitlines()]
                assert [row["type"] for row in events] == ["start", "text_delta", "error"]
                assert events[-1]["error"]["code"] == "dialogue_deadline"
            else:
                assert reply.status_code == 504
                assert reply.json()["detail"]["code"] == "dialogue_deadline"
            assert provider.interrupted
            assert (await client.get("/api/memories")).json()["total"] == 0
            provider.paused = False
            next_reply = await client.post("/api/dialogue", json={"session_id": _SESSION, "message": "こんにちは"})
            assert next_reply.status_code == 200
            assert next_reply.json()["memory_turns"] == 1

    asyncio.run(exercise())
