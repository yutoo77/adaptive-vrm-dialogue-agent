import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.adaptive_contract import InteractionGuidance
from app.automatic_preferences import ExplicitPreference, save_explicit_preferences
from app.config import Settings
from app.context_builder import build_context
from app.conversation import DialogueContext
from app.experience_evidence import EvidenceReference
from app.living_policy import plan_memory_query
from app.longitudinal_memory import MemorySourceRef, MemoryTimeline
from app.memory_retrieval import MemoryRetriever
from app.openai_memory_reference import retrieve_for_turn
from app.openai_semantic_memory import SemanticMemoryRef
from app.persistent_memory import PersistentMemory, PersistentMemoryStore
from app.providers import OpenAIProvider
from app.semantic_memory import (
    MemoryRevisionAssessment,
    SemanticMemoryDraft,
    SemanticMemoryWriter,
    SemanticTurn,
    VerifiedMemoryRevision,
    bind_memory_revision,
    is_reason_correctable_decision,
)
from app.semantic_memory_learning import select_comparisons
from app.shared_decision_recall import is_shared_decision

AT = datetime(2026, 11, 20, 12, tzinfo=UTC)


def turn(text: str, number: int = 1, at: datetime = AT) -> SemanticTurn:
    return SemanticTurn(turn_id=f"{number:032x}", message=text, recorded_at=at)


def draft(
    topic: str, attribute: str, value: str, *refs: tuple[SemanticTurn, str], **options,
) -> SemanticMemoryDraft:
    data = {
        "claim": "owner_fact", "facet": "general", "operation": "create",
        "topic": topic, "attribute": attribute, "value": value, "evidence": [
            EvidenceReference(turn_id=row.turn_id, quote=quote) for row, quote in refs
        ],
        "target_id": None, "previous_value": None, "time_hint": None,
    }
    return SemanticMemoryDraft.model_validate({**data, **options})


def revision_check(
    proposed: SemanticMemoryDraft, target: PersistentMemory, turns: tuple[SemanticTurn, ...], **overrides,
) -> VerifiedMemoryRevision:
    options = {
        "draft_index": 0, "relation": "prior_claim_was_wrong", "intent_evidence": 0,
        "new_value_evidence": 1, "old_value_evidence": 0,
    }
    return bind_memory_revision(
        MemoryRevisionAssessment.model_validate(options | overrides),
        MemorySourceRef(id=target.id, revision=target.revision, content_hash=target.content_hash), proposed, turns,
    )


def shared_draft(
    *refs: tuple[SemanticTurn, str], commit: int = 0, reason: str | None = None,
    options: tuple[str, ...] = (), conditions: tuple[str, ...] = (),
    picked: str = "海色紙", **overrides,
) -> SemanticMemoryDraft:
    return draft(
        "灯台カード", "shared_decision", picked, *refs,
        **({
            "claim": "owner_decision", "facet": "detail",
            "shared_decision": {"commit_evidence": commit, "reason": reason,
                                "options": options, "conditions": conditions},
        } | overrides),
    )


def test_shared_decision_joins_only_verified_owner_commitment_options_and_reason() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    options = turn("灯台カードの台紙を海色紙と白いボードで見比べたよ。", 1, AT - timedelta(minutes=2))
    chosen = turn("海色紙で本番分を進めることにしたよ。", 2, AT - timedelta(minutes=1))
    reason = turn("文字が埋もれないのが決め手。表紙に使うという条件ね。", 3)
    proposed = shared_draft(
        (options, options.message), (chosen, chosen.message), (reason, reason.message), commit=1,
        reason="文字が埋もれない", options=("海色紙", "白いボード"), conditions=("表紙に使う",),
    )
    turns = (options, chosen, reason)
    writer = SemanticMemoryWriter(store)
    assert writer.apply(turns, (), (proposed,), ()).decisions[0].reason == "not_verified"
    saved, = writer.apply(turns, (), (proposed,), (0,)).saved
    assert is_shared_decision(saved)
    assert saved.timeline.occurred_at == chosen.recorded_at
    assert saved.automatic_evidence.origin == "owner_decision"
    assert [row.request_id for row in saved.automatic_evidence.signals] == [row.turn_id for row in turns]
    assert "選んだもの：海色紙" in saved.content
    assert "本人が確認した理由：文字が埋もれない" in saved.content
    assert "比較した候補：海色紙／白いボード" in saved.content
    assert "本人が確認した条件：表紙に使う" in saved.content
    assert writer.apply(turns, (), (proposed,), (0,)).decisions[0].status == "duplicate"


def test_missing_choice_reason_stays_unknown_when_recalled_after_a_question() -> None:
    now = AT
    store = PersistentMemoryStore(":memory:", clock=lambda: now)
    commit = turn("灯台カードの台紙は海色紙に決めた。")
    question = turn("文字が映えるからっていうのはしずくの推測？", 2)
    guessed = "文字が映えるから"
    proposed = shared_draft((commit, commit.message), (question, guessed), reason=guessed)
    saved, = SemanticMemoryWriter(store).apply((commit, question), (), (proposed,), (0,)).saved
    assert "選んだもの：海色紙" in saved.content and "本人が確認した理由" not in saved.content
    assert saved.automatic_evidence and [s.quote for s in saved.automatic_evidence.signals] == [commit.message]
    assert not is_reason_correctable_decision(saved)

    now += timedelta(days=1)
    message = "昨日、灯台カードを選んだ理由は？"
    recalled = asyncio.run(retrieve_for_turn(
        MemoryRetriever(store), message, plan_memory_query(message, (), "general"), (),
        labels=("灯台カード",), visible_count=1, planner=None,
    )).retrieval
    assert [hit.id for hit in recalled.hits] == [saved.id]
    context = build_context(
        DialogueContext((), relevant_memories=recalled.snippets), message, "balanced", adapt=True,
    )
    items = OpenAIProvider._input_items(message, context)
    assert any("海色紙" in item["content"] for item in items)
    assert all(guessed not in item["content"] for item in items)
    provider = OpenAIProvider(Settings(provider="openai", openai_api_key="test-key"))
    instructions = provider._instructions_for_context("balanced", context)
    assert "理由は記録にない" in instructions
    assert "推測" in instructions
    assert store.get(saved.id) == saved
    store.close()


@pytest.mark.parametrize("message", [
    "灯台カードの台紙は海色紙がいいな。",
    "灯台カードの台紙は海色紙にしようかな。",
    "灯台カードの台紙は海色紙にしたわけではない。",
    "もし灯台カードを作るなら海色紙にしよう。",
    "友達が灯台カードの台紙は海色紙にしたと言った。",
    "灯台カードの台紙は海色紙に決めた、って言ったのは冗談だ。",
    "「灯台カードの台紙は海色紙に決めた」という仮定。",
])
def test_shared_decision_deterministic_vetoes_cut_substrings_of_noncommitments(message: str) -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    row = turn(message)
    # A producer cannot quote just the words that look most affirmative.
    refs = (row, message.rstrip("。"))
    result = SemanticMemoryWriter(store).apply((row,), (), (shared_draft(refs),), (0,))
    assert not result.saved


@pytest.mark.parametrize(
    "message, excerpt, expected",
    [
        ("今夜は灯台カードの展示分を紺に決めた。", "今夜は灯台カードの展示分を紺に決めた。", "create"),
        ("灯台カードの展示分は試しに紺にしてみる。", "灯台カードの展示分は試しに紺にしてみる。", "non_assertion"),
        ("灯台カードの展示分は暫定で紺にする。", "灯台カードの展示分は暫定で紺にする。", "non_assertion"),
        ("灯台カードの展示分を蛍光紺に決めた。", "紺に決めた。", "unanchored_choice"),
    ],
)
def test_actual_scoped_episode_and_atomic_single_character_labels(message, excerpt, expected) -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    committed = turn(message)
    topic = turn("灯台カードの展示分を見比べてきた。", 2, AT - timedelta(minutes=1))
    candidate = shared_draft((topic, topic.message), (committed, excerpt), commit=1, picked="紺")
    result = SemanticMemoryWriter(store).apply((topic, committed), (), (candidate,), (0,))
    assert result.decisions[0].reason == expected
    if expected == "create":
        assert result.saved[0].timeline.horizon == "episode"
        assert result.saved[0].timeline.occurred_at == committed.recorded_at
        assert "選んだもの：紺" in result.saved[0].content


def test_shared_decision_cannot_invent_reason_or_assistant_choice_or_keep_retracted_commitment() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    start = turn("灯台カードは海色紙と白いボードが候補。", 1, AT - timedelta(minutes=1))
    chosen = turn("海色紙に決めた。", 2)
    withdrew = turn("やっぱり前の決め方は白紙に戻そう。", 3)
    proposed = shared_draft((start, start.message), (chosen, chosen.message), commit=1)
    writer = SemanticMemoryWriter(store)
    denied = writer.apply((start, chosen, withdrew), (), (proposed,), (0,))
    assert denied.decisions[0].reason == "retracted_create"
    invented = shared_draft((start, start.message), (chosen, chosen.message), commit=1, reason="手触り")
    actual, = writer.apply((start, chosen), (), (invented,), (0,)).saved
    assert "海色紙" in actual.content and "手触り" not in actual.content and "理由" not in actual.content
    assert writer.apply((chosen,), (), (proposed,), (0,)).decisions[0].reason == "unsupported_quote"


def test_tentative_rejected_alternative_never_invalidates_grounded_latest_commitment() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    option = turn("灯台カードは白いボードもよさそうかも。", 1, AT - timedelta(minutes=2))
    chosen = turn("やっぱり海色紙で仕上げると決めた。", 2, AT - timedelta(minutes=1))
    reason = turn("折っても割れないのが決め手だった。", 3)
    candidate = shared_draft(
        (option, option.message), (chosen, chosen.message), (reason, reason.message), commit=1,
        reason="折っても割れない", options=("白いボード", "海色紙"), conditions=("架空の条件",),
    )
    saved, = SemanticMemoryWriter(store).apply((option, chosen, reason), (), (candidate,), (0,)).saved
    assert saved.content == (
        "一緒に決めたこと：灯台カード。 選んだもの：海色紙。 "
        "本人が確認した理由：折っても割れない。 比較した候補：白いボード／海色紙"
    )


def test_retain_grounded_shared_reason_with_terminal_punctuation_without_relaxing_core_fields() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    topic = turn("灯台カードは実用の海色紙と、候補で見た白いボード。", 1, AT - timedelta(minutes=1))
    commit = turn("灯台カードは海色紙に決めた。折り目が読み手の邪魔にならないから。", 2)
    detail = turn("表紙に使う！この部分はまだ相談中？", 3)
    proposed = shared_draft(
        (topic, topic.message), (commit, commit.message), (detail, detail.message), commit=1,
        reason="折り目が読み手の邪魔にならないから。",
        options=("白いボード。", "白いボード", "根拠のない案"),
        conditions=("表紙に使う！", "この部分はまだ相談中？"),
    )
    writer = SemanticMemoryWriter(store)
    saved, = writer.apply((topic, commit, detail), (), (proposed,), (0,), shared_owner_text=True).saved
    assert "本人が確認した理由：折り目が読み手の邪魔にならないから。 比較した候補：白いボード。" in saved.content
    assert saved.content.count("白いボード") == 1 and "根拠のない案" not in saved.content
    assert saved.content.endswith("本人が確認した条件：表紙に使う") and "相談中" not in saved.content
    invalid = proposed.model_copy(update={"value": "海色紙。"})
    result = writer.apply((topic, commit, detail), (), (invalid,), (0,), shared_owner_text=True)
    assert result.decisions[0].reason == "unsafe_decision"


@pytest.mark.parametrize("referent", ["named", "unique_reason", "competing_reason"])
def test_historical_reason_correction_uses_eligible_current_version_and_preserves_choice(referent: str) -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    opted = turn("灯台カードの台紙は海色紙に決めた。", 1, AT - timedelta(days=2))
    grounds = turn("理由は印刷で読める点。表紙に使うという条件だよ。", 2, AT - timedelta(days=2))
    original_draft = shared_draft(
        (opted, opted.message), (grounds, grounds.message), reason="印刷で読める点", conditions=("表紙に使う",),
    )
    writer = SemanticMemoryWriter(store)
    original, = writer.apply((opted, grounds), (), (original_draft,), (0,)).saved
    # A legacy/local manual row on the same theme is not an outside comparison.
    manual, _ = store.create_shared_decision("灯台カード", "金色紙", "控えめの色")
    with pytest.raises(ValueError, match="Local or manually edited"):
        SemanticMemoryRef.from_record(manual)
    previous = ("灯台カードの決め手を" if referent == "named" else "前の決め手を") + (
        "印刷で読める点と前に話したけど、私の取り違え"
    )
    current = turn(previous + "。実際の理由は折っても割れない点。", 3)
    draft_edit = shared_draft(
        (current, previous),
        (current, "実際の理由は折っても割れない点"),
        operation="correct", target_id=original.id, previous_value="印刷で読める点",
        shared_decision={"commit_evidence": 0, "reason": "折っても割れない点", "correction": "reason"},
    )
    # The comparison input can include a relevant, owner-text authorized
    # episode even without a special phrase requesting a reason correction.
    assert tuple(select_comparisons(store, (turn("灯台カードを整理してる", 4),))[1]) == (original.id,)
    _, offered = select_comparisons(store, (current,))
    assert tuple(offered) == (original.id,)
    checks = (revision_check(draft_edit, original, (current,)),)
    assert not writer.apply((current,), (original,), (draft_edit,), (0,)).saved
    if referent == "competing_reason":
        # Even a competing local-only record omitted from the model input
        # makes this unnamed correction unsafe.
        store.create_shared_decision("卓上の案内札", "木の札", "印刷で読める点")
        result = writer.apply((current,), (original,), (draft_edit,), (0,), revision_checks=checks)
        assert not result.saved and result.decisions[0].reason == "ambiguous_decision_reason"
        return
    fixed, = writer.apply((current,), (original,), (draft_edit,), (0,), revision_checks=checks).saved
    assert fixed.id == original.id and fixed.timeline == original.timeline and fixed.revision == original.revision + 1
    assert fixed.automatic_evidence.origin == "owner_correction"
    assert "折っても割れない点" in fixed.content and "印刷で読める点" not in fixed.content
    assert "選んだもの：海色紙" in fixed.content and "本人が確認した条件：表紙に使う" in fixed.content
    assert not writer.apply((current,), (original,), (draft_edit,), (0,), revision_checks=checks).saved
    edited = store.update(fixed.id, fixed.content.replace("割れない", "変形しない"), expected_revision=fixed.revision)
    assert edited.automatic_evidence is None
    assert select_comparisons(store, (current,))[1] == {}


def test_same_commit_can_be_enriched_but_not_replayed_after_owner_disables_memory() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    option = turn("灯台カードは海色紙の方向で考えてる。", 1, AT - timedelta(minutes=2))
    chosen = turn("うん、そっちを採用することにした。", 2, AT - timedelta(minutes=1))
    reason = turn("印刷しても読めるのが理由。", 3)
    before = shared_draft((option, option.message), (chosen, chosen.message), commit=1)
    after = shared_draft(
        (option, option.message), (chosen, chosen.message), (reason, reason.message), commit=1,
        reason="印刷しても読める",
    )
    writer = SemanticMemoryWriter(store)
    saved, = writer.apply((option, chosen), (), (before,), (0,)).saved
    assert "理由" not in saved.content
    enriched, = writer.apply((option, chosen, reason), (), (after,), (0,)).saved
    assert enriched.id == saved.id and enriched.revision == saved.revision + 1
    assert "理由：印刷しても読める" in enriched.content
    store.update(enriched.id, enriched.content, enabled=False, expected_revision=enriched.revision)
    assert writer.apply((option, chosen, reason), (), (after,), (0,)).decisions[0].reason == "inactive_duplicate"


def test_verified_two_turn_correction_can_use_semantic_relation_instead_of_an_edit_word() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    target, _ = store.create("灯影譜の表紙は麻布", timeline=MemoryTimeline(topic="灯影譜", attribute="表紙の材質"))
    old = turn("灯影譜の表紙は麻布って言ったね。あの説明はまるごと私の早合点。", 1)
    current = turn("灯影譜の表紙は初版から和紙だったよ。", 2)
    turns = (old, current)
    proposed = draft(
        "灯影譜", "表紙の材質", "和紙だった", (old, old.message), (current, current.message),
        operation="correct", previous_value="麻布", target_id=target.id,
    )
    writer = SemanticMemoryWriter(store)
    assert not writer.apply(turns, (target,), (proposed,), (0,)).saved
    check = revision_check(proposed, target, turns)
    updated, = writer.apply(turns, (target,), (proposed,), (0,), revision_checks=(check,)).saved
    assert updated.id == target.id and updated.revision == target.revision + 1
    assert updated.timeline.valid_from == target.timeline.valid_from
    assert "和紙だった" in updated.content
    assert not writer.apply(turns, (target,), (proposed,), (0,), revision_checks=(check,)).saved


@pytest.mark.parametrize(
    "case", ["short", "other_value", "other_topic", "other_modifier", "quoted", "denied", "question", "no_check"],
)
def test_short_subject_requires_verified_contrast_and_unique_owner_record(case: str) -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    target, _ = store.create(
        "週末の陶芸には白土を使う", timeline=MemoryTimeline(topic="週末の陶芸", attribute="材料"),
    )
    if case in {"other_value", "other_topic"}:
        # The additional row was not in the model's shortlist.
        topic, item = ("平日の工作", "白土") if case == "other_value" else ("平日の陶芸", "磁土")
        store.create(f"{topic}には{item}を使う", timeline=MemoryTimeline(topic=topic, attribute="材料"))
    text = {
        "other_modifier": "言い間違えた。平日の陶芸は白土じゃなくて赤土だよ。",
        "quoted": "「言い間違えた。陶芸は白土じゃなくて赤土だよ」と友達が言った。",
        "denied": "言い間違えた。陶芸は白土じゃなくて赤土というわけではないよ。",
        "question": "言い間違えた。陶芸は白土じゃなくて赤土だっけ？",
    }.get(case, "言い間違えた。陶芸は白土じゃなくて赤土だよ。")
    owner = turn(text)
    proposed = draft(
        "週末の陶芸", "材料", "赤土", (owner, text), operation="correct", previous_value="白土", target_id=target.id,
    )
    check = revision_check(proposed, target, (owner,), new_value_evidence=0)
    result = SemanticMemoryWriter(store).apply(
        (owner,), (target,), (proposed,), (0,), revision_checks=() if case == "no_check" else (check,),
    )
    assert bool(result.saved) is (case == "short")
    assert store.get(target.id).revision == target.revision + int(case == "short")


@pytest.mark.parametrize("write_order", ("memory_first", "policy_first", "retired_first"))
@pytest.mark.parametrize("evidence", ("whole", "labelled", "split", "policy_excerpt"))
def test_same_request_preference_does_not_survive_retirement_as_an_ordinary_fact(
    write_order: str, evidence: str,
) -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    message = "勉強の説明は今後ずっと身近な例から始めてほしい"
    owner = turn(f"{message}。朝の飲み物は緑茶。")
    excerpt = "身近な例から始めてほしい"
    wish = ExplicitPreference(
        InteractionGuidance(scene="learning", mode="example_first"),
        excerpt if evidence == "policy_excerpt" else message + "。",
    )
    value = message if evidence in ("whole", "policy_excerpt") else excerpt
    refs = ((owner, "勉強の説明"), (owner, value)) if evidence == "split" else ((owner, message),)
    duplicate = draft("勉強の説明", "伝え方", value, *refs, claim="owner_preference", facet="preference")
    independent = draft(
        "朝の飲み物", "好み", "緑茶", (owner, "朝の飲み物は緑茶"), claim="owner_preference", facet="preference",
    )
    writer = SemanticMemoryWriter(store)
    if write_order == "memory_first":
        assert len(writer.apply((owner,), (), (duplicate, independent), (0, 1)).saved) == 2
    assert save_explicit_preferences(store, (wish,), owner.turn_id)
    if write_order == "policy_first":
        writer.apply((owner,), (), (duplicate, independent), (0, 1))
    if write_order != "retired_first":
        assert len(store.active()) == 2
    assert any(item.adaptation for item in store.active())
    retire = ExplicitPreference(wish.item, "前のお願いは取り消しで", retire=True)
    assert save_explicit_preferences(store, (retire,), "later")
    if write_order == "retired_first":
        writer.apply((owner,), (), (duplicate, independent), (0, 1))
    remaining, = store.active()
    assert "緑茶" in remaining.content


def test_retired_wish_does_not_block_an_independent_quote_containing_the_same_value() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    message = "勉強の説明は今後ずっと緑茶の例から始めてほしい"
    owner = turn(f"{message}。朝の飲み物は緑茶。")
    wish = ExplicitPreference(InteractionGuidance(scene="learning", mode="example_first"), message + "。")
    assert save_explicit_preferences(store, (wish,), owner.turn_id)
    assert save_explicit_preferences(store, (ExplicitPreference(wish.item, "もうやめて", retire=True),), "later")
    tea = draft(
        "朝の飲み物", "好み", "緑茶", (owner, "朝の飲み物は緑茶"), claim="owner_preference", facet="preference",
    )
    saved, = SemanticMemoryWriter(store).apply((owner,), (), (tea,), (0,)).saved
    assert "朝の飲み物" in saved.content
    store.close()


def test_verified_change_keeps_previous_state_instead_of_rewriting_it() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    target, _ = store.create(
        "青峰の表紙は青緑", timeline=MemoryTimeline(topic="青峰", attribute="色", valid_from=AT - timedelta(days=6)),
    )
    old = turn("青峰の表紙は青緑が定番だったよ。", 1, AT - timedelta(hours=2))
    current = turn("青峰の表紙、いまは毎号ひときわ暗い朱色で揃えている。", 2)
    turns = (old, current)
    proposed = draft(
        "青峰", "色", "朱色で揃えている", (old, old.message), (current, current.message),
        operation="change", previous_value="青緑", target_id=target.id,
    )
    writer = SemanticMemoryWriter(store)
    assert not writer.apply(turns, (target,), (proposed,), (0,)).saved
    check = revision_check(
        proposed, target, turns, relation="prior_state_later_changed", intent_evidence=1,
    )
    updated, = writer.apply(turns, (target,), (proposed,), (0,), revision_checks=(check,)).saved
    assert updated.id != target.id
    assert updated.timeline.valid_from == AT
    assert store.get(target.id).timeline.valid_until == AT


@pytest.mark.parametrize("attack", ["meaning", "stale_turn", "ambiguous_target", "hedged_value", "invalid_selector"])
def test_typed_revision_cannot_escape_snapshot_or_deterministic_evidence(attack: str) -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    target, _ = store.create("波窓帖の棚は樫材", timeline=MemoryTimeline(topic="波窓帖", attribute="棚の材質"))
    other, _ = store.create("遠火布の棚は紙製", timeline=MemoryTimeline(topic="遠火布", attribute="棚の材質"))
    old = turn("波窓帖の棚は樫材って言ったね。あの説明はまるごと私の早合点。", 1)
    current_text = {
        "ambiguous_target": "遠火布の棚は最初から桐材だったよ。",
        "hedged_value": "波窓帖の棚は桐材だったかも。",
    }.get(attack, "波窓帖の棚は最初から桐材だったよ。")
    current = turn(current_text, 2)
    turns = (old, current)
    proposed = draft(
        "波窓帖", "棚の材質", "桐材だった", (old, old.message), (current, current.message),
        operation="correct", previous_value="樫材", target_id=target.id,
    )
    overrides = {
        "meaning": {"relation": "prior_state_later_changed"},
        "invalid_selector": {"new_value_evidence": 2},
    }.get(attack, {})
    check = revision_check(proposed, target, turns, **overrides)
    if attack == "stale_turn":
        turns = (*turns, turn("今の話は一旦保留。", 3))
    result = SemanticMemoryWriter(store).apply(turns, (target, other), (proposed,), (0,), revision_checks=(check,))
    assert not result.saved
    assert store.get(target.id).revision == target.revision


def test_multiple_topics_keep_literal_material_claims_and_only_required_evidence() -> None:
    owner = turn("そういや週末の木工教室に通い始めたんだ。あと辛いコーヒーは苦手で、深煎りばっかり選んでる。")
    first = draft(
        "木工教室", "取り組み", "木工教室に通い始めた", (owner, "週末の木工教室に通い始めたんだ"),
        claim="current_activity", facet="project",
    )
    second = draft(
        "コーヒー", "好み", "深煎りばっかり選んでる", (owner, "辛いコーヒーは苦手で、深煎りばっかり選んでる"),
        claim="owner_preference", facet="preference",
    )
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    result = SemanticMemoryWriter(store).apply((owner,), (), (first, second), (0, 1))
    assert "木工教室に通い始めた" in result.saved[0].content
    assert result.saved[0].timeline.horizon == "ongoing"
    assert result.saved[0].timeline.expires_at == AT + timedelta(days=180)
    assert "深煎りばっかり選んでる" in result.saved[1].content
    assert result.saved[1].facet == "preference"
    assert result.saved[1].automatic_evidence.signals[0].quote == "辛いコーヒーは苦手で、深煎りばっかり選んでる"


def test_multiturn_episode_has_bounded_distinct_quotes_and_local_day_of_reference() -> None:
    first = turn("陶芸展のこと話したかったんだ。")
    second = turn("昨日さ、はじめて自分の作品を会場に並べられた。", 2, AT + timedelta(hours=24))
    chosen = draft(
        "陶芸展", "経験", "はじめて自分の作品を会場に並べられた",
        (first, "陶芸展のこと話したかったんだ"), (second, "昨日さ、はじめて自分の作品を会場に並べられた"),
        claim="owner_experience", facet="detail", time_hint="昨日",
    )
    store = PersistentMemoryStore(":memory:", clock=lambda: AT + timedelta(hours=25))
    output = SemanticMemoryWriter(store).apply((first, second), (), (chosen,), (0,))
    (row,) = output.saved
    assert row.timeline.occurred_at == datetime(2026, 11, 19, 15, tzinfo=UTC)
    assert row.timeline.horizon == "episode"
    assert tuple(signal.request_id for signal in row.automatic_evidence.signals) == (first.turn_id, second.turn_id)


def test_titled_multiturn_episode_retains_grounded_setting_beside_outcome() -> None:
    setting = turn("きのう海雲市の朗読会で初めて舞台に立ったんよ。")
    outcome = turn("演目の『紙の河』を最後まで読みきれたよ。", 2)
    chosen = draft(
        "『紙の河』", "出来事", "演目の『紙の河』を最後まで読みきれた",
        (setting, setting.message), (outcome, outcome.message),
        claim="owner_experience", facet="detail", time_hint="きのう",
        context="海雲市の朗読会で初めて舞台に立った",
    )
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    (memory,) = SemanticMemoryWriter(store).apply((setting, outcome), (), (chosen,), (0,)).saved
    assert memory.timeline.topic == "『紙の河』"
    assert memory.content == (
        "『紙の河』（出来事）：海雲市の朗読会で初めて舞台に立った。"
        "演目の『紙の河』を最後まで読みきれた"
    )
    assert memory.timeline.occurred_at == datetime(2026, 11, 18, 15, tzinfo=UTC)
    assert memory.automatic_evidence is not None
    assert tuple(item.request_id for item in memory.automatic_evidence.signals) == (setting.turn_id, outcome.turn_id)


@pytest.mark.parametrize(
    ("setting", "context", "quote_setting"),
    [
        ("海雲市の朗読会に出た。", "司会者として登壇した", True),
        ("海雲市の朗読会で司会をしたわけじゃない。", "海雲市の朗読会で司会をした", True),
        ("別件で自分の彫刻を会場に展示した。", "自分の彫刻を会場に展示した", False),
    ],
)
def test_episode_context_cannot_use_an_invention_negation_or_uncited_statement(
    setting: str, context: str, quote_setting: bool,
) -> None:
    first = turn(setting)
    second = turn("演目の『紙の河』を最後まで読みきれたよ。", 2)
    refs = ((first, first.message), (second, second.message)) if quote_setting else ((second, second.message),)
    chosen = draft(
        "『紙の河』", "出来事", "演目の『紙の河』を最後まで読みきれた", *refs,
        claim="owner_experience", facet="detail", context=context,
    )
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    outcome = SemanticMemoryWriter(store).apply((first, second), (), (chosen,), (0,))
    assert not outcome.saved
    assert outcome.decisions[0].reason == "unanchored_context"


def test_fabricated_excerpts_uncertainty_and_partial_negation_do_not_write() -> None:
    owners = (
        turn("自分は深煎りのコーヒーを選ぶ。", 1),
        turn("もし春だったら、木工教室に通う。", 2),
        turn("友達は『浅煎りコーヒーが好き』と話していた。", 3),
        turn("今日は紅茶だけを頼む。", 4),
        turn("ラベンダーの香りが好きなわけではない。", 5),
        turn("個人的な住所とコーヒーのことを話した。この話は覚えないで。", 6),
    )
    candidates = (
        draft("コーヒー", "好み", "深煎りのコーヒーを選ぶ", (owners[0], "私は深煎りのコーヒーを選ぶ")),
        draft("木工教室", "習慣", "木工教室に通う", (owners[1], "木工教室に通う")),
        draft("コーヒー", "嗜好", "浅煎りコーヒーが好き", (owners[2], "浅煎りコーヒーが好き")),
        draft("紅茶", "好み", "紅茶だけを頼む", (owners[3], "紅茶だけを頼む")),
        draft("ラベンダー", "好み", "ラベンダーの香りが好き", (owners[4], "ラベンダーの香りが好き")),
        draft("コーヒー", "活動", "コーヒーのことを話した", (owners[5], "コーヒーのことを話した")),
    )
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    output = SemanticMemoryWriter(store).apply(owners, (), candidates, tuple(range(6)))
    assert not output.saved
    assert [decision.reason for decision in output.decisions] == [
        "unsupported_quote", "non_assertion", "unsupported_quote", "temporary", "non_assertion", "unsupported_quote",
    ]


def test_model_cannot_add_a_topic_or_value_and_verification_can_only_drop() -> None:
    owner = turn("いつも海の朝に散歩するのが気に入っているよ。")
    bad_topic = draft("北海道旅行", "習慣", "散歩するのが気に入っている", (owner, owner.message))
    bad_value = draft("散歩", "習慣", "毎週3回散歩する", (owner, owner.message))
    good = draft("散歩", "好み", "海の朝に散歩するのが気に入っている", (owner, owner.message))
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    output = SemanticMemoryWriter(store).apply((owner,), (), (bad_topic, bad_value, good), (0, 1, 99, True))
    assert not output.saved
    assert [row.reason for row in output.decisions] == ["unanchored_topic", "unanchored_value", "not_verified"]


def test_questions_not_facts_and_mixed_short_term_aside_does_not_discard_separate_preference() -> None:
    a = turn("抹茶の焼き菓子、普段から美味しいと感じてた？")
    b = turn("今日は何も食べないけど。でも、昔から柚子の焼き菓子を好んで食べてる。仮に晩御飯がなくても無理しない。", 2)
    a_draft = draft("抹茶", "好み", "普段から美味しいと感じてた", (a, a.message))
    b_draft = draft(
        "焼き菓子", "好み", "柚子の焼き菓子を好んで食べてる",
        (b, "昔から柚子の焼き菓子を好んで食べてる。"),
        claim="owner_preference", facet="preference",
    )
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    judged = SemanticMemoryWriter(store).apply((a, b), (), (a_draft, b_draft), (0, 1))
    assert [record.reason for record in judged.decisions] == ["non_assertion", "create"]


def test_explicit_correction_is_cas_guarded_and_state_change_preserves_history() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    timeline = MemoryTimeline(horizon="ongoing", topic="発表会", attribute="会場", valid_from=AT - timedelta(days=3))
    record, _ = store.create("発表会の会場は第一講堂", timeline=timeline)
    owner = turn("発表会の会場は第一講堂じゃなくて第二講堂だった、前のは訂正。")
    corrected = draft(
        "発表会", "会場", "第二講堂だった", (owner, owner.message), operation="correct",
        previous_value="第一講堂", target_id=record.id,
    )
    output = SemanticMemoryWriter(store).apply((owner,), (record,), (corrected,), (0,))
    (new,) = output.saved
    assert new.id == record.id and new.revision == 2 and new.timeline == timeline
    with_stale_snapshot = SemanticMemoryWriter(store).apply((owner,), (record,), (corrected,), (0,))
    assert with_stale_snapshot.decisions[0].reason == "stale_or_conflicting_revision"
    changed = turn("発表会の会場が第二講堂から中央広場に変わった。", 2)
    change = draft(
        "発表会", "会場", "中央広場に変わった", (changed, changed.message), operation="change",
        previous_value="第二講堂", target_id=record.id,
    )
    (newer,) = SemanticMemoryWriter(store).apply((changed,), (new,), (change,), (0,)).saved
    assert newer.id != record.id
    assert store.get(record.id).timeline.valid_until == AT
    assert all(row.id != record.id for row in store.active())


def test_same_slot_new_conflicts_no_cross_slot_revision_or_resurrection() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create(
        "陶芸展の会場は北館",
        timeline=MemoryTimeline(topic="陶芸展", attribute="会場"),
    )
    owner = turn("陶芸展は北館じゃなくて南館だった。")
    wrong_scope = draft(
        "陶芸展", "日程", "南館だった", (owner, owner.message), operation="correct",
        previous_value="北館", target_id=original.id,
    )
    conflicting_create = draft("陶芸展", "会場", "南館だった", (owner, owner.message))
    result = SemanticMemoryWriter(store).apply((owner,), (original,), (wrong_scope, conflicting_create), (0, 1))
    assert [item.reason for item in result.decisions] == ["wrong_scope", "slot_conflict"]
    store.update(original.id, original.content, enabled=False)
    disabled = SemanticMemoryWriter(store).apply((owner,), (), (conflicting_create,), (0,))
    assert disabled.decisions[0].reason == "slot_conflict"


def test_revision_evidence_can_span_two_sentences_of_the_latest_turn() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create(
        "木工会は金曜日", timeline=MemoryTimeline(topic="木工会", attribute="曜日"),
    )
    authority = "木工会は金曜日って言ったけど勘違いだった。"
    correction = "実際は木曜日だよ。"
    owner = turn(authority + correction)
    item = draft(
        "木工会", "曜日", "木曜日だよ", (owner, authority), (owner, correction),
        operation="correct", previous_value="金曜日", target_id=original.id,
    )
    (saved,) = SemanticMemoryWriter(store).apply((owner,), (original,), (item,), (0,)).saved
    assert saved.id == original.id and saved.revision == 2 and "木曜日" in saved.content
    assert "金曜日" not in saved.content


def test_open_suggestion_cannot_fill_missing_new_value_or_end_state_without_previous_value() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    old, _ = store.create("読書会は火曜日", timeline=MemoryTimeline(topic="読書会", attribute="曜日"))
    owner = turn("最近、読書会の曜日が水曜に変わった。")
    proposed = draft(
        "読書会", "曜日", "水曜に変わった", (owner, owner.message), operation="change",
        previous_value="火曜日", target_id=old.id,
    )
    result = SemanticMemoryWriter(store).apply((owner,), (old,), (proposed,), (0,))
    assert result.decisions[0].reason == "no_revision_authority"
    assert store.get(old.id).revision == old.revision


def test_transition_links_distinct_old_and_new_turns_and_uses_grounded_jst_day() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create(
        "夜凪通信の用紙はA5判",
        timeline=MemoryTimeline(topic="夜凪通信", attribute="用紙", valid_from=AT - timedelta(days=10)),
    )
    old = turn("夜凪通信の用紙、前はＡ５判だったよ。", 1, AT - timedelta(minutes=2))
    change = turn("きのうからB6判で刷ってるんだ。", 2)
    proposed = draft(
        "夜凪通信", "用紙", "B6判で刷ってる", (old, old.message), (change, change.message),
        operation="change", previous_value="A5判", target_id=original.id, time_hint="きのう",
    )
    (new,) = SemanticMemoryWriter(store).apply((old, change), (original,), (proposed,), (0,)).saved
    cutoff = datetime(2026, 11, 18, 15, tzinfo=UTC)
    assert new.timeline.valid_from == cutoff
    assert store.get(original.id).timeline.valid_until == cutoff
    assert new.automatic_evidence.date_precision == "day"
    assert tuple(row.request_id for row in new.automatic_evidence.signals) == (old.turn_id, change.turn_id)


def test_change_wont_use_an_exact_date_from_an_unrelated_statement_or_predate_the_old_record() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create(
        "夜凪通信の用紙はA5判",
        timeline=MemoryTimeline(topic="夜凪通信", attribute="用紙", valid_from=AT - timedelta(hours=2)),
    )
    owner = turn("きのうは広報の締切に間に合ったよ。夜凪通信の用紙はA5判からB6判に変えた。")
    unrelated = draft(
        "夜凪通信", "用紙", "B6判に変えた",
        (owner, "きのうは広報の締切に間に合ったよ。"), (owner, "夜凪通信の用紙はA5判からB6判に変えた。"),
        operation="change", previous_value="A5判", target_id=original.id, time_hint="きのう",
    )
    earlier = turn("夜凪通信の用紙はA5判から、きのうB6判に変えた。")
    backdated = draft(
        "夜凪通信", "用紙", "B6判に変えた", (earlier, earlier.message),
        operation="change", previous_value="A5判", target_id=original.id, time_hint="きのう",
    )
    writer = SemanticMemoryWriter(store)
    assert writer.apply((owner,), (original,), (unrelated,), (0,)).decisions[0].reason == "unanchored_time"
    assert writer.apply((earlier,), (original,), (backdated,), (0,)).decisions[0].reason == "stale_instruction"
    assert store.get(original.id).revision == original.revision


def test_explicit_identified_correction_without_repeating_old_value_is_still_cas_guarded() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create("丘風誌のページ数は12", timeline=MemoryTimeline(topic="丘風誌", attribute="ページ数"))
    owner = turn("丘風誌のページ数、前のは数え違えたから訂正してね。正しくは15枚。")
    authority = "丘風誌のページ数、前のは数え違えたから訂正してね。"
    item = draft(
        "丘風誌", "ページ数", "15枚", (owner, authority), (owner, "正しくは15枚。"),
        operation="correct", previous_value="12", target_id=original.id,
        revision_authority={"turn_id": owner.turn_id, "quote": authority},
    )
    writer = SemanticMemoryWriter(store)
    (saved,) = writer.apply((owner,), (original,), (item,), (0,)).saved
    assert saved.id == original.id and saved.revision == 2 and "15枚" in saved.content
    assert writer.apply((owner,), (original,), (item,), (0,)).decisions[0].reason == "stale_or_conflicting_revision"


def test_unusable_optional_authority_neither_grants_nor_masks_split_turn_proof() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create("浜風記録の図表は横長", timeline=MemoryTimeline(topic="浜風記録", attribute="図表の形"))
    old = turn("浜風記録は横長って伝えたけど、私が読み違えた。", 1)
    new = turn("浜風記録に載せている図表はずっと正方形。", 2)
    proposed = draft(
        "浜風記録", "図表の形", "ずっと正方形", (old, old.message), (new, new.message),
        operation="correct", previous_value="横長", target_id=original.id,
        revision_authority={"turn_id": old.turn_id, "quote": old.message},
    )
    writer = SemanticMemoryWriter(store)
    unsigned = turn("浜風記録は横長って前は聞いた。", 1)
    unsupported = proposed.model_copy(update={
        "evidence": (EvidenceReference(turn_id=unsigned.turn_id, quote=unsigned.message), proposed.evidence[1]),
        "revision_authority": EvidenceReference(turn_id=unsigned.turn_id, quote=unsigned.message),
    })
    assert not writer.apply((unsigned, new), (original,), (unsupported,), (0,)).saved
    retained, = writer.apply((old, new), (original,), (proposed,), (0,)).saved
    assert retained.id == original.id and retained.revision == original.revision + 1


def test_related_project_does_not_authorize_edit_and_invented_literal_is_rejected() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create(
        "野鳥の図版番号は112",
        timeline=MemoryTimeline(topic="野鳥", attribute="図版番号"),
    )
    owner = turn("野鳥の図版番号、訂正してね。新しく使う番号は15。")
    authority = "野鳥の図版番号、訂正してね。"
    candidate = draft(
        "野鳥", "図版番号", "15", (owner, authority), (owner, "新しく使う番号は15。"),
        operation="correct", previous_value="12", target_id=original.id,
        revision_authority={"turn_id": owner.turn_id, "quote": authority},
    )
    writer = SemanticMemoryWriter(store)
    assert writer.apply((owner,), (original,), (candidate,), (0,)).decisions[0].reason == "no_revision_authority"
    other = turn("星図の図版番号、訂正してね。新しく使う番号は15。")
    other_evidence = (
        EvidenceReference(turn_id=other.turn_id, quote="星図の図版番号、訂正してね。"),
        EvidenceReference(turn_id=other.turn_id, quote="新しく使う番号は15。"),
    )
    wrong_target = candidate.model_copy(update={
        "evidence": other_evidence, "revision_authority": other_evidence[0], "previous_value": "112",
    })
    assert writer.apply((other,), (original,), (wrong_target,), (0,)).decisions[0].reason == "no_revision_authority"
    assert store.get(original.id).revision == original.revision


def test_distinct_grounded_scopes_are_not_an_intra_batch_contradiction() -> None:
    text = "仕事中は紅茶は微糖派です。休憩時間は紅茶は無糖にしてる。"
    owner = turn(text)
    first = draft(
        "紅茶", "好み", "微糖派です", (owner, "仕事中は紅茶は微糖派です。"),
        claim="owner_preference", facet="preference", scope_hint="仕事中",
    )
    second = draft(
        "紅茶", "好み", "無糖にしてる", (owner, "休憩時間は紅茶は無糖にしてる。"),
        claim="owner_preference", facet="preference", scope_hint="休憩時間",
    )
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    writer = SemanticMemoryWriter(store)
    both = writer.apply((owner,), (), (first, second), (0, 1))
    assert set(item.timeline.scope for item in both.saved) == {"仕事中", "休憩時間"}
    assert all(item.timeline.scope in item.content for item in both.saved)
    invalid = second.model_copy(update={"scope_hint": "日曜日"})
    assert writer.apply((owner,), (), (invalid,), (0,)).decisions[0].reason == "unanchored_scope"


def test_scoped_revision_requires_the_owner_to_witness_the_scope_in_recent_evidence() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create(
        "仕事中は紅茶が微糖",
        timeline=MemoryTimeline(topic="紅茶", attribute="好み", scope="仕事中"),
    )
    owner = turn("紅茶の好みは微糖から無糖に変わった。")
    change = draft(
        "紅茶", "好み", "無糖に変わった", (owner, owner.message), operation="change",
        previous_value="微糖", target_id=original.id,
    )
    draft_writer = SemanticMemoryWriter(store)
    assert draft_writer.apply((owner,), (original,), (change,), (0,)).decisions[0].reason == "no_revision_authority"
    clear = turn("仕事中の紅茶の好みは微糖から無糖に変わった。")
    specific = change.model_copy(update={"evidence": (EvidenceReference(turn_id=clear.turn_id, quote=clear.message),)})
    assert draft_writer.apply((clear,), (original,), (specific,), (0,)).saved[0].timeline.scope == "仕事中"


def test_prior_explicit_misstatement_is_not_a_new_fact_and_can_authorize_neighboring_correction() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create(
        "冬雲だよりの紙は画用紙",
        timeline=MemoryTimeline(topic="冬雲だより", attribute="用紙"),
    )
    before = turn("『冬雲だよりは画用紙だ』と先に言ったけど、記憶違いだった。")
    after = turn("冬雲だよりはもとからケント紙に刷ってる。用紙を変えたわけではないよ。", 2)
    current = "冬雲だよりはもとからケント紙に刷ってる。"
    as_new = draft("冬雲だより", "用紙", "もとからケント紙に刷ってる", (after, current))
    writer = SemanticMemoryWriter(store)
    assert writer.apply((before, after), (), (as_new,), (0,)).decisions[0].reason == "unresolved_correction"
    corrected = draft(
        "冬雲だより", "用紙", "もとからケント紙に刷ってる", (before, before.message), (after, current),
        operation="correct", previous_value="画用紙", target_id=original.id,
    )
    (saved,) = writer.apply((before, after), (original,), (corrected,), (0,)).saved
    assert saved.id == original.id and saved.revision == 2 and "ケント紙" in saved.content
    assert saved.timeline.valid_until is None and saved.timeline.valid_from is None


def test_earlier_misstatement_does_not_authorize_other_named_subject_or_missing_actual_cue() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    original, _ = store.create("冬雲の用紙は画用紙", timeline=MemoryTimeline(topic="冬雲", attribute="用紙"))
    writer = SemanticMemoryWriter(store)
    for premise, new in (
        ("冬雲は画用紙と言った。記憶違いだと言ったわけではない。", "冬雲はケント紙に刷ってる。"),
        ("「冬雲は画用紙で、私の記憶違いだった」と台本に書いた。", "冬雲はケント紙に刷ってる。"),
        ("「冬雲は画用紙」と言ったけど、記憶違いだった。", "夏浜はケント紙に刷ってる。"),
    ):
        prior, current = turn(premise), turn(new, 2)
        draft_update = draft(
            "冬雲", "用紙", "ケント紙に刷ってる", (prior, premise), (current, new),
            operation="correct", previous_value="画用紙", target_id=original.id,
        )
        assert not writer.apply((prior, current), (original,), (draft_update,), (0,)).saved
    assert store.get(original.id).revision == original.revision


def test_count_correction_allows_split_subject_when_the_owner_explicitly_names_same_object() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    target, _ = store.create(
        "星雪冊子は文庫判で九冊。", timeline=MemoryTimeline(topic="星雪冊子", attribute="冊数"),
    )
    other, _ = store.create(
        "朝帆冊子は文庫判で九冊。", timeline=MemoryTimeline(topic="朝帆冊子", attribute="冊数"),
    )
    before = turn("星雪冊子は九冊と前に話したけど、数え違いだったんだ。")
    after = turn("初めから十三冊。星雪冊子を刷り増したのではなく、最初の数のこと。", 2)
    item = draft(
        "星雪冊子", "冊数", "初めから十三冊", (before, before.message), (after, "初めから十三冊。"),
        operation="correct", previous_value="九冊", target_id=target.id,
    )
    writer = SemanticMemoryWriter(store)
    unrelated = turn("朝帆冊子は初めから十三冊。星雪冊子については別件の話。", 2)
    bad = item.model_copy(update={"evidence": (
        item.evidence[0], EvidenceReference(turn_id=unrelated.turn_id, quote="初めから十三冊。"),
    )})
    assert writer.apply((before, unrelated), (target, other), (bad,), (0,)).decisions[0].reason == (
        "no_revision_authority"
    )
    (fixed,) = writer.apply((before, after), (target, other), (item,), (0,)).saved
    assert fixed.id == target.id and "十三冊" in fixed.content and "九冊" not in fixed.content


def test_temporal_reorganization_uses_anchored_old_fragment_and_neighboring_named_owner_turn() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    first, _ = store.create(
        "遠雲箱ではリストを色別に分類している。",
        timeline=MemoryTimeline(topic="遠雲箱", attribute="分類方法", valid_from=AT - timedelta(days=4)),
    )
    older = turn("遠雲箱の話ね。前は色別に揃えていて、それが当時のやり方。")
    latest = turn("置き直して、季節別に組み替えた。遠雲箱は今後もその方法でいく。", 2)
    item = draft(
        "遠雲箱", "分類方法", "季節別に組み替えた", (older, "前は色別に揃えていて、それが当時のやり方。"),
        (latest, "季節別に組み替えた。"), operation="change", previous_value="色別", target_id=first.id,
    )
    (second,) = SemanticMemoryWriter(store).apply((older, latest), (first,), (item,), (0,)).saved
    assert second.id != first.id and second.timeline.valid_from == AT
    assert store.get(first.id).timeline.valid_until == AT


def test_definite_later_retraction_blocks_only_the_matching_material_value() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    before = turn("花帆図を七枚作ると決めたよ。")
    retract = turn("その案、七枚は未定。枚数はまだ決めてない。", 2)
    unrelated = turn("雪紋図の七枚という予定は撤回した。", 2)
    item = draft("花帆図", "作成枚数", "七枚作ると決めた", (before, before.message))
    writer = SemanticMemoryWriter(store)
    assert writer.apply((before, retract), (), (item,), (0,)).decisions[0].reason == "retracted_create"
    assert writer.apply((before, unrelated), (), (item,), (0,)).saved


def test_only_known_activity_continuation_isnt_second_project_after_detail_withdrawal() -> None:
    store = PersistentMemoryStore(":memory:", clock=lambda: AT)
    known, _ = store.create(
        "碧石棚の木枠を試作中。", timeline=MemoryTimeline(topic="碧石棚", attribute="活動", horizon="ongoing"),
    )
    earlier = turn("碧石棚は今度、十台作るかも。")
    middle = turn("それは他の人の案。いくつ作るかはまだ未定。", 2)
    latest = turn("続けてるのは木枠を削る試作で、台数は保留ね。", 3)
    duplicate = draft(
        "木枠を削る試作", "活動", "続けてるのは木枠を削る試作", (latest, latest.message),
        claim="current_activity", facet="project",
    )
    writer = SemanticMemoryWriter(store)
    assert writer.apply((earlier, middle, latest), (known,), (duplicate,), (0,)).decisions[0].reason == (
        "continued_known_activity"
    )
    new = turn("別件。絵図の具合を調整する試作を始めたところ。", 3)
    separate = draft(
        "絵図", "活動", "絵図の具合を調整する試作を始めた", (new, new.message),
        claim="current_activity", facet="project",
    )
    assert writer.apply((earlier, middle, new), (known,), (separate,), (0,)).saved
