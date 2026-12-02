from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation import ConversationMemoryStore, ConversationMessage, DialogueContext
from app.depth_routing import DEEP_MODEL, DepthBudget
from app.living_policy import ProactiveOptions, ProactivePolicy, plan_memory_query
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.memory_retrieval import MemoryRetriever
from app.persistent_memory import PersistentMemoryStore
from app.speech_stage import SpeechStageCue, SpeechStageGate


def test_contextual_recall_and_explicit_time_do_not_use_an_unrelated_memory() -> None:
    store = PersistentMemoryStore.in_memory()
    old, _ = store.create(
        "街灯模型の塗装は青。移設前の作品。", kind="episodic",
        timeline=MemoryTimeline(horizon="episode", occurred_at=datetime(2026, 11, 3, tzinfo=UTC)),
    )
    latest, _ = store.create(
        "街灯模型の塗装は黄色。新しい中庭の作品。", kind="episodic",
        timeline=MemoryTimeline(horizon="episode", occurred_at=datetime(2026, 11, 24, tzinfo=UTC)),
    )
    retriever = MemoryRetriever(store)
    history = (ConversationMessage("user", "街灯模型の塗装を比べていましたね。"),)

    async def compare() -> None:
        naive = await retriever.retrieve("それは何色だった？")
        linked = await retriever.retrieve("それは何色だった？", plan=plan_memory_query(
            "それは何色だった？", history, "general",
        ))
        assert not naive.hits
        assert linked.query_mode == "recent_referent"
        assert {row.id for row in linked.hits} == {old.id, latest.id}
        dated = "2026-11-03の街灯模型は何色でしたか？"
        result = await retriever.retrieve(dated, plan=plan_memory_query(dated, (), "general"))
        assert [row.id for row in result.hits] == [old.id]
        for phrase in ("こんにちは！", "それは何色だった？"):
            assert not (await retriever.retrieve(phrase, plan=plan_memory_query(phrase, (), "general"))).hits
        attached = plan_memory_query("その物は何色？", history, "casual", shared_visual=True)
        assert attached.mode == "no_retrieval"

    asyncio.run(compare())


def test_stale_memory_dependency_is_removed_from_both_history_and_reread_summary() -> None:
    conversation = ConversationMemoryStore(max_turns=2)
    dep = ("8" * 32, 1, "x")
    session = "synthetic-filtering"
    conversation.append_turn(session, "前の質問", "廃止された統合記憶の引用", (dep,))
    conversation.append_turn(session, "近い質問", "廃止された引用の言い換え", (dep,))
    conversation.append_turn(session, "別の話題", "無関係な回答")
    before = conversation.context(session, memory_versions={dep[0]: (1, "x")})
    after = conversation.context(session, memory_versions={dep[0]: (2, "y")})
    assert "廃止された" in (before.session_summary or "")
    assert any("廃止された" in row.content for row in before.recent_messages)
    assert not after.session_summary
    assert [row.content for row in after.recent_messages] == ["別の話題", "無関係な回答"]


def test_async_referent_search_drops_still_valid_hits_if_the_referent_expires() -> None:
    async def run() -> None:
        store = PersistentMemoryStore.in_memory()
        anchor, _ = store.create("前に確認した作品リスト")
        color, _ = store.create("街灯模型の塗装は青色。")
        conversation = ConversationMemoryStore()
        session = "synthetic-referent-race"
        conversation.append_turn(
            session, "作っていた街灯模型の塗装について", "この作品リストを参考にしよう。",
            ((anchor.id, anchor.revision, anchor.content_hash),),
        )
        entered, released = asyncio.Event(), asyncio.Event()

        class DelayedEmbedding:
            model = "in-process-test"
            dimensions = 2

            async def cache_identity(self) -> str:
                return "synthetic-vector-space"

            async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
                assert "街灯模型" in query and documents == (color.content,)
                entered.set()
                await released.wait()
                return ((1.0, 0.0),) * (len(documents) + 1)

        app = create_app(
            Settings(), conversation_store=conversation, persistent_memory_store=store,
            embedding_provider=DelayedEmbedding(),
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            pending = asyncio.create_task(client.post("/api/dialogue", json={
                "session_id": session, "message": "それは何色だった？",
            }))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                update = await asyncio.wait_for(client.patch(f"/api/memories/{anchor.id}", json={
                    "content": "作品リストは取り消しました。", "expected_revision": anchor.revision,
                }), timeout=2)
                assert update.status_code == 200
            finally:
                released.set()
                response = await asyncio.wait_for(pending, timeout=2)
            assert response.status_code == 200
            # The hit is still valid; only the reason to recall it disappeared.
            assert store.current_versions({color.id: (color.revision, color.content)}) == {color.id}
            assert response.json()["relevant_memory_count"] == 0

    asyncio.run(run())


def test_depth_budget_persists_consent_and_reservations_without_prompt_storage(tmp_path) -> None:
    path = str(tmp_path / "synthetic-budget.sqlite3")
    budget = DepthBudget(path, DEEP_MODEL, max_calls=3, max_usd=.50)
    today = date(2026, 11, 27)
    question = "複数の条件を比較し、じっくり考えて。"
    assert budget.decide(question, consent=False, today=today).reason == "disabled_by_user"
    assert budget.decide("簡潔に答えて。", consent=True, today=today).reason == "ordinary_turn"
    assert budget.decide("「じっくり考えて」は曲名だよ。", consent=True, today=today).reason == "ordinary_turn"
    assert budget.decide(question + "ただ、短く答えて。", consent=True, today=today).reason == "ordinary_turn"
    assert budget.decide(question, consent=True, today=today).reserved_usd == .352
    budget.close()
    fresh = DepthBudget(path, DEEP_MODEL, max_calls=3, max_usd=.50)
    assert fresh.decide(question, consent=True, today=today).reason == "daily_budget"
    assert fresh.decide(question, consent=True, today=date(2026, 11, 28)).use_deep
    fresh.close()


def test_quiet_ignores_checkpoint_and_proactive_suggestion_is_only_at_boundary() -> None:
    store = PersistentMemoryStore.in_memory()
    item, _ = store.create(
        "紙模型を仕上げる", facet="project", timeline=MemoryTimeline(horizon="ongoing", topic="紙模型"),
    )
    policy = ProactivePolicy(cooldown_seconds=100)
    settings = ProactiveOptions(enabled=True, local_minute=12 * 60)
    assert policy.decide(settings, "続きはあとにしよう", "general", (item,), has_image=False, turns=1).action == "wait"
    assert policy.decide(settings, "紙模型は今日はここまで", "consultation", (item,), has_image=False, turns=2,
                         now=1).reason == "quiet"
    assert policy.decide(settings.model_copy(update={"local_minute": 37}), "続き", "casual", (item,),
                         has_image=False, turns=2, now=2).reason == "quiet"
    decision = policy.decide(settings, "紙模型は一区切り", "development", (item,), has_image=False, turns=2, now=3)
    assert decision.action == "suggest" and decision.revision == item.revision
    assert policy.decide(settings, "続き", "casual", (item,), has_image=False, turns=3, now=4).reason == "cooldown"


def test_completed_typed_cues_are_matched_to_the_closed_spoken_interval() -> None:
    gate = SpeechStageGate(DialogueContext((), purpose="consultation"))
    direction = {"intent": "celebrate", "delivery": "animated", "focus": "shared", "intensity": .5}
    metadata = [
        {"segment_index": 0, "tail": "聴くよ。」", "direction": direction},
        {"segment_index": 1, "tail": "実際とは違う。", "direction": direction},
    ]
    prefix = json.dumps({"beats": metadata}, ensure_ascii=False)[:-1] + ', "reply":'
    for fragment in (prefix[:8], prefix[8:39], prefix[39:]):
        gate.observe(fragment)
    assert gate.emit("「静かに聴くよ。") == ("「静かに聴くよ。",)
    result = gate.emit("」そ")
    assert len(result) == 3 and isinstance(result[0], SpeechStageCue)
    assert result[0].direction.delivery == "subdued"
    assert result[0].direction.focus == "partner"
    assert result[0].text == "「静かに聴くよ。」"
    assert result[1:] == ("」", "そ")
    assert gate.emit("れが本文。", flush=True) == ("れが本文。",)


def test_timed_gate_releases_every_character_once_if_the_model_omits_the_boundary() -> None:
    gate = SpeechStageGate(DialogueContext(()))
    gate.observe('{"beats":[{"segment_index":0,"tail":"短い文。","direction":'
                 '{"intent":"neutral","intensity":0.2,"delivery":"steady","focus":"partner"}}]}')
    assert gate.emit("一部のみ") == ("一部のみ",)
    assert gate.emit("追記") == ("追記",)
    assert gate.emit("", flush=True) == ()


def test_follow_up_draft_stops_when_source_changes_after_approval(tmp_path) -> None:
    store = PersistentMemoryStore(tmp_path / "synthetic-cross-day.sqlite3")
    first, _ = store.create("展示の紙模型を選んだ。", facet="project", timeline=MemoryTimeline(
        horizon="ongoing", topic="展示模型", occurred_at=datetime(2026, 11, 10, tzinfo=UTC),
    ))
    second, _ = store.create("展示の紙模型の照明を検討している。", facet="project", timeline=MemoryTimeline(
        horizon="ongoing", topic="展示模型", occurred_at=datetime(2026, 11, 24, tzinfo=UTC),
    ))
    app = create_app(Settings(), persistent_memory_store=store)
    with TestClient(app) as client:
        groups = client.get("/api/memory-consolidation/suggested").json()
        assert len(groups) == 1
        assert groups[0]["topic"] == "展示模型"
        assert set(groups[0]["source_ids"]) == {first.id, second.id}
        proposal = client.post("/api/memory-consolidation/propose", json={"source_ids": [first.id, second.id]}).json()
        write = client.post("/api/memory-consolidation/approve", json={
            "content": "展示模型で紙模型を選び、照明を検討中。",
            "timeline": proposal["timeline"], "sources": proposal["sources"],
        })
        assert write.status_code == 200, write.text
        derived = write.json()["item"]
        assert not client.get("/api/memory-consolidation/suggested").json()
    reopened = PersistentMemoryStore(store.database_path)
    with TestClient(create_app(Settings(), persistent_memory_store=reopened)) as client:
        session = "synthetic-second-client-living"
        baseline = client.post("/api/dialogue", json={
            "session_id": session, "message": "覚えている展示模型の進捗は？",
        }).json()
        assert any(item["id"] == derived["id"] for item in baseline["ai_context"]["memory_refs"])
        path = f'/api/memories/{derived["id"]}/follow-up?revision={derived["revision"]}'
        assert client.get(path).status_code == 200
        client.patch(f"/api/memories/{second.id}", json={
            "content": "展示の紙模型の照明は検討を終了した。", "expected_revision": second.revision,
        }).raise_for_status()
        assert client.get(path).status_code == 409
        later = client.post("/api/dialogue", json={
            "session_id": session, "message": "展示模型の進捗は？",
        }).json()
        assert all(item["id"] != derived["id"] for item in later["ai_context"]["memory_refs"])
    store.close()
    reopened.close()
