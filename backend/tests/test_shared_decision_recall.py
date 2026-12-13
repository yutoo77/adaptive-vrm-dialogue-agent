from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.context_builder import build_context
from app.conversation import DialogueContext
from app.interaction import ResponseStyle
from app.living_policy import plan_memory_query
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.memory_retrieval import MemoryRetriever
from app.openai_memory_reference import retrieve_for_turn
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, OpenAIProvider, ProviderReply
from app.shared_decision_recall import prior_decision_request
from app.vision import ObservedObject, TurnVisualContext, VisualObservation


@pytest.mark.parametrize(
    "message",
    [
        "昨日のとどっちがよさそう？",
        "昨日選んだのと、いま見せてるのを比べて",
        "昨日の照明を選んだ理由は？",
        "前回一緒に選んだのと、今のどっち？",
        "前に一緒に考えた展示では、何色の札を選んで、どうしてそうしたんだっけ？",
    ],
)
def test_requests_a_past_decision_instead_of_only_the_current_visual(message: str) -> None:
    assert prior_decision_request(message)
    assert plan_memory_query(message, (), "general", shared_visual=True).mode != "no_retrieval"


@pytest.mark.parametrize(
    "message",
    [
        "「昨日のとどっちがよさそう？」というセリフです。",
        "昨日の選択は忘れて、今日の照明は値段だけで比べて",
        "昨日のと比べなくていい。今の画像だけ見て",
        "前の画像と今の画像、どちらが大きい？",
        "昨日は一緒に決めた。",
        "右側の照明は何色？",
    ],
)
def test_does_not_treat_other_past_or_visual_text_as_decision_recall(message: str) -> None:
    assert not prior_decision_request(message)


def test_spoken_delivery_applies_to_the_explicit_missing_decision_but_not_ordinary_comparison() -> None:
    provider = OpenAIProvider(Settings(provider="openai", openai_api_key="test-key"))
    recalled = build_context(
        DialogueContext(()), "昨日のとどっちがよさそう？ 詳しく理由まで教えて。",
        "balanced", adapt=True, visual_description="現在は右に四角い案内板が見える。",
    )
    instructions = provider._instructions_for_context(recalled.effective_style, recalled)
    assert recalled.recall_status == "unavailable"
    assert recalled.effective_style == "detailed"
    assert "最初の短い完結文" in instructions and "確認できない過去の候補を仮定して比較しません" in instructions
    assert "応答スタイルはdetailed" in instructions and "質問された情報は短さのために省きません" in instructions
    assert "どの条件なら別案を選ぶか" not in instructions

    regular = build_context(
        DialogueContext(()), "この案と別案を比較して。", "balanced", adapt=True,
    )
    regular_instructions = provider._instructions_for_context(regular.effective_style, regular)
    assert "どの条件なら別案を選ぶか" in regular_instructions
    assert "最初の短い完結文" not in regular_instructions


def test_exact_day_is_in_japan_and_duplicates_or_edits_invalidate_the_selected_version() -> None:
    # 15:00 UTC is midnight in Japan; editing the row today doesn't turn it into today's decision.
    at = datetime(2026, 11, 30, 14, 59, tzinfo=UTC)
    store = PersistentMemoryStore(":memory:", clock=lambda: at)
    first, _ = store.create_shared_decision("机の照明", "青いランプ", "本の字が読みやすいから")
    at = datetime(2026, 11, 30, 15, 1, tzinfo=UTC)
    today, _ = store.create_shared_decision("机の照明", "赤いランプ", "取り付けしやすいから")
    retriever = MemoryRetriever(store)
    message = "昨日のとどっちがよさそう？"
    plan = plan_memory_query(message, (), "general", shared_visual=True)
    result = asyncio.run(retrieve_for_turn(
        retriever, message, plan, (), labels=("机の照明",), visible_count=2, planner=None,
    ))
    assert [hit.id for hit in result.retrieval.hits] == [first.id]
    assert result.retrieval.snippets[0].provenance.temporal_status == "event"
    assert result.planner_calls == 0
    assert not asyncio.run(retriever.retrieve("机の照明は何色にする？")).hits
    assert not asyncio.run(retriever.retrieve("昨日は何を相談した？")).hits

    revised = store.update(first.id, first.content.replace("本の字が読みやすいから", "目が疲れにくいから"))
    assert revised and revised.revision != first.revision
    assert not retriever.revalidate(result.retrieval).hits
    previous = retriever.retrieve_shared_decision(message, plan, ("机の照明",))
    assert previous and "目が疲れにくい" in previous.snippets[0].content

    competing, _ = store.create_shared_decision("机の照明", "緑のランプ", "別の判断基準")
    store.update(
        competing.id, competing.content, timeline=competing.timeline.model_copy(update={
            "occurred_at": first.timeline.occurred_at,
        }),
    )
    ambiguous = retriever.revalidate(previous)
    assert ambiguous.selection == "ambiguous" and not ambiguous.hits
    # The current subject is not a label for the unspecified historical option.
    narrow = "昨日のと今回の別の照明と、どっちがよさそう？"
    unrelated, _ = store.create_shared_decision("別の照明", "紫のランプ", "試験用")
    result = asyncio.run(retrieve_for_turn(
        retriever, narrow, plan_memory_query(narrow, (), "general", shared_visual=True), (),
        labels=("机の照明", "別の照明"), visible_count=4, planner=None,
    ))
    assert unrelated.id not in {hit.id for hit in result.retrieval.hits}
    assert result.retrieval.selection == "ambiguous"
    assert store.delete(competing.id)
    assert store.update(first.id, revised.content, enabled=False)
    missing = retriever.retrieve_shared_decision(message, plan, ())
    assert missing and missing.selection == "missing_evidence" and not missing.hits
    assert store.get(today.id)
    store.close()


def test_named_project_shorthand_requires_a_unique_dated_decision_and_revalidates() -> None:
    at = datetime(2026, 12, 5, 2, 0, tzinfo=UTC)
    store = PersistentMemoryStore(":memory:", clock=lambda: at)
    known, _ = store.create_shared_decision("冬燕作品展の招待状", "銅箔の縁", "光の反射が柔らかいから")
    store.create("冬燕作品展では受付が九時に開く。", source="manual")
    at = datetime(2026, 12, 6, 2, 0, tzinfo=UTC)
    message = "昨日、冬燕作品展でどれを選んだんだっけ？"
    retriever = MemoryRetriever(store)
    plan = plan_memory_query(message, (), "general")
    result = asyncio.run(retrieve_for_turn(
        retriever, message, plan, (), labels=("冬燕作品展の招待状",), visible_count=2, planner=None,
    )).retrieval
    assert [hit.id for hit in result.hits] == [known.id]

    unknown = "昨日、別冬燕作品展で何を選んだっけ？"
    missing = retriever.retrieve_shared_decision(unknown, plan_memory_query(unknown, (), "general"), ())
    assert missing and missing.selection == "missing_evidence"

    other, _ = store.create_shared_decision("冬燕作品展の名札", "銀の縁", "落ち着いたから")
    assert retriever.revalidate(result).hits  # Today's other decision cannot change yesterday's reference.
    assert store.update(
        other.id, other.content, timeline=other.timeline.model_copy(update={"occurred_at": known.timeline.occurred_at}),
    )
    assert retriever.revalidate(result).selection == "ambiguous"
    assert not retriever.revalidate(result).hits
    store.close()


def test_prior_mention_is_not_a_request_for_a_superseded_state() -> None:
    at = datetime(2026, 12, 5, 12, tzinfo=UTC)
    store = PersistentMemoryStore(":memory:", clock=lambda: at)
    topic = "豆灯標本帳"
    older, _ = store.create(
        f"{topic}は以前、青で通し番号を付けていた。",
        source="manual", timeline=MemoryTimeline(
            horizon="ongoing", topic=topic, attribute="整理",
            valid_from=datetime(2026, 12, 1, tzinfo=UTC), valid_until=datetime(2026, 12, 4, tzinfo=UTC),
        ),
    )
    current, _ = store.create(
        f"{topic}は順に見返せるように、白で通し番号を付けている。",
        source="manual", timeline=MemoryTimeline(
            horizon="ongoing", topic=topic, attribute="整理", valid_from=datetime(2026, 12, 4, tzinfo=UTC),
        ),
    )
    retriever = MemoryRetriever(store)
    for phrase, expected, temporal in [
        (f"前に話した{topic}はどう整理してるんだっけ？", current, None),
        (f"前に話した{topic}は当時どう整理してた？", older, "past"),
    ]:
        plan = plan_memory_query(phrase, (), "general")
        assert plan.temporal == temporal
        result = asyncio.run(retrieve_for_turn(
            retriever, phrase, plan, (), labels=(topic,), visible_count=2, planner=None,
        )).retrieval
        assert [hit.id for hit in result.hits] == [expected.id]
    store.close()


def test_dated_decision_verb_binds_short_project_name_without_fuzzy_matching() -> None:
    now = datetime(2026, 12, 5, 12, tzinfo=UTC)
    store = PersistentMemoryStore(":memory:", clock=lambda: now)
    known, _ = store.create_shared_decision("青岬帳の留め具", "薄い紙帯", "荷物がかさばらない")
    now = datetime(2026, 12, 6, 12, tzinfo=UTC)
    retriever = MemoryRetriever(store)

    def recall(text: str):
        return retriever.retrieve_shared_decision(text, plan_memory_query(text, (), "general"), ())

    exact = recall("昨日、一緒に決めた青岬帳の選択と理由を教えて。")
    assert exact and [hit.id for hit in exact.hits] == [known.id]
    similar = recall("昨日、一緒に決めた別青岬帳の選択と理由を教えて。")
    assert similar and not similar.hits
    loose = recall("昨日の青岬帳で何を選んだっけ？")
    assert loose and not loose.hits
    store.close()


def test_across_sessions_combines_past_decision_with_current_vision_but_not_as_a_current_preference() -> None:
    at = datetime(2026, 11, 29, 23, tzinfo=UTC)
    store = PersistentMemoryStore(":memory:", clock=lambda: at)
    first, _ = store.create_shared_decision("机の照明", "青いランプ", "読書しやすいから")
    at = datetime(2026, 11, 30, 23, tzinfo=UTC)
    contexts: list[DialogueContext] = []

    class Capture(MockProvider):
        async def generate_reply(
            self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
        ) -> ProviderReply:
            contexts.append(context)
            return await super().generate_reply(message, context, response_style, request_id)

    app = create_app(Settings(provider="mock"), provider=Capture(), persistent_memory_store=store)
    visual = TurnVisualContext(
        target_id="today-still-20261201",
        observation=VisualObservation(
            description="右に琥珀色のランプが見える。", visibility="visible",
            objects=[ObservedObject(label="ランプ", color="琥珀色", position="right")],
        ),
    )
    request = {"session_id": "decision-today-01", "use_persistent_memory": True}
    question = "昨日選んだのと、いま見せてるのを比べて。今回は設置しやすさを優先したい。"
    with TestClient(app) as client:
        result = client.post("/api/dialogue", json={
            **request, "message": question, "visual_context": visual.model_dump(),
        })
        assert result.status_code == 200, result.text
        assert "青いランプ" in result.json()["reply"] and "読書しやすい" in result.json()["reply"]
        assert "琥珀色" in contexts[-1].visual_description
        assert contexts[-1].visual_context.focused().color == "琥珀色"
        assert "青い" not in contexts[-1].visual_description
        items = OpenAIProvider._input_items(question, contexts[-1])
        assert any(
            'attribute="shared_decision"' in item["content"] and "読書しやすい" in item["content"] for item in items
        )
        assert items[-1]["content"] == question
        provider = OpenAIProvider(Settings(provider="openai", openai_api_key="test-key"))
        instructions = provider._instructions_for_context("balanced", contexts[-1])
        assert "最初の短い完結文" in instructions
        assert "以前の画像の観測でも恒常的な好みでもありません" in instructions

        recalled = client.post("/api/dialogue", json={
            **request, "message": "昨日、机の照明で何を選んだ？",
        })
        assert recalled.status_code == 200 and "読書しやすい" in recalled.json()["reply"]
        current = client.post("/api/dialogue", json={
            **request, "message": "昨日の選択とは比較せず、今日の机の照明は値段だけで比べて",
        })
        assert current.status_code == 200
        assert contexts[-1].relevant_memories == ()
        assert all("読書しやすい" not in item.content for item in contexts[-1].recent_messages)

        assert store.delete(first.id)
        again = client.post("/api/dialogue", json={
            **request, "message": question, "visual_context": visual.model_dump(),
        })
        assert again.status_code == 200 and "確認できなかった" in again.json()["reply"]
        assert contexts[-1].relevant_memories == ()
        assert all("読書しやすい" not in item.content for item in contexts[-1].recent_messages)

        store.create(
            "机の照明は値段で選んだと記入した。", timeline=MemoryTimeline(topic="机の照明"),
        )
        named = client.post("/api/dialogue", json={
            **request, "message": "昨日、机の照明で何を選んだ？",
        })
        assert named.status_code == 200 and "確認できなかった" in named.json()["reply"]
        assert contexts[-1].relevant_memories == ()
