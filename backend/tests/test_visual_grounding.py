from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation import ConversationMemoryStore, DialogueContext
from app.interaction import ResponseStyle
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, ProviderReply
from app.vision import ObservedObject, TurnVisualContext, VisualObservation
from app.visual_grounding import ground_visual_reference


def sample(*, focus: int | None = None) -> TurnVisualContext:
    return TurnVisualContext(
        target_id="current-still-111",
        focus_index=focus,
        observation=VisualObservation(
            description="同じ形のランプが並んでいます。", visibility="visible",
            objects=[
                ObservedObject(label="ランプ", color="赤", position="left"),
                ObservedObject(label="ランプ", color="青", position="right"),
            ],
        ),
    )


def test_identity_uses_candidate_number_not_object_name() -> None:
    selected = ground_visual_reference("これ何色？", sample(focus=1))
    assert selected.reference == "focused"
    assert selected.context.focused().color == "青"
    assert "今回話している対象: 候補2: ランプ（右、青）" in selected.description
    switched = ground_visual_reference("その画像の左側のランプは何色？", selected.context)
    assert switched.context.focused().color == "赤"


def test_ambiguous_missing_or_historical_reference_does_not_guess() -> None:
    assert ground_visual_reference("これ何色？", sample()).reference == "ambiguous"
    assert ground_visual_reference("中央のランプの色は？", sample(focus=1)).reference == "region_unavailable"
    comparison = ground_visual_reference("前より増えてない？", sample(focus=1))
    assert comparison.reference == "comparison_unavailable"
    assert comparison.context.focused().color == "青"


@pytest.mark.parametrize(
    ("message", "focus"),
    [
        ("右のほうは何色？", 1),
        ("じゃあ左は？", 0),
        ("では、その写真の右側って？", 1),
        ("「右のは何色？」じゃあ、左の方は？", 0),
    ],
)
def test_natural_bounded_region_questions_resolve_to_the_current_object(message: str, focus: int) -> None:
    result = ground_visual_reference(message, sample(focus=1 - focus))
    assert result.reference == "focused"
    assert result.context.focus_index == focus


@pytest.mark.parametrize(
    "message",
    [
        "右側通行の決まりを教えて", "ところで明日の予定なんだけど",
        "「じゃあ左は？」というセリフ", "昨日は左の広場へ行った",
    ],
)
def test_quoted_or_unrelated_text_does_not_select_a_region(message: str) -> None:
    result = ground_visual_reference(message, sample())
    assert result.reference == "overview"
    assert result.context.focus_index is None


def test_explicit_side_with_multiple_matches_must_not_inherit_the_old_side() -> None:
    view = sample(focus=1)
    view.observation.objects.append(ObservedObject(label="ランプ", color="緑", position="left"))
    view = view.model_copy(update={"follow_up": True, "question_focus": "color"})
    result = ground_visual_reference("じゃあ左は？", view)
    assert result.reference == "ambiguous"
    assert result.context.focus_index is None
    assert result.context.question_focus is None


def test_attribute_carries_only_to_a_resolved_elliptic_continuation() -> None:
    base = sample(focus=1)
    continued = base.model_copy(update={"follow_up": True, "question_focus": "color"})
    color = ground_visual_reference("じゃあ左は？", continued)
    assert color.context.question_focus == "color"
    assert "今回選んだ対象の色" in color.description
    for message, context in (
        ("じゃあ左は？", continued.model_copy(update={"follow_up": False})),
        ("じゃあ左は？", continued.model_copy(update={"target_id": None})),
        ("じゃあ左はどんな形？", continued),
        ("ところで明日の予定なんだけど", continued),
        ("じゃあ中央は？", continued),
        ("じゃあ左は？", continued.model_copy(update={
            "observation": VisualObservation(description="不鮮明", visibility="unclear"),
        })),
    ):
        result = ground_visual_reference(message, context)
        assert result.context.question_focus is None
        assert "今回選んだ対象の色" not in result.description


def test_visual_history_applies_to_current_receipt_but_not_replacement_or_compaction() -> None:
    store = ConversationMemoryStore(max_turns=1)
    store.append_turn("test", "前の共有画像", "青いランプ", visual_scope="current-still-111")
    assert len(store.context("test", visual_scope="current-still-111").recent_messages) == 2
    assert not store.context("test", visual_scope="different-still-22").recent_messages
    store.append_turn("test", "通常の質問", "通常の返答")
    assert store.context("test", visual_scope="current-still-111").session_excerpts
    assert not store.context("test").session_excerpts


def test_denied_visual_question_is_not_loaned_to_a_later_ordinary_topic() -> None:
    contexts: list[DialogueContext] = []

    class CapturingProvider(MockProvider):
        async def generate_reply(
            self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
        ) -> ProviderReply:
            contexts.append(context)
            return await super().generate_reply(message, context, response_style, request_id)

    app = create_app(
        Settings(provider="mock"), provider=CapturingProvider(),
        persistent_memory_store=PersistentMemoryStore.in_memory(),
    )
    settings = {"session_id": "visual-scope-denied-1", "use_persistent_memory": False}
    with TestClient(app) as client:
        for turn in (
            {"message": "右のほうは何色？", "unavailable_visual_reference": True},
            {"message": "ところで明日の予定なんだけど"},
            {"message": "色は？"},
        ):
            response = client.post("/api/dialogue", json={**settings, **turn})
            assert response.status_code == 200
    assert not contexts[1].recent_messages
    assert [item.content for item in contexts[2].recent_messages if item.role == "user"] == [
        "ところで明日の予定なんだけど",
    ]


def test_actual_http_mock_uses_current_selection_and_abstains_without_prior_image() -> None:
    app = create_app(Settings(provider="mock"), persistent_memory_store=PersistentMemoryStore.in_memory())
    with TestClient(app) as client:
        body = {"session_id": "session-grounded", "visual_context": sample(focus=0).model_dump()}
        change = client.post("/api/dialogue", json={**body, "message": "右のほうは何色？"})
        assert change.status_code == 200 and "青" in change.json()["reply"]
        continuation = client.post("/api/dialogue", json={
            **body, "message": "じゃあ左は？",
            "visual_context": {**sample(focus=1).model_dump(), "follow_up": True, "question_focus": "color"},
        })
        assert continuation.status_code == 200 and "赤" in continuation.json()["reply"]
        assert "青" not in continuation.json()["reply"]
        ambiguous = client.post("/api/dialogue", json={
            **body, "visual_context": sample().model_dump(), "message": "これ何色？",
        })
        assert ambiguous.status_code == 200 and "一つ選んで" in ambiguous.json()["reply"]
        past = client.post("/api/dialogue", json={**body, "message": "前より増えてない？"})
        assert past.status_code == 200 and "前の画像が確認できない" in past.json()["reply"]


def test_approved_design_memory_and_current_visual_observation_stay_separate() -> None:
    contexts: list[DialogueContext] = []

    class CapturingProvider(MockProvider):
        async def generate_reply(
            self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
        ) -> ProviderReply:
            contexts.append(context)
            return await super().generate_reply(message, context, response_style, request_id)

    store = PersistentMemoryStore.in_memory()
    store.create("灯籠展示の設計方針では、右のランプを緑にする。")
    app = create_app(Settings(provider="mock"), provider=CapturingProvider(), persistent_memory_store=store)
    with TestClient(app) as client:
        result = client.post("/api/dialogue", json={
            "session_id": "session-design-01",
            "message": "灯籠展示の設計方針を思い出したい。この画像の右のランプは何色？",
            "visual_context": sample(focus=1).model_dump(),
            "use_persistent_memory": True,
        })
        assert result.status_code == 200, result.text
        assert "青" in result.json()["reply"]
        assert "右のランプを緑にする" in contexts[-1].relevant_memories[0].content
        assert "ランプ（右、青）" in contexts[-1].visual_description
        assert "緑" not in contexts[-1].visual_description
        assert store.count() == 1
