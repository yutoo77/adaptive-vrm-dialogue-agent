from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.automatic_evidence import AutomaticMemoryEvidence, OwnerMemorySignal
from app.config import Settings
from app.longitudinal_memory import MemoryTimeline, shared_decision_content
from app.main import create_app
from app.memory_retrieval import MemoryRetriever
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, OpenAIProvider

TOPIC = "朝凪譜面台"
QUESTION = "朝凪譜面台は、人が行き交う展示の中央にも置きやすい案にできそう？"


def test_ordinary_dialogue_retrieves_episode_only_as_supplement_and_never_substitutes_for_a_field() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        prior, _ = store.create_shared_decision(TOPIC, "畳める脚", "動線が細くなるため")
        current, _ = store.create(
            "朝凪譜面台の料金は1200円。", timeline=MemoryTimeline(horizon="ongoing", topic=TOPIC, attribute="料金"),
        )
        contexts = []

        class Capture(MockProvider):
            async def generate_reply(self, message, context, response_style, request_id):
                contexts.append(context)
                return await super().generate_reply(message, context, response_style, request_id)

        service = create_app(Settings(provider="mock"), provider=Capture(), persistent_memory_store=store)
        with TestClient(service) as app:
            def chat(message: str) -> None:
                result = app.post("/api/dialogue", json={
                    "session_id": "fresh_ordinary_episode", "use_persistent_memory": True, "message": message,
                })
                assert result.status_code == 200

            chat(QUESTION)
            assert not contexts[-1].shared_decision_turn
            episode = next(row for row in contexts[-1].relevant_memories if row.id == prior.id)
            assert episode.provenance and episode.provenance.temporal_status == "event"
            assert "動線が細くなる" in episode.content
            verified_wire = OpenAIProvider._input_items(QUESTION, contexts[-1])
            assert any('attribute="shared_decision"' in item["content"] for item in verified_wire)

            chat("朝凪譜面台の料金は何円？")
            assert tuple(row.id for row in contexts[-1].relevant_memories) == (current.id,)
            assert store.delete(prior.id)
            chat(QUESTION)
            assert not any(row.id == prior.id for row in contexts[-1].relevant_memories)
            assert all("動線が細くなる" not in row.content for row in contexts[-1].recent_messages)


def test_implicit_external_scope_requires_owner_text_and_rechecks_a_competing_choice() -> None:
    at = datetime(2026, 11, 17, 9, tzinfo=UTC)
    with closing(PersistentMemoryStore(":memory:", clock=lambda: at)) as store:
        def choice(topic, choice_name, provenance):
            row, _ = store.save_automatic(
                shared_decision_content(topic, choice_name, "机を広く取るため"),
                AutomaticMemoryEvidence(
                    origin="owner_decision", date_precision="turn", decision_provenance=provenance,
                    signals=(OwnerMemorySignal(request_id="local-test", recorded_at=at, quote=choice_name),),
                ),
                kind="episodic", facet="detail",
                timeline=MemoryTimeline(horizon="episode", topic=topic, attribute="shared_decision", occurred_at=at),
            )
            return row

        shared = choice("水椿の卓", "折り畳み板", "consented_shared_owner_text")
        owner = choice(TOPIC, "小さな天板", "consented_owner_text")
        retriever = MemoryRetriever(store)
        private_query = "水椿の卓は、机が狭い今回にも取り入れられそう？"
        assert not asyncio.run(retriever.retrieve(private_query, episode_permission="owner_text")).hits
        assert asyncio.run(retriever.retrieve(private_query, episode_permission="local")).hits[0].id == shared.id
        initial = asyncio.run(retriever.retrieve(QUESTION, episode_permission="owner_text"))
        assert initial.hits[0].id == owner.id
        choice(TOPIC, "脚の長い卓", "consented_owner_text")
        assert retriever.revalidate(initial).hits == ()
        assert not asyncio.run(retriever.retrieve(QUESTION, episode_permission="owner_text")).hits


def test_high_margin_local_semantic_relevance_does_not_turn_a_generic_howto_into_personal_recall() -> None:
    class LocalEmbeddings:
        model = "local-fixture"
        dimensions = 2

        async def cache_identity(self):
            return "local-fixture-v1"

        async def embed(self, query, documents):
            return ((1.0, 0.0), *(
                (1.0, 0.0) if "鶴首ブース" in doc else (0.5, 0.866) for doc in documents
            ))

    with closing(PersistentMemoryStore.in_memory()) as store:
        wanted, _ = store.create_shared_decision("鶴首ブース", "薄い布の間仕切り", "撤収が楽なため")
        store.create_shared_decision("茶花の名札", "生成りの紙", "文字を大きくしたかった")
        retriever = MemoryRetriever(store, LocalEmbeddings())
        relevant = asyncio.run(retriever.retrieve("催事が終わったらすぐ片づけられる仕切り", episode_permission="local"))
        assert relevant.hits[0].id == wanted.id and relevant.hits[0].reason == "semantic"
        generic = asyncio.run(retriever.retrieve("間仕切りの作り方を教えて", episode_permission="local"))
        assert not generic.hits and generic.selection == "general_question"
