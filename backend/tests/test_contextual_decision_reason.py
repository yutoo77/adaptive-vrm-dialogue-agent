from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_openai_semantic_memory import _fixture_transport, _response

from app.automatic_evidence import AutomaticMemoryEvidence, OwnerMemorySignal
from app.config import Settings
from app.conversation import ADOPTED_DECISION_SECONDS, ConversationMemoryStore
from app.longitudinal_memory import MemorySourceRef, MemoryTimeline, shared_decision_content
from app.main import create_app
from app.openai_semantic_memory import OpenAISemanticMemoryExtractor
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider
from app.semantic_memory import (
    ADOPTED_DECISION_TOPIC,
    ADOPTED_DECISION_VALUE,
    MemoryRevisionAssessment,
    SemanticMemoryDraft,
    SemanticMemoryWriter,
    SemanticTurn,
    bind_memory_revision,
)

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
TOPIC = "サークル展示の目印"
CHOICE = "雨色の紙札"
OLD = "入口から読みやすかった"
NEW = "車輪の動線を避けられたから"
CORRECTION = f"あ、違うのはそこの理由ね。本当は{NEW}。"
QUESTION = f"昨日一緒に決めた{TOPIC}は、何を選んだんだっけ？"
SESSION = "reason_correction_synthetic"


def _seed(store: PersistentMemoryStore):
    at = store.clock_now() - timedelta(days=1)
    row, _ = store.save_automatic(
        shared_decision_content(TOPIC, CHOICE, OLD, options=(CHOICE, "木札"), conditions=("屋内展示",)),
        AutomaticMemoryEvidence(
            origin="owner_decision", decision_provenance="local_visual_grounded", date_precision="turn",
            signals=(OwnerMemorySignal(request_id="1" * 32, recorded_at=at, quote="うん、そっちでいこう"),),
        ),
        kind="episodic", facet="detail",
        timeline=MemoryTimeline(horizon="episode", attribute="shared_decision", topic=TOPIC, occurred_at=at),
    )
    return row


def _source(row) -> MemorySourceRef:
    return MemorySourceRef(id=row.id, revision=row.revision, content_hash=row.content_hash)


def _draft(turn_id: str, target_id: str, message: str = CORRECTION) -> SemanticMemoryDraft:
    return SemanticMemoryDraft.model_validate({
        "claim": "owner_decision", "facet": "detail", "operation": "correct", "attribute": "shared_decision",
        "topic": ADOPTED_DECISION_TOPIC, "value": ADOPTED_DECISION_VALUE, "target_id": target_id,
        "previous_value": None, "time_hint": None,
        "evidence": [{"turn_id": turn_id, "quote": message}],
        "shared_decision": {"reason": NEW, "commit_evidence": 0, "correction": "adopted_reason"},
    })


def _assessment() -> MemoryRevisionAssessment:
    return MemoryRevisionAssessment(
        draft_index=0, relation="prior_claim_was_wrong", intent_evidence=0, new_value_evidence=0,
        old_value_evidence=None,
    )


@pytest.mark.parametrize("mode", ["no_anchor", "stale", "competing", "quote", "valid"])
def test_contextual_reason_commit_cannot_replace_the_choice_or_date(mode: str) -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: NOW)
    row = _seed(store)
    source = _source(row)
    message = f"別の案内板の件だよ。{CORRECTION}" if mode == "competing" else (
        f"先生が「{CORRECTION}」と言っていた" if mode == "quote" else CORRECTION
    )
    turns = (SemanticTurn(turn_id="2" * 32, message=message, recorded_at=NOW),)
    draft = _draft(turns[0].turn_id, row.id)
    check = bind_memory_revision(_assessment(), source, draft, turns)
    if mode == "stale":
        store.update(row.id, row.content.replace(OLD, "印刷がきれいだった"), expected_revision=row.revision)
    elif mode == "competing":
        store.create_shared_decision("別の案内板", "赤札", "入口に置くため")
    result = SemanticMemoryWriter(store).apply(
        turns, (), (draft,), (0,), revision_checks=(check,),
        adopted_decision=None if mode == "no_anchor" else (turns[0].turn_id, source),
    )
    if mode == "valid":
        saved, = result.saved
        assert saved.id == row.id and saved.revision == row.revision + 1 and saved.timeline == row.timeline
        assert saved.content == row.content.replace(OLD, NEW)
        assert saved.automatic_evidence.decision_provenance == "local_visual_grounded"
    else:
        assert not result.saved


def test_adopted_decision_stays_in_ram_and_requires_latest_committed_dependency() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: NOW)
    source = _source(_seed(store))
    ram = ConversationMemoryStore()
    ram.append_turn(SESSION, "前に何を選んだ？", CHOICE, adopted_decision=source)
    assert ram.recent_adopted_decision(SESSION) is None
    dependencies = ((source.id, source.revision, source.content_hash),)
    ram.append_turn(SESSION, QUESTION, CHOICE, dependencies, adopted_decision=source)
    assert ram.recent_adopted_decision(SESSION) == source
    assert ram.recent_adopted_decision(SESSION, now=10**15 + ADOPTED_DECISION_SECONDS) is None
    ram.append_turn(SESSION, "別のことを話そう", "うん")
    assert ram.recent_adopted_decision(SESSION) is None


class _CaptureProvider(MockProvider):
    def __init__(self, *, external=False):
        super().__init__()
        if external:
            self.name = "openai"
        self.contexts = []

    async def generate_reply(self, message, context, response_style, request_id):
        self.contexts.append(context)
        reply = await super().generate_reply(message, context, response_style, request_id)
        if message == QUESTION and context.relevant_memories:
            return replace(reply, text=f"{CHOICE}だったね。{OLD}と思ってたよ。")
        return reply


def test_contextual_reason_from_local_recall_uses_only_opaque_adoption_in_openai(tmp_path: Path, monkeypatch) -> None:
    async def exercise():
        store = PersistentMemoryStore(tmp_path / "contextual.db", clock=lambda: NOW)
        row = _seed(store)
        payloads = []

        def respond(request):
            data = json.loads(request.content)
            payload = json.loads(data["input"])
            payloads.append(payload)
            window = payload.get("window", payload)
            anchor = window["adopted_decision"]
            assert set(anchor) == {"id", "revision", "turn_id", "purpose"}
            assert anchor["id"] == row.id and anchor["purpose"] == "correct_reason"
            assert all(value not in data["input"] for value in (TOPIC, CHOICE, OLD, row.content_hash))
            if "drafts" not in payload:
                return _response({
                    "drafts": [_draft(anchor["turn_id"], row.id).model_dump(mode="json")], "lookups": [],
                })
            return _response({"accepted": [0], "assessments": [_assessment().model_dump(mode="json")]})

        _fixture_transport(monkeypatch, respond)
        extractor = OpenAISemanticMemoryExtractor(Settings(
            openai_api_key="synthetic-only", openai_organization_id="org-testPersonal",
            openai_project_id="proj_testSemantic", experience_reflection_model="gpt-6-luna",
        ))
        provider = _CaptureProvider()
        app = create_app(Settings(), provider=provider, persistent_memory_store=store, semantic_extractor=extractor)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                policy = (await client.get("/api/learning-consents")).json()["memory"]
                consent = await client.patch("/api/learning-consents", json={
                    "purpose": "memory", "allowed": True, "expected_revision": policy["revision"],
                })
                before = await client.post("/api/dialogue", json={"message": QUESTION, "session_id": SESSION})
                assert before.is_success and CHOICE in before.text
                after = await client.post("/api/dialogue", json={
                    "message": CORRECTION, "session_id": SESSION, "auto_learn_memory": True,
                    "auto_memory_external": True, "memory_consent_revision": consent.json()["memory"]["revision"],
                })
                assert after.is_success
                try:
                    async with asyncio.timeout(5):
                        while store.get(row.id).revision == row.revision:
                            await asyncio.sleep(.02)
                except TimeoutError:
                    state = (await client.get(f"/api/dialogue/sessions/{SESSION}/semantic-memory")).json()
                    pytest.fail(f"Correction not persisted: {state!r}, requests={len(payloads)}")
                revised = store.get(row.id)
                assert revised.timeline == row.timeline and revised.content == row.content.replace(OLD, NEW)
                assert len(payloads) == 2

        # The ordinary OpenAI provider itself cannot receive the protected
        # past episode (named/relative-date recall and direct inventory).
        remote = _CaptureProvider(external=True)
        remote_app = create_app(Settings(), provider=remote, persistent_memory_store=store)
        async with remote_app.router.lifespan_context(remote_app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=remote_app), base_url="http://127.0.0.1",
            ) as client:
                for message in (QUESTION, "覚えていることを一覧で見せて"):
                    response = await client.post("/api/dialogue", json={"message": message, "session_id": SESSION})
                    assert response.is_success
                assert len(remote.contexts) == 2
                assert all(not context.relevant_memories for context in remote.contexts)

    asyncio.run(exercise())
