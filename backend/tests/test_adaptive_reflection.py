import asyncio
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.adaptive_contract import AdaptiveRule
from app.adaptive_policy import infer_scene, resolve_policy
from app.persistent_memory import MemoryRevisionError, PersistentMemoryStore
from app.turn_reflection import (
    OllamaReflectionExtractor,
    ReflectionDraft,
    ReflectionSnapshot,
    _indexed_parts,
    _IndexedOutput,
    _materialize_indices,
    approve_reflection,
    reflect_turn,
)


def _reflect(text: str, store: PersistentMemoryStore):
    return asyncio.run(reflect_turn(ReflectionSnapshot(
        message=text, reply="試験用返答", scene=infer_scene(text), performed=("greeting_wave",),
    ), store))


def test_conditional_preferences_are_bounded_exact_and_approved_independently() -> None:
    store = PersistentMemoryStore.in_memory()
    message = "普段は元気に反応してほしいけど、真剣な相談のときは静かに聞いてほしい。"
    reflected = _reflect(message, store)
    assert len(reflected.candidates) == 2
    assert reflected.performed == ("greeting_wave",)
    assert store.count() == 0
    assert resolve_policy(store, "casual").motion == "normal"
    for candidate in reflected.candidates:
        assert message[candidate.evidence_start:candidate.evidence_end] == candidate.evidence == candidate.content
        item, created = approve_reflection(store, candidate)
        assert created
        assert item.adaptation is not None
        assert item.adaptation.evidence == candidate.evidence
        assert "greeting_wave" not in item.adaptation.model_dump_json()

    casual = resolve_policy(store, "casual")
    assert (casual.motion, casual.expression, casual.backchannel) == ("more", "more", "normal")
    serious = resolve_policy(store, "consultation")
    assert (serious.motion, serious.backchannel) == ("less", "less")
    assert serious.sources["motion"] == "approved"
    assert resolve_policy(store, "casual", use_memory=False).motion == "normal"
    assert store.list()[0].source == "manual"


def test_policy_composes_several_axes_and_one_turn_preferences_do_not_survive() -> None:
    store = PersistentMemoryStore.in_memory()
    texts = (
        "実装するときは詳しい説明の方が楽です。",
        "いつも表情と動きは控えめにしてほしい。",
        "普段は相づちを多めにしてほしい。",
        "日頃は視線を少なめにしてほしい。",
        "これからは動きの頻度を減らしてほしい。",
    )
    for text in texts:
        candidate, = _reflect(text, store).candidates
        approve_reflection(store, candidate)
    assert infer_scene("このバグが直らなくてデバッグしたい") == "development"
    development = resolve_policy(store, "development")
    assert (
        development.detail, development.motion, development.expression, development.backchannel,
        development.gaze, development.frequency,
    ) == ("more", "less", "less", "more", "less", "less")
    assert len(development.memory_ids) == 5
    assert resolve_policy(store, "casual").detail == "normal"
    direct = "今回は結論だけ教えて。"
    adjusted = resolve_policy(store, "development", direct)
    assert adjusted.detail == "less"
    assert adjusted.sources["detail"] == "current"
    assert not _reflect(direct, store).candidates
    assert resolve_policy(store, "development").detail == "more"


def test_conflict_requires_review_and_replacement_cas() -> None:
    store = PersistentMemoryStore.in_memory()
    positive, = _reflect("表情は大きめが好きです。", store).candidates
    old, _ = approve_reflection(store, positive)
    negative, = _reflect("これから表情は控えめにしてほしい。", store).candidates
    assert negative.matches[0].id == old.id
    assert negative.matches[0].revision == old.revision
    assert resolve_policy(store, "casual").expression == "more"
    newer = store.update(old.id, old.content)
    assert newer is not None
    with pytest.raises(MemoryRevisionError):
        approve_reflection(store, negative, replace_id=old.id)
    assert resolve_policy(store, "casual").expression == "more"
    negative, = _reflect("これから表情は控えめにしてほしい。", store).candidates
    updated, created = approve_reflection(store, negative, replace_id=old.id)
    assert not created and updated.id == old.id
    assert updated.revision == newer.revision + 1
    assert resolve_policy(store, "casual").expression == "less"
    positive, = _reflect("表情は大きめが好きです。", store).candidates
    conflicting, _ = approve_reflection(store, positive)
    assert resolve_policy(store, "casual").expression == "normal"
    assert resolve_policy(store, "casual").conflicts == ("expression",)
    assert store.delete(conflicting.id)
    assert resolve_policy(store, "casual").expression == "less"


def test_retire_disabled_and_edited_policy_cannot_survive_or_apply_by_inner_old_id() -> None:
    first = "普段は相づちを多めにしてほしい。"
    store = PersistentMemoryStore.in_memory()
    candidate, = _reflect(first, store).candidates
    old, _ = approve_reflection(store, candidate)
    retire, = _reflect("前に頼んだ相づちの好みは取り消して。", store).candidates
    assert retire.action == "retire"
    assert resolve_policy(store, "general").backchannel == "more"
    with pytest.raises(MemoryRevisionError):
        approve_reflection(store, retire, replace_id="unreviewed")
    with pytest.raises(ValueError):
        approve_reflection(store, retire)
    disabled, created = approve_reflection(store, retire, replace_id=old.id)
    assert not created and not disabled.enabled
    assert resolve_policy(store, "general").backchannel == "normal"
    assert store.set_enabled(disabled.id, True)
    assert resolve_policy(store, "general").backchannel == "more"
    assert store.update(disabled.id, "相づちについての記憶を編集した")
    assert resolve_policy(store, "general").backchannel == "normal"
    assert not _reflect("前に頼んだ相づちの好みは取り消して。", store).candidates


def test_typed_candidate_edit_requires_reparse_and_same_semantics() -> None:
    store = PersistentMemoryStore.in_memory()
    candidate, = _reflect("普段は表情を控えめにしてほしい。", store).candidates
    with pytest.raises(ValueError, match="新しい候補"):
        approve_reflection(store, candidate, edited_content="これから表情を大きくしてほしい。")
    assert store.count() == 0
    reviewed, created = approve_reflection(store, candidate, edited_content="これから表情は控えめな方が好きです。")
    assert created and reviewed.adaptation and reviewed.adaptation.evidence == candidate.evidence
    assert resolve_policy(store, "casual").expression == "less"


def test_policy_revision_is_revalidated_even_if_older_client_left_metadata(tmp_path: Path) -> None:
    path = tmp_path / "fixture.sqlite3"
    store = PersistentMemoryStore(path)
    initial, = _reflect("今後は視線を多めにしてほしい。", store).candidates
    memory, _ = approve_reflection(store, initial)
    candidate, = _reflect("普段は視線を控えめにしてほしい。", store).candidates
    with sqlite3.connect(path) as previous_client:
        previous_client.execute(
            "UPDATE memories SET content = ?, normalized_content = ?, revision = revision + 1 WHERE id = ?",
            ("解釈の異なる記憶", "解釈の異なる記憶", memory.id),
        )
    item = store.get(memory.id)
    assert item is not None and item.adaptation is None
    assert resolve_policy(store, "general").gaze == "normal"
    with pytest.raises(MemoryRevisionError):
        approve_reflection(store, candidate, replace_id=memory.id)
    assert store.count() == 1
    store.close()


def test_no_prompt_or_negative_false_positive() -> None:
    store = PersistentMemoryStore.in_memory()
    for text in (
        "もし相づちをもっと増やしてほしいと言ったらどうなる？",
        "友人が「しぐさはもっと派手にしてほしい」と言ってた。",
        "今日は表情を控えめにしてほしい。",
        "表情は今日だけ控えめにしてほしい。",
        "APIキーを保存してほしい。",
        "同僚は視線を多めに合わせる方が好きらしい。",
    ):
        assert not _reflect(text, store).candidates, text
    assert store.count() == 0
    negative, = _reflect("大きい表情が好きじゃない。", store).candidates
    assert {(rule.axis, rule.level) for rule in negative.rules} == {("expression", "less")}
    assert store.count() == 0
    assert resolve_policy(store, "casual", "表情は今日だけ控えめにしてほしい").expression == "less"


def test_axis_specific_frequency_is_not_promoted_to_whole_body() -> None:
    store = PersistentMemoryStore.in_memory()
    candidate, = _reflect("雑談では相づちの頻度を減らしてほしい。", store).candidates
    assert {(rule.axis, rule.level, rule.scene) for rule in candidate.rules} == {("backchannel", "less", "casual")}
    assert infer_scene("Dockerって何ですか？") == "learning"
    replacement, = _reflect("今後は視線じゃなくて相づちを控えめにしてほしい。", store).candidates
    assert {(rule.axis, rule.level) for rule in replacement.rules} == {("backchannel", "less")}


class Fixtures:
    def __init__(self, drafts: tuple[ReflectionDraft, ...]) -> None:
        self.drafts = drafts
        self.calls = 0

    async def extract(self, snapshot: ReflectionSnapshot) -> tuple[ReflectionDraft, ...]:
        self.calls += 1
        return self.drafts


def test_model_proposal_extends_fallback_only_with_verbatim_supported_scope() -> None:
    store = PersistentMemoryStore.in_memory()
    evidence = "おしゃべりでは受け止めるタイミングをもうちょい増やしてもらう方が落ち着く"
    model = Fixtures((
        ReflectionDraft(
            evidence=evidence, kind="semantic", facet="preference", action="remember",
            rules=(AdaptiveRule(scene="casual", axis="backchannel", level="more"),),
        ),
        ReflectionDraft(
            evidence="生成した言い換えは保存しない", kind="semantic", facet="general", action="remember", rules=(),
        ),
        ReflectionDraft(
            evidence="視線は多めにしてほしい", kind="semantic", facet="preference", action="remember",
            rules=(AdaptiveRule(scene="general", axis="gaze", level="more"),),
        ),
    ))
    message = evidence + "。今だけ、視線は多めにしてほしい。"
    result = asyncio.run(reflect_turn(ReflectionSnapshot(message=message, reply="", scene="casual"), store, model))
    assert result.extractor == "ollama" and model.calls == 1
    candidate, = result.candidates
    assert candidate.source == "ollama" and candidate.evidence == evidence
    assert store.count() == 0
    approve_reflection(store, candidate)
    assert resolve_policy(store, "casual").backchannel == "more"
    assert resolve_policy(store, "consultation").backchannel == "normal"


def test_model_is_not_needed_for_sensitive_ephemeral_or_non_feedback_inputs() -> None:
    store = PersistentMemoryStore.in_memory()
    model = Fixtures(())
    for message in ("今夜だけしぐさを控えめにしてほしい", "住所を記憶してほしい", "今日は晴れです。"):
        result = asyncio.run(reflect_turn(
            ReflectionSnapshot(message=message, reply="", scene="casual"), store, model,
        ))
        assert not result.candidates
    assert model.calls == 0


def test_model_cannot_invent_a_goal_episode_or_globalize_explicit_scene() -> None:
    message = "おしゃべりではうなずきがない方が落ち着く。今後も控えめな方が楽です。"
    first, second, _ = message.split("。")
    model = Fixtures((
        ReflectionDraft(evidence=first, kind="episodic", facet="detail", action="remember", rules=()),
        ReflectionDraft(evidence=second, kind="semantic", facet="goal", action="remember", rules=()),
        ReflectionDraft(
            evidence=first, kind="semantic", facet="preference", action="remember",
            rules=(AdaptiveRule(scene="general", axis="backchannel", level="less"),),
        ),
    ))
    store = PersistentMemoryStore.in_memory()
    result = asyncio.run(reflect_turn(
        ReflectionSnapshot(message=message, reply="", scene="casual"), store, model,
    ))
    assert [candidate.source for candidate in result.candidates] == ["rules"]
    assert store.count() == 0


def test_timeout_falls_back_but_task_cancellation_does_not() -> None:
    class Timeout:
        async def extract(self, snapshot: ReflectionSnapshot) -> tuple[ReflectionDraft, ...]:
            raise TimeoutError

    class Cancel:
        async def extract(self, snapshot: ReflectionSnapshot) -> tuple[ReflectionDraft, ...]:
            raise asyncio.CancelledError

    store = PersistentMemoryStore.in_memory()
    snap = ReflectionSnapshot(message="普段は表情を控えめにしてほしい", reply="", scene="general")
    assert asyncio.run(reflect_turn(snap, store, Timeout())).extractor == "fallback"
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(reflect_turn(snap, store, Cancel()))
    assert store.count() == 0


def test_remote_host_cloud_tag_and_unsafe_model_output_are_rejected() -> None:
    with pytest.raises(ValueError, match="loopback"):
        OllamaReflectionExtractor("foo", "http://127.0.0.1@example.org")
    with pytest.raises(ValueError, match="loopback"):
        OllamaReflectionExtractor("foo", "http://127.0.0.1:11434/extra")
    with pytest.raises(ValueError, match="installed local"):
        OllamaReflectionExtractor("foo:cloud")
    with pytest.raises(ValidationError):
        AdaptiveRule.model_validate({"scene": "casual", "axis": "command", "level": "more"})
    with pytest.raises(ValidationError):
        ReflectionSnapshot(message="あ", reply="", scene="general", performed=("外部URL",))


def test_indexed_model_can_only_reference_eligible_unresolved_evidence() -> None:
    episode = "しずくと前回、紙の橋を背景に記念のスケッチをした"
    message = f"普段は表情を控えめにしてほしい。{episode}。この回だけ手を大きく振ってほしい。"
    parts = _indexed_parts(message)
    assert parts == (episode,)
    result = _materialize_indices(_IndexedOutput.model_validate({"candidates": [
        {"part": 3, "category": "goal", "rules": []},
        {"part": 0, "category": "episode", "rules": []},
        {"part": 0, "category": "preference", "rules": []},
    ]}), parts)
    draft, = result
    assert (draft.evidence, draft.kind, draft.facet) == (episode, "episodic", "detail")

    extractor = OllamaReflectionExtractor("synthetic:latest")
    covered = ReflectionSnapshot(message="普段は表情を控えめにしてほしい。", reply="", scene="general")
    assert not extractor.can_extract(covered)
    assert asyncio.run(extractor.extract(covered)) == ()
