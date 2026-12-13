from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import UTC, datetime, timedelta

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.context_builder import build_context
from app.conversation import ConversationMemoryStore, DialogueContext
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider

SESSION = "synthetic-everyday-owner"


class ObserveContext(MockProvider):
    seen: DialogueContext | None = None

    async def generate_reply(self, message, context, response_style, request_id):
        self.seen = context
        return await super().generate_reply(message, context, response_style, request_id)


def turn(client, text: str, session: str = SESSION, **flags):
    response = client.post("/api/dialogue", json={"message": text, "session_id": session, **flags})
    assert response.status_code == 200, response.text
    return response.json()


def test_opt_in_ordinary_memory_durable_preference_and_next_day_reopen(tmp_path) -> None:
    now = datetime(2026, 11, 20, 12, tzinfo=UTC)
    db = tmp_path / "isolated.sqlite"
    profile = ObserveContext()
    with closing(PersistentMemoryStore(db, clock=lambda: now)) as store:
        app = create_app(Settings(), persistent_memory_store=store, provider=profile)
        with TestClient(app) as client:
            assert not turn(client, "ミント茶が好きです。")["learning_notice"]
            locked = turn(client, "ミント茶が好きです。", use_persistent_memory=False, auto_learn_memory=True)
            assert not locked["learning_notice"]
            assert not store.list()
            result = turn(client, "好きな色は青色です。", auto_learn_memory=True)
            assert result["learning_notice"] and result["saved_memory"] is None
            assert store.active()[0].automatic_evidence is not None
            result = turn(client, "今後は例から説明して。", auto_learn_adaptation=True)
            assert result["learning_notice"]
            assert profile.seen and "身近な具体例から" in (profile.seen.acting_preferences or "")
            assert profile.seen.history_dependencies == ()
            total = store.count()
            assert not turn(client, "今日は短く説明して。", auto_learn_adaptation=True)["learning_notice"]
            assert store.count() == total
    now += timedelta(days=1)
    with closing(PersistentMemoryStore(db, clock=lambda: now)) as store:
        app = create_app(Settings(), persistent_memory_store=store, provider=profile)
        with TestClient(app) as client:
            next_session = "synthetic-everyday-tomorrow"
            turn(client, "私の好きな色を覚えてる？", next_session, auto_learn_memory=True)
            assert profile.seen and any("青色" in row.content for row in profile.seen.relevant_memories)
            assert turn(
                client, "好きな色は青色じゃなくて緑色だった。", next_session, auto_learn_memory=True,
            )["learning_notice"]
            turn(client, "私の好きな色を覚えてる？", next_session, auto_learn_memory=True)
            assert profile.seen and any("緑色" in row.content for row in profile.seen.relevant_memories)
            assert not any("青色" in row.content for row in profile.seen.relevant_memories)
            turn(client, "この仕組みについて教えて。", next_session, auto_learn_adaptation=True)
            assert profile.seen and "身近な具体例から" in (profile.seen.acting_preferences or "")
            turn(client, "これからは例からじゃなくて、原理から説明して。", next_session, auto_learn_adaptation=True)
            assert profile.seen and "全体像か原則" in (profile.seen.acting_preferences or "")
            assert sum(row.adaptation is not None for row in store.active()) == 1


def test_revised_memory_does_not_remove_owner_topic_or_reuse_stale_assistant() -> None:
    history = ConversationMemoryStore()
    dependency = ("1" * 32, 1, "a")
    history.append_turn(SESSION, "冊子の表紙に余白を足す相談の続き", "古い記憶では青色です。", (dependency,))
    history.append_turn(SESSION, "画像の中の文字", "画像の古い読み取り", (dependency,), visual_scope="image")
    context = history.context(
        SESSION, memory_versions={dependency[0]: (2, "b")}, preserve_corrected_thread=True,
    )
    built = build_context(context, "じゃあその続き", "balanced", adapt=True)
    assert "表紙に余白" in (built.session_summary or "")
    assert "現" in (built.session_summary or "") and "記憶では青色" not in (built.session_summary or "")
    assert "画像の中の文字" not in (built.session_summary or "")
    assert not built.recent_messages
    assert not history.context(SESSION, memory_versions={}, preserve_corrected_thread=True).corrected_thread


def test_joint_choice_is_saved_only_after_the_owner_commits_and_remembered_next_day() -> None:
    now = datetime(2026, 11, 20, 12, tzinfo=UTC)
    with closing(PersistentMemoryStore(":memory:", clock=lambda: now)) as store:
        with TestClient(create_app(Settings(), persistent_memory_store=store)) as client:
            still = {"auto_learn_memory": True, "shared_learning_target": "a" * 36}
            turn(client, "ランプの配置は右のランプがいいな。", **still)
            turn(client, "机が暗いから。", **still)
            assert not store.list()
            result = turn(client, "じゃあこれにする。", **still)
            assert "記憶" in result["learning_notice"]
            (decision,) = store.active()
            assert decision.automatic_evidence and decision.automatic_evidence.origin == "owner_decision"
            assert len(decision.automatic_evidence.signals) == 3
            assert "a" * 36 not in decision.content
            now += timedelta(days=1)
            recall = turn(client, "昨日一緒に選んだものの理由を教えて。", "synthetic-choice-tomorrow")
            assert "机が暗い" in recall["reply"] and "右のランプ" in recall["reply"]


def test_cancel_before_commit_cannot_trigger_automatic_record() -> None:
    async def run() -> None:
        entered = asyncio.Event()

        class HeldProvider(MockProvider):
            async def generate_reply(self, message, context, response_style, request_id):
                entered.set()
                await asyncio.Event().wait()

        with closing(PersistentMemoryStore.in_memory()) as store:
            app = create_app(Settings(), persistent_memory_store=store, provider=HeldProvider())
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                pending = asyncio.create_task(client.post("/api/dialogue/stream", json={
                    "session_id": SESSION, "message": "好きな色は藤色です。", "auto_learn_memory": True,
                }))
                await asyncio.wait_for(entered.wait(), 3)
                cancelled = await client.delete(f"/api/dialogue/sessions/{SESSION}/active")
                assert cancelled.json()["cancelled"]
                response = await asyncio.wait_for(pending, 3)
                assert '"type":"complete"' not in response.text.replace(" ", "")
                assert not store.list()

    asyncio.run(run())
