from __future__ import annotations

import asyncio
import json

import httpx2
import pytest

from app.config import Settings
from app.experience_evidence import (
    ExperienceTurn,
    ExperienceVerification,
    ExperienceWindow,
    ReflectionModelFailure,
)
from app.openai_experience import OpenAIExperienceExtractor
from app.personal_openai import build_personal_openai
from app.reflection_budget import MAX_REFLECTION_OUTPUT_TOKENS

_SETTINGS = Settings(
    openai_api_key="synthetic-only",
    openai_organization_id="org-testPersonal",
    openai_project_id="proj_testReflection",
    experience_reflection_model="gpt-6-luna",
)
_TURN = "a" * 32
_QUOTE = "架空の工房で、しずくと必要な道具を並べた。"


def _fixture_transport(monkeypatch, respond):
    def factory(settings, **options):
        return build_personal_openai(settings, transport=httpx2.MockTransport(respond), **options)

    monkeypatch.setattr("app.openai_experience.build_personal_openai", factory)


def test_extract_and_verify_using_the_actual_sdk_with_a_synthetic_transport(monkeypatch):
    records = []

    def respond(request):
        assert request.url.path == "/v1/responses"
        assert request.headers["OpenAI-Project"] == _SETTINGS.openai_project_id
        data = json.loads(request.content)
        records.append(data)
        format_fields = data["text"]["format"]["schema"]["properties"]
        assert data["store"] is False and data["max_output_tokens"] == MAX_REFLECTION_OUTPUT_TOKENS
        first = len(records) == 1
        assert ("lookups" in format_fields) == first
        assert data["reasoning"]["effort"] == ("none" if first else "medium")
        parsed = {"drafts": []}
        if first:
            parsed["lookups"] = [{
                "anchor": {"turn_id": _TURN, "quote": _QUOTE},
                "purpose": "connect_experience",
            }]
        return httpx2.Response(200, json={
            "object": "response", "id": "resp_fixture", "created_at": 0, "model": "gpt-6-luna",
            "status": "completed",
            "output": [{
                "id": "msg_fixture", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": json.dumps(parsed, ensure_ascii=False), "annotations": []}],
            }],
            "usage": {
                "total_tokens": 90, "input_tokens": 70, "output_tokens": 20,
                "input_tokens_details": {"cached_tokens": 8}, "output_tokens_details": {"reasoning_tokens": 9},
            },
        })

    _fixture_transport(monkeypatch, respond)

    async def run():
        model = OpenAIExperienceExtractor(_SETTINGS)
        window = ExperienceWindow(
            turns=(ExperienceTurn(turn_id=_TURN, message=_QUOTE, scene="general"),),
            approved=(), allow_related_lookup=True,
        )
        try:
            extraction = await model.extract(window)
            assert extraction.lookups[0].anchor.quote == _QUOTE and extraction.run.calls == 1
            validated = await model.verify(ExperienceVerification(
                window=window.model_copy(update={"allow_related_lookup": False}), initial_drafts=(),
            ))
            assert validated.lookups == () and validated.run.reasoning_tokens == 9
        finally:
            await model.aclose()

    asyncio.run(run())
    assert len(records) == 2


@pytest.mark.parametrize(("status", "code", "kind"), [
    (401, "invalid_api_key", "authentication"),
    (429, "insufficient_quota", "quota"),
    (429, "rate_limit_exceeded", "rate_limit"),
])
def test_reflection_preserves_safe_failure_reason_and_not_upstream_details(monkeypatch, status, code, kind):
    _fixture_transport(monkeypatch, lambda _: httpx2.Response(
        status, json={"error": {"code": code, "message": "sensitive body marker"}},
    ))

    async def run():
        model = OpenAIExperienceExtractor(_SETTINGS)
        try:
            with pytest.raises(ReflectionModelFailure) as result:
                await model.extract(ExperienceWindow(turns=(), approved=()))
            assert result.value.failure == kind and "sensitive body marker" not in str(result.value)
        finally:
            await model.aclose()

    asyncio.run(run())
