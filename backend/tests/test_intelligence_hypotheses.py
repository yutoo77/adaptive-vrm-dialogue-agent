import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation import ConversationMemoryStore, DialogueContext
from app.everyday_memory import EverydayMemory
from app.experience_evidence import EvidenceReference
from app.main import create_app
from app.memory_hypothesis import classify_applicability, is_hypothesis, relevant_hypothesis
from app.openai_semantic_memory import SemanticMemoryExtraction
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, OpenAIProvider
from app.semantic_memory import SemanticMemoryDraft, SemanticMemoryWriter, SemanticTurn

TOPIC = "数の比較"
TENDENCY = "表にしてから説明すると違いをつかみやすい"
FIRST = "昨日の数の比較では項目を横にそろえた図が助けになった。"
SECOND = "旅費の見直しでも数の比較を一覧表にしてみたら、行き先の違いを理解できた。"


def _turn(index: int, message: str) -> SemanticTurn:
    return SemanticTurn(turn_id=f"{index:032x}", recorded_at=datetime(2026, 1, 1, tzinfo=UTC), message=message)


def _draft(
    turn: SemanticTurn, *, refutes: str | None = None, supports: str | None = None,
) -> SemanticMemoryDraft:
    return SemanticMemoryDraft(
        claim="inference", facet="general", attribute="presentation_format", topic=TOPIC, value=TENDENCY,
        operation="correct" if refutes else "create", target_id=refutes or supports,
        previous_value=None, time_hint=None,
        evidence=(EvidenceReference(turn_id=turn.turn_id, quote=turn.message),),
    )


def test_external_primary_has_no_local_save_even_when_local_recognizes_the_fact() -> None:
    store = PersistentMemoryStore.in_memory()
    try:
        local = EverydayMemory(store)
        message = "私の好きな飲み物はほうじ茶です。"
        assert not local.apply_committed("one", message, "one", enabled=True, semantic_authority=True).saved
        assert not store.list()
        assert local.apply_committed("one", message, "two", enabled=True).saved
    finally:
        store.close()


@pytest.mark.parametrize("inapplicable", ["another_topic", "forget", "refute", "stop_use"])
def test_hypothesis_stays_out_of_facts_and_has_a_reversible_effect(inapplicable: str) -> None:
    store = PersistentMemoryStore.in_memory()
    try:
        writer = SemanticMemoryWriter(store)
        first = _turn(1, FIRST)
        second = _turn(2, SECOND)
        saved = writer.apply((first,), (), (_draft(first),), (0,)).saved
        assert len(saved) == 1 and is_hypothesis(saved[0])
        assert not store.active()
        assert relevant_hypothesis(TOPIC, saved) is None
        duplicate = _turn(3, FIRST)
        target = saved[0].id
        assert not writer.apply((duplicate,), saved, (_draft(duplicate, supports=target),), (0,)).saved
        saved = writer.apply((second,), saved, (_draft(second, supports=target),), (0,)).saved
        assert len(saved) == 1 and not store.active()
        row = relevant_hypothesis(TOPIC, store.active(include_hypotheses=True))
        assert row is not None and len(row.automatic_evidence.signals) == 2
        if inapplicable == "forget":
            assert store.delete(row.id, expected_revision=row.revision)
        elif inapplicable == "stop_use":
            store.set_enabled(row.id, False, expected_revision=row.revision)
        elif inapplicable == "refute":
            correction = _turn(4, "さっきの表についての捉え方は違うよ。項目は一つずつ話す方が整理しやすかった。")
            retired = writer.apply((correction,), (row,), (_draft(correction, refutes=row.id),), (0,)).saved
            assert len(retired) == 1 and not retired[0].enabled
        query = "気楽な会話" if inapplicable == "another_topic" else TOPIC
        assert relevant_hypothesis(query, store.active(include_hypotheses=True)) is None
    finally:
        store.close()


def test_semantic_link_does_not_require_identical_words_and_reformation_starts_at_one() -> None:
    first_at = datetime(2026, 1, 1, tzinfo=UTC)
    now = first_at
    store = PersistentMemoryStore(":memory:", clock=lambda: now)
    try:
        writer = SemanticMemoryWriter(store)
        first = _turn(1, "設計講座では構成の絵が最初に見えたおかげで飲み込みやすかった。")
        row = writer.apply((first,), (), (_draft(first),), (0,)).saved[0]
        now += timedelta(days=3)
        second = _turn(2, "今朝の変電設備の研修で、部品を絵に並べたら腹落ちしたよ。").model_copy(
            update={"recorded_at": now}
        )
        paraphrase = _draft(second, supports=row.id).model_copy(
            update={"topic": "設備の理解", "value": "概念の配置を見せると飲み込みやすい"}
        )
        linked = writer.apply((second,), (row,), (paraphrase,), (0,)).saved[0]
        assert linked.id == row.id and linked.content == row.content
        assert len(linked.automatic_evidence.signals) == 2
        assert relevant_hypothesis("変圧器は何をしているの？", (linked,), semantic={linked.id: .83}) == linked
        assert relevant_hypothesis("こんばんは", (linked,), semantic={linked.id: .2}) is None
        applicable = classify_applicability((.24, .12, .17), model="embeddinggemma:latest")
        assert relevant_hypothesis("変圧器の仕組みは？", (linked,), applicability=applicable) == linked
        assert classify_applicability((.23, .22, .15), model="embeddinggemma") is None
        assert classify_applicability((.15, .16, .09), model="embeddinggemma") is None
        now += timedelta(days=22)
        assert not writer.apply((second,), (linked,), (paraphrase,), (0,)).saved
        third = _turn(3, "路線計画の講座で模式図を見たら、乗り継ぎの違いが分かったよ。").model_copy(
            update={"recorded_at": now}
        )
        reformed = writer.apply((third,), (linked,), (_draft(third, supports=row.id),), (0,)).saved[0]
        assert reformed.id == linked.id
        assert tuple(signal.request_id for signal in reformed.automatic_evidence.signals) == (third.turn_id,)
        assert relevant_hypothesis("変圧器は何？", (reformed,), semantic={reformed.id: .9}) is None
        store.set_enabled(row.id, False, expected_revision=reformed.revision)
        assert not writer.apply((third,), (reformed,), (_draft(third, supports=row.id),), (0,)).saved
    finally:
        store.close()


def test_hypothesis_in_normal_dialogue_is_separate_and_not_given_as_a_fact(tmp_path: Path) -> None:
    class CapturingMock(MockProvider):
        name = "openai"
        seen: DialogueContext

        async def generate_reply(self, message, context, response_style, request_id):
            self.seen = context
            return await super().generate_reply(message, context, response_style, request_id)

    class NoExtraction:
        model = "gpt-6-luna"

        async def extract(self, _window):
            return SemanticMemoryExtraction(drafts=())

    store = PersistentMemoryStore(tmp_path / "synthetic.sqlite3")
    provider = CapturingMock()
    try:
        writer = SemanticMemoryWriter(store)
        first, second = _turn(1, FIRST), _turn(2, SECOND)
        row = writer.apply((first, second), (), (
            _draft(first).model_copy(update={"evidence": (*_draft(first).evidence, *_draft(second).evidence)}),
        ), (0,)).saved[0]
        app = create_app(
            Settings(), provider=provider, persistent_memory_store=store, semantic_extractor=NoExtraction(),
        )
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 43210)) as client:
            prior = client.get("/api/learning-consents").json()["memory"]["revision"]
            enabled = client.patch("/api/learning-consents", json={
                "purpose": "memory", "allowed": True, "expected_revision": prior,
            }).raise_for_status().json()["memory"]["revision"]

            def chat(revision=enabled):
                response = client.post("/api/dialogue", json={
                    "message": "数の比較を分かりやすく説明して。", "session_id": "synthetic_hypothesis_dialogue",
                    "adaptive_context": True, "use_persistent_memory": True,
                    "auto_learn_memory": True, "auto_memory_external": True, "memory_consent_revision": revision,
                })
                assert response.is_success
                return provider.seen

            context = chat()
            assert context.tentative_hint == row.content and not context.relevant_memories
            payload = str(OpenAIProvider._input_items("数の比較を説明して。", context))
            assert "<tentative_hint>" in payload and "本人の明示指示・事実・方針ではありません" in payload
            assert "<relevant_long_term_memories>" not in payload
            assert client.patch("/api/learning-consents", json={
                "purpose": "memory", "allowed": False, "expected_revision": enabled,
            }).is_success
            assert chat().tentative_hint is None
            deleted = client.delete(f"/api/memories/{row.id}")
            assert deleted.is_success
            assert chat().tentative_hint is None
    finally:
        store.close()


@pytest.mark.parametrize("withdrawal", ["grant", "session"])
def test_withdrawn_hypothesis_grant_cancels_only_the_dependent_turn(tmp_path: Path, withdrawal: str) -> None:
    async def exercise() -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        session = "synthetic-grant-hypothesis"

        class WaitingProvider(MockProvider):
            name = "openai"

            async def generate_reply(self, message, context, response_style, request_id):
                if context.tentative_hint:
                    entered.set()
                    await release.wait()
                return await super().generate_reply(message, context, response_style, request_id)

        class NoExtraction:
            model = "gpt-6-luna"

            async def extract(self, _window):
                return SemanticMemoryExtraction(drafts=())

        store = PersistentMemoryStore(tmp_path / "synthetic-hypothesis-revoke.sqlite3")
        history = ConversationMemoryStore()
        try:
            first, second = _turn(1, FIRST), _turn(2, SECOND)
            draft = _draft(first).model_copy(update={"evidence": (*_draft(first).evidence, *_draft(second).evidence)})
            row, = SemanticMemoryWriter(store).apply((first, second), (), (draft,), (0,)).saved
            app = create_app(Settings(), provider=WaitingProvider(), conversation_store=history,
                             persistent_memory_store=store, semantic_extractor=NoExtraction())
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 43210)),
            ) as client:
                grant = "/api/learning-consents"
                previous = (await client.get(grant)).json()["memory"]["revision"]
                revision = (await client.patch(grant, json={
                    "purpose": "memory", "allowed": True, "expected_revision": previous,
                })).raise_for_status().json()["memory"]["revision"]
                body = {"message": "数の比較を分かりやすく説明して。", "session_id": session,
                        "adaptive_context": True, "auto_learn_memory": True, "auto_memory_external": True,
                        "memory_consent_revision": revision}
                task = asyncio.create_task(client.post("/api/dialogue", json=body))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    if withdrawal == "grant":
                        (await client.patch(grant, json={
                            "purpose": "memory", "allowed": False, "expected_revision": revision,
                        })).raise_for_status()
                    else:
                        (await client.delete(f"/api/dialogue/sessions/{session}/semantic-memory")).raise_for_status()
                        assert (await client.get(grant)).json()["memory"]["allowed"] is True
                        body = {**body, "auto_learn_memory": False, "auto_memory_external": False}
                    result = await asyncio.wait_for(asyncio.shield(task), timeout=2)
                    assert result.status_code == 409 and result.json()["detail"]["code"] == "dialogue_cancelled"
                    assert not history.history(session)
                    assert store.get(row.id).revision == row.revision  # revocation does not delete the hypothesis
                    assert (await client.post("/api/dialogue", json=body)).status_code == 200
                finally:
                    release.set()
                    await asyncio.gather(task, return_exceptions=True)
        finally:
            store.close()

    asyncio.run(exercise())
