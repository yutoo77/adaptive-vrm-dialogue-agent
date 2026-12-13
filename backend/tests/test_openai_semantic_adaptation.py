from __future__ import annotations

import asyncio
import json

import httpx2
import pytest

from app.config import Settings
from app.openai_semantic_adaptation import OpenAISemanticAdaptation, SemanticAdaptationModelError
from app.personal_openai import build_personal_openai
from app.reflection_budget import MAX_SEMANTIC_OUTPUT_TOKENS
from app.semantic_adaptation import AdaptationWindow, DeliveredBehavior, DeliveredStep, validate_adaptation

_OWNER = "これから、勉強のときは、日常の場面を先にしてもらう形で説明してほしい。"
_SCOPE = Settings(openai_api_key="synthetic-only", openai_organization_id="org-testFixture",
                  openai_project_id="proj_syntheticScope", experience_reflection_model="gpt-6-luna")
_WINDOW = AdaptationWindow(turn_id="2"*32, message=_OWNER, previous=None, explicit=True, experience=False)
_DRAFT = {
    "action": "set", "quote": _OWNER, "scope": "ongoing",
    "rule": None, "guidance": {"scene": "learning", "mode": "example_first"},
    "previous_turn_id": None, "facet": None, "direction": None, "strength": None, "observed_step": None,
}


def _response(output: dict) -> httpx2.Response:
    return httpx2.Response(200, json={
        "object": "response", "id": "synthetic_response", "created_at": 0, "model": "gpt-6-luna",
        "status": "completed", "output": [{
            "id": "synthetic_message", "type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": json.dumps(output, ensure_ascii=False), "annotations": []}],
        }],
        "usage": {"total_tokens": 88, "input_tokens": 72, "output_tokens": 16},
    })


@pytest.mark.parametrize(("verification", "tentative", "valid"), [
    ((0,), (), True), ((1,), (), False), (("0",), (), False), ((0,), (0,), False), ((), (0,), False),
])
def test_pinned_personal_transport_and_verifier_never_resends_unanchored_model_text(
    monkeypatch, verification, tentative, valid,
):
    requests: list[dict] = []

    def answer(request):
        assert request.url == "https://api.openai.com/v1/responses"
        assert request.headers["OpenAI-Project"] == "proj_syntheticScope"
        body = json.loads(request.content)
        requests.append(body)
        assert body["store"] is False
        assert body["text"]["format"]["strict"] is True
        assert body["max_output_tokens"] == MAX_SEMANTIC_OUTPUT_TOKENS
        assert "assistant_reply" not in body["input"]
        if len(requests) == 1:
            assert json.loads(body["input"])["previous"] is None
            return _response({"drafts": [_DRAFT | {"quote": "unanchored invented text"}, _DRAFT]})
        assert "unanchored invented text" not in body["input"]
        assert len(json.loads(body["input"])["drafts"]) == 1
        return _response({"accepted": verification, "tentative": tentative})

    def factory(settings, **options):
        assert options["max_retries"] == 0
        return build_personal_openai(settings, transport=httpx2.MockTransport(answer), **options)

    monkeypatch.setattr("app.openai_semantic_adaptation.build_personal_openai", factory)

    async def run() -> None:
        adapter = OpenAISemanticAdaptation(_SCOPE)
        try:
            with pytest.raises(ValueError, match="Unsafe"):
                await adapter.infer(_WINDOW.model_copy(update={"message": "このAPIキーは覚えないで"}))
            assert not requests
            initial = await adapter.infer(_WINDOW)
            assert initial.run and initial.run.input_tokens == 72
            if not valid:
                with pytest.raises(SemanticAdaptationModelError) as failure:
                    await adapter.verify(_WINDOW, initial.drafts)
                assert failure.value.code in {"invalid_verification", "model_invalid_structure"}
                return
            result = await adapter.verify(_WINDOW, initial.drafts)
            assert result.accepted == (1,)
            assert len(validate_adaptation(_WINDOW, initial.drafts, verified=result.accepted).preferences) == 1
        finally:
            await adapter.aclose()

    asyncio.run(run())
    assert len(requests) == 2


def test_feedback_verifier_can_use_stronger_stage_without_sending_generated_reply(monkeypatch):
    owner = "骨組みが頭に入っていたので、あとから項目がいくら増えても迷わなかったよ。"
    previous_id = "3" * 32
    window = AdaptationWindow(
        turn_id="4" * 32, message=owner, explicit=False, experience=True,
        previous=DeliveredBehavior(turn_id=previous_id, scene="learning", steps=(
            DeliveredStep(facet="explanation", step=0),
        )),
    )
    feedback = _DRAFT | {
        "action": "feedback", "quote": owner, "scope": "immediate", "guidance": None,
        "previous_turn_id": previous_id, "facet": "explanation", "strength": "clear",
        "direction": "keep", "observed_step": 0,
    }
    requests: list[dict] = []

    def answer(request):
        body = json.loads(request.content)
        requests.append(body)
        payload = json.loads(body["input"])
        if len(requests) == 1:
            assert body["model"] == "gpt-6-luna" and body["reasoning"] == {"effort": "low"}
            assert set(payload["previous"]) == {"turn_id", "scene", "steps", "rollback_facets"}
            return _response({"drafts": [feedback | {"observed_step": 2}, feedback]})
        assert body["model"] == "gpt-6.2-sol" and body["reasoning"] == {"effort": "high"}
        assert [item["observed_step"] for item in payload["drafts"]] == [0]
        assert "assistant_reply" not in body["input"]
        return _response({"accepted": [0], "tentative": [0]})

    def factory(settings, **options):
        return build_personal_openai(settings, transport=httpx2.MockTransport(answer), **options)

    monkeypatch.setattr("app.openai_semantic_adaptation.build_personal_openai", factory)

    async def run() -> None:
        adapter = OpenAISemanticAdaptation(_SCOPE, effort="low", verify_model="gpt-6.2-sol", verify_effort="high")
        try:
            initial = await adapter.infer(window)
            accepted = await adapter.verify(window, initial.drafts)
            assert accepted.accepted == (1,)
            assert accepted.tentative == (1,)
            judged = validate_adaptation(
                window, initial.drafts, verified=accepted.accepted, tentative=accepted.tentative,
                require_verified_feedback=True,
            )
            assert [item.explanation_step for item in judged.feedback] == [0]
            assert [item.tentative for item in judged.feedback] == [True]
            assert not validate_adaptation(window, initial.drafts, require_verified_feedback=True).feedback
        finally:
            await adapter.aclose()

    asyncio.run(run())
    assert len(requests) == 2
