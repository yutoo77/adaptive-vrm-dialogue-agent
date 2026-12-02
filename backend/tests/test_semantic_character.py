from __future__ import annotations

import asyncio
import json
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation import DialogueContext
from app.interaction import ResponseStyle
from app.main import create_app
from app.model_usage import estimated_cost
from app.openai_experience import _validated_drafts, _WireOutput
from app.performance import PerformancePlan
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, ProviderReply
from app.scene_direction import SemanticDirection

SESSION = "synthetic-semantic-fixture"
EXPERIENCE_PATH = f"/api/dialogue/sessions/{SESSION}/experience-reflection"


class SemanticFixture(MockProvider):
    name = "openai"

    async def generate_reply(
        self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
    ) -> ProviderReply:
        assert context.semantic_direction
        assert not context.visual_description, "Unconsented shared-image content reached the provider."
        return ProviderReply(
            "その続き、一緒に考えよう。", PerformancePlan(
                emotion="happy", intensity=.70, gesture="soft_bounce", voice_style="bright", cues=[],
            ),
            semantic=SemanticDirection(
                scene="casual", intent="celebrate", delivery="animated", focus="shared", topic_changed=True,
            ),
        )


@pytest.mark.parametrize("stream", [False, True])
def test_model_direction_wins_heuristics_but_not_safety_constraints(stream: bool) -> None:
    with TestClient(create_app(Settings(), provider=SemanticFixture(),
                              persistent_memory_store=PersistentMemoryStore.in_memory())) as client:
        api = "/api/dialogue/stream" if stream else "/api/dialogue"

        def send(message: str) -> dict:
            result = client.post(api, json={
                "message": message, "session_id": SESSION,
                "visual_context": {
                    "allow_openai_description": False,
                    "observation": {"description": "合成の本", "visibility": "visible"},
                },
            })
            assert result.status_code == 200, result.text
            if not stream:
                return result.json()
            rows = [json.loads(row) for row in BytesIO(result.content)]
            final = rows[-1]["response"]
            assert "".join(row["delta"] for row in rows if row["type"] == "text_delta") == final["reply"]
            return final

        casual = send("『相談』は劇の題名だよ。受かったの。")
        assert casual["ai_context"]["purpose"] == "casual"
        assert {key: casual["stage_direction"][key] for key in ("source", "intent", "focus", "delivery")} == {
            "source": "model", "intent": "celebrate", "focus": "partner", "delivery": "animated",
        }
        serious = send("真剣な相談：そのことじゃなくて、少し聞いて。")
        assert serious["stage_direction"]["intent"] == "serious"
        assert serious["stage_direction"]["delivery"] == "subdued"
        assert serious["stage_direction"]["intensity"] <= .35
        assert serious["performance"]["gesture"] == "none"
        assert not serious["continuity"]["carried_from_previous"]


def test_clearing_experience_during_slow_generation_rejects_old_capture() -> None:
    async def scenario() -> None:
        started, resume = asyncio.Event(), asyncio.Event()

        class SlowSecond(MockProvider):
            async def generate_reply(
                self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
            ) -> ProviderReply:
                if message == "二つ目の合成発言です。":
                    started.set()
                    await resume.wait()
                return await super().generate_reply(message, context, response_style, request_id)

        app = create_app(Settings(), provider=SlowSecond(), persistent_memory_store=PersistentMemoryStore.in_memory())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
            async def send(message: str) -> httpx.Response:
                return await client.post("/api/dialogue", json={
                    "session_id": SESSION, "message": message, "experience_reflection": True,
                })

            assert (await send("最初の合成発言です。")).json()["experience_ready"] is False
            pending = asyncio.create_task(send("二つ目の合成発言です。"))
            await asyncio.wait_for(started.wait(), 2)
            result = await asyncio.wait_for(client.delete(EXPERIENCE_PATH), 2)
            assert result.status_code == 204
            resume.set()
            completed = (await pending).json()
            assert completed["experience_ready"] is False
            assert (await client.post(EXPERIENCE_PATH, json={"request_id": completed["request_id"]})).status_code == 409
            assert (await send("設定を再度オンにした後の発言です。")).json()["experience_ready"] is False

    asyncio.run(scenario())


def test_short_context_cost_is_unknown_for_unverified_model_or_tier() -> None:
    assert estimated_cost("gpt-6.2-sol", 1000, 100, 250) == pytest.approx(.002525)
    assert estimated_cost("gpt-6.2-sol-not-a-verified-alias", 1000, 100) is None
    assert estimated_cost("gpt-6.2-sol", 300_000, 100) is None


def test_inconsistent_model_candidate_does_not_drop_other_candidates() -> None:
    base = {
        "kind": "semantic", "facet": "preference", "operation": "remember", "target_id": None,
        "evidence": [{"turn_id": "1" * 32, "quote": "助かる"}],
        "rules": [{"axis": "detail", "scene": "learning", "level": "more"}], "summary": "説明を詳しくしてほしい",
    }
    output = _WireOutput.model_validate({"drafts": [
        {**base, "operation": "withdraw", "target_id": "2" * 32}, base,
    ]})
    drafts, rejected = _validated_drafts(output)
    assert rejected == 1
    assert len(drafts) == 1 and drafts[0].operation == "remember"
