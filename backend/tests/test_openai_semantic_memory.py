from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx2
import pytest

from app.config import Settings
from app.experience_evidence import ReflectionModelFailure
from app.longitudinal_memory import MemoryTimeline
from app.openai_semantic_memory import (
    OpenAISemanticMemoryExtractor,
    SemanticMemoryModelError,
    SemanticMemoryRef,
    SemanticMemoryReview,
    SemanticMemoryWindow,
)
from app.personal_openai import build_personal_openai
from app.reflection_budget import MAX_SEMANTIC_OUTPUT_TOKENS
from app.semantic_memory import SemanticMemoryDraft, SemanticTurn

_SETTINGS = Settings(
    openai_api_key="synthetic-only",
    openai_organization_id="org-testPersonal",
    openai_project_id="proj_testSemantic",
    experience_reflection_model="gpt-6-luna",
)
_TURN_ID = "a" * 32
_TIME = datetime(2026, 11, 29, tzinfo=UTC)
_QUOTE = "うちでは毎週末、短波ラジオを組み立てて遊んでる"
_DRAFT = {
    "claim": "current_activity",
    "facet": "project",
    "operation": "create",
    "topic": "短波ラジオ",
    "attribute": "組み立て",
    "value": _QUOTE,
    "evidence": [{"turn_id": _TURN_ID, "quote": _QUOTE}],
    "target_id": None,
    "previous_value": None,
    "time_hint": None,
}
_WINDOW = SemanticMemoryWindow(
    turns=(SemanticTurn(turn_id=_TURN_ID, message=_QUOTE + "。", recorded_at=_TIME),),
    allow_lookup=True,
)


def _fixture_transport(monkeypatch, respond):
    def factory(settings, **options):
        assert options["max_retries"] == 0
        return build_personal_openai(settings, transport=httpx2.MockTransport(respond), **options)

    monkeypatch.setattr("app.openai_semantic_memory.build_personal_openai", factory)


def _response(output, *, status="completed"):
    return httpx2.Response(200, json={
        "object": "response", "id": "synthetic_response", "created_at": 0,
        "model": "gpt-6-luna", "status": status,
        "output": [{
            "id": "synthetic_message", "type": "message", "role": "assistant", "status": status,
            "content": [{"type": "output_text", "text": json.dumps(output, ensure_ascii=False), "annotations": []}],
        }],
        "usage": {
            "total_tokens": 90, "input_tokens": 70, "output_tokens": 20,
            "input_tokens_details": {"cached_tokens": 8}, "output_tokens_details": {"reasoning_tokens": 9},
        },
    })


def test_semantic_memory_uses_pinned_sdk_and_disjoint_output_shapes(monkeypatch):
    reqs = []

    def respond(request):
        assert request.url == "https://api.openai.com/v1/responses"
        assert request.headers["OpenAI-Project"] == _SETTINGS.openai_project_id
        data = json.loads(request.content)
        reqs.append(data)
        assert not data["store"] and data["max_output_tokens"] == MAX_SEMANTIC_OUTPUT_TOKENS
        assert data["text"]["format"]["strict"] is True
        request_input = json.loads(data["input"])
        assert "assistant_reply" not in data["input"]
        properties = data["text"]["format"]["schema"]["properties"]
        if len(reqs) == 1:
            assert data["model"] == "gpt-6-luna" and data["reasoning"]["effort"] == "medium"
            assert set(properties) == {"drafts", "lookups"}
            assert request_input["turns"][0]["message"].startswith(_QUOTE)
            return _response({
                "drafts": [_DRAFT],
                "lookups": [{"anchor": {"turn_id": _TURN_ID, "quote": _QUOTE}, "purpose": "connect_experience"}],
            })
        assert data["model"] == "gpt-6.2-sol" and data["reasoning"]["effort"] == "high"
        assert set(properties) == {"accepted", "assessments"}
        assert request_input["drafts"][0]["value"] == _QUOTE
        return _response({"accepted": [0], "assessments": []})

    _fixture_transport(monkeypatch, respond)

    async def run():
        model = OpenAISemanticMemoryExtractor(
            _SETTINGS, stage_models={"verify": "gpt-6.2-sol"},
            stage_efforts={"extract": "medium", "verify": "high"},
        )
        try:
            assert model.model == "gpt-6-luna" and model.model_for("rebuild") == "gpt-6-luna"
            extracted = await model.extract(_WINDOW)
            assert extracted.drafts[0].value == _QUOTE and extracted.lookups[0].anchor.quote == _QUOTE
            assert extracted.run and extracted.run.calls == 1 and extracted.run.estimated_usd is not None
            checked = await model.verify(SemanticMemoryReview(window=_WINDOW, drafts=extracted.drafts))
            assert checked.accepted == (0,)
            assert checked.run and checked.run.reasoning_tokens == 9
        finally:
            await model.aclose()

    asyncio.run(run())
    assert len(reqs) == 2


def test_shared_owner_text_mode_pins_egress_and_filters_ordinary_candidates(monkeypatch):
    quote = "今夜配る月灯便の帯は藍に決めた。見出しが読みやすいから。"
    turn = SemanticTurn(turn_id=_TURN_ID, message=quote, recorded_at=_TIME)
    window = SemanticMemoryWindow(turns=(turn,), shared_owner_text=True)
    calls = []
    proposed = {
        **_DRAFT, "claim": "owner_decision", "facet": "detail", "topic": "月灯便の帯", "value": "藍",
        "attribute": "shared_decision", "evidence": [{"turn_id": _TURN_ID, "quote": quote}],
        "shared_decision": {"commit_evidence": 0, "reason": "見出しが読みやすい"},
    }

    def respond(request):
        body = json.loads(request.content)
        payload = json.loads(body["input"])
        calls.append(payload)
        assert "画像は見えません" in body["instructions"]
        assert "shared_owner_text" not in body["input"]
        message_pack = payload.get("window", payload)
        assert set(message_pack) == {"turns", "memories", "allow_lookup"}
        assert not message_pack["memories"] and not message_pack["allow_lookup"]
        assert message_pack["turns"][0]["message"] == quote
        if len(calls) == 1:
            return _response({"drafts": [proposed], "lookups": []})
        assert "一文字の候補も有効" in body["instructions"]
        assert [draft["claim"] for draft in payload["drafts"]] == ["owner_decision"]
        return _response({"accepted": [0], "assessments": []})

    _fixture_transport(monkeypatch, respond)

    async def run():
        with pytest.raises(ValueError, match="must not carry"):
            SemanticMemoryWindow(turns=(turn,), allow_lookup=True, shared_owner_text=True)
        model = OpenAISemanticMemoryExtractor(_SETTINGS)
        try:
            extracted = await model.extract(window)
            nuisance = SemanticMemoryDraft.model_validate({
                **_DRAFT, "value": "見出しが読みやすい", "topic": "月灯便の帯",
                "evidence": [{"turn_id": _TURN_ID, "quote": quote}],
            })
            review = SemanticMemoryReview(window=window, drafts=(nuisance, *extracted.drafts))
            assert (await model.verify(review)).accepted == (1,)
        finally:
            await model.aclose()

    asyncio.run(run())
    assert len(calls) == 2


def test_verification_binds_index_to_exact_offered_revision_and_draft_after_filtering(monkeypatch):
    old = SemanticTurn(turn_id="b" * 32, message="冬灯文庫の会報は紙版と説明したのは早合点だった。", recorded_at=_TIME)
    new = SemanticTurn(turn_id="c" * 32, message="冬灯文庫の会報は最初から電子版だったよ。", recorded_at=_TIME)
    target = SemanticMemoryRef(
        id="d" * 32, revision=7, content_hash="e" * 64, content="冬灯文庫の会報は紙版",
        timeline=MemoryTimeline(topic="冬灯文庫", attribute="会報の媒体"), kind="semantic", facet="general",
    )
    valid = SemanticMemoryDraft.model_validate({
        "claim": "owner_fact", "facet": "general", "operation": "correct", "topic": "冬灯文庫",
        "attribute": "会報の媒体", "value": "電子版だった", "target_id": target.id,
        "previous_value": "紙版", "time_hint": None,
        "evidence": [{"turn_id": t.turn_id, "quote": t.message} for t in (old, new)],
    })
    invalid = valid.model_copy(update={"value": "冊子版だった"})
    window = SemanticMemoryWindow(turns=(old, new), memories=(target,))

    def respond(request):
        wire = json.loads(json.loads(request.content)["input"])
        assert [d["value"] for d in wire["drafts"]] == ["電子版だった"]
        return _response({
            "accepted": [0],
            "assessments": [{
                "draft_index": 0, "relation": "prior_claim_was_wrong",
                "intent_evidence": 0, "new_value_evidence": 1, "old_value_evidence": 0,
            }],
        })

    _fixture_transport(monkeypatch, respond)

    async def run():
        model = OpenAISemanticMemoryExtractor(_SETTINGS)
        try:
            result = await model.verify(SemanticMemoryReview(window=window, drafts=(invalid, valid)))
            assert result.accepted == (1,)
            check, = result.revision_checks
            assert check.assessment.draft_index == 1
            assert check.target.id == target.id and check.target.revision == target.revision
            assert check.target.content_hash == target.content_hash
        finally:
            await model.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(("output", "failure"), [
    ({"accepted": [0, 0]}, "semantic_memory_invalid_verification"),
    ({"accepted": [1]}, "semantic_memory_invalid_verification"),
    ({"accepted": ["0"]}, "semantic_memory_model_invalid_structure"),
    ({"accepted": [0], "drafts": []}, "semantic_memory_model_invalid_structure"),
])
def test_verifier_cannot_add_or_retarget_drafts(monkeypatch, output, failure):
    _fixture_transport(monkeypatch, lambda _: _response(output))

    async def run():
        model = OpenAISemanticMemoryExtractor(_SETTINGS)
        try:
            draft = SemanticMemoryDraft.model_validate(_DRAFT)
            with pytest.raises(RuntimeError, match=f"^{failure}$"):
                await model.verify(SemanticMemoryReview(window=_WINDOW, drafts=(draft,)))
        finally:
            await model.aclose()

    asyncio.run(run())


def test_sensitive_input_never_reaches_the_request_and_api_errors_are_sanitized(monkeypatch):
    calls = 0

    def respond(_):
        nonlocal calls
        calls += 1
        return httpx2.Response(429, json={"error": {"code": "insufficient_quota", "message": "private diagnostic"}})

    _fixture_transport(monkeypatch, respond)

    async def run():
        model = OpenAISemanticMemoryExtractor(_SETTINGS)
        try:
            for private in (
                "電話番号は記録しないで", "ｈｔｔｐｓ：／／example.invalid", "覚えないで",
                "今の説明すごく良かった。あとはオフレコでお願い", "この発言はクラウドに送らないで",
            ):
                bypassed = _WINDOW.model_copy(update={"turns": (_WINDOW.turns[0].model_copy(
                    update={"message": private},
                ),)})
                with pytest.raises(ValueError, match="refuses sensitive or withheld"):
                    await model.extract(bypassed)
            assert calls == 0
            with pytest.raises(ReflectionModelFailure, match="^quota$"):
                await model.extract(_WINDOW)
        finally:
            await model.aclose()

    asyncio.run(run())
    assert calls == 1


def test_model_refusal_has_safe_distinct_failure_code(monkeypatch):
    def respond(_):
        return httpx2.Response(200, json={
            "object": "response", "id": "synthetic_response", "created_at": 0, "model": "gpt-6-luna",
            "status": "completed", "output": [{
                "id": "synthetic_message", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "refusal", "refusal": "private example text"}],
            }],
        })

    _fixture_transport(monkeypatch, respond)

    async def run():
        model = OpenAISemanticMemoryExtractor(_SETTINGS)
        try:
            with pytest.raises(SemanticMemoryModelError, match="^semantic_memory_model_refusal$") as failure:
                await model.extract(_WINDOW)
            assert failure.value.code == "model_refusal"
        finally:
            await model.aclose()

    asyncio.run(run())


def test_lookup_only_result_can_be_rebuilt_with_a_bound_match_then_independently_verified(monkeypatch):
    match = SemanticMemoryRef(
        id="b" * 32, revision=7, content_hash="c" * 64, content="短波ラジオは平日に組み立てていた。",
        timeline=MemoryTimeline(topic="短波ラジオ", attribute="組み立て"), kind="semantic", facet="project",
    )
    calls = 0

    def respond(request):
        nonlocal calls
        calls += 1
        payload = json.loads(request.content)
        schema = payload["text"]["format"]["schema"]["properties"]
        body = json.loads(payload["input"])
        assert payload["store"] is False and payload["text"]["format"]["strict"] is True
        if calls == 1:
            assert set(schema) == {"drafts", "lookups"}
            return _response({
                "drafts": [],
                "lookups": [{"anchor": {"turn_id": _TURN_ID, "quote": _QUOTE}, "purpose": "check_correction"}],
            })
        if calls == 2:
            assert set(schema) == {"drafts"}
            assert body["prior"] == [] and body["matched_ids"] == [match.id]
            assert body["window"]["memories"][0]["revision"] == 7 and body["window"]["allow_lookup"] is False
            return _response({"drafts": [{**_DRAFT, "operation": "change", "target_id": match.id,
                                          "previous_value": "平日"}]})
        assert set(schema) == {"accepted", "assessments"}
        assert body["drafts"][0]["target_id"] == match.id
        return _response({"accepted": []})

    _fixture_transport(monkeypatch, respond)

    async def run():
        model = OpenAISemanticMemoryExtractor(_SETTINGS)
        try:
            initial = await model.extract(_WINDOW)
            assert initial.drafts == () and initial.lookups
            expanded = _WINDOW.model_copy(update={"memories": (match,), "allow_lookup": False})
            with pytest.raises(ValueError, match="offered search snapshot"):
                await model.rebuild(expanded, initial.drafts, matched_ids=("d" * 32,))
            with pytest.raises(ValueError, match="forbids recursive search"):
                await model.rebuild(_WINDOW.model_copy(update={"memories": (match,)}),
                                    initial.drafts, matched_ids=(match.id,))
            rebuilt = await model.rebuild(expanded, initial.drafts, matched_ids=(match.id,))
            assert rebuilt.lookups == () and rebuilt.drafts[0].target_id == match.id
            final = await model.verify(SemanticMemoryReview(window=expanded, drafts=rebuilt.drafts))
            assert final.accepted == ()
        finally:
            await model.aclose()

    asyncio.run(run())
    assert calls == 3


def test_verifier_skips_unsafe_model_candidates_without_discarding_other_indices(monkeypatch):
    calls = 0

    def respond(request):
        nonlocal calls
        calls += 1
        assert not any(word in request.content.decode("utf-8") for word in ("秘密鍵", "ありもしない証拠"))
        assert len(json.loads(json.loads(request.content)["input"])["drafts"]) == 1
        return _response({"accepted": [0]})

    _fixture_transport(monkeypatch, respond)

    async def run():
        model = OpenAISemanticMemoryExtractor(_SETTINGS)
        try:
            safe = SemanticMemoryDraft.model_validate(_DRAFT)
            blocked = safe.model_copy(update={"scope_hint": "秘密鍵"})
            invented = SemanticMemoryDraft.model_validate({
                **_DRAFT, "evidence": [{"turn_id": _TURN_ID, "quote": "ありもしない証拠"}],
            })
            result = await model.verify(SemanticMemoryReview(window=_WINDOW, drafts=(blocked, invented, safe)))
            assert result.accepted == (2,)
            assert (await model.verify(
                SemanticMemoryReview(window=_WINDOW, drafts=(blocked, invented))
            )).accepted == ()
        finally:
            await model.aclose()

    asyncio.run(run())
    assert calls == 1
