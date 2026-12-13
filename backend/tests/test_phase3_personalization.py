import asyncio
from hashlib import sha256

import pytest

from app.adaptive_contract import ApprovedAdaptation, GuidanceMode, InteractionGuidance, Scene
from app.adaptive_policy import extract_rule_spans, infer_scene, resolve_policy_from_snapshot
from app.context_builder import build_context
from app.conversation import DialogueContext
from app.experience_evidence import EvidenceReference, ExperienceDraft, ExperienceTurn, ExperienceWindow
from app.experience_proposals import ApprovedMemorySnapshot, apply_proposal, local_proposals, merge_model_proposals
from app.interaction_guidance import can_ground_guidance, extract_guidance_spans
from app.persistent_memory import PersistentMemoryStore


@pytest.fixture
def store():
    database = PersistentMemoryStore.in_memory()
    try:
        yield database
    finally:
        database.close()


def approved(content: str, scene: Scene, *modes: GuidanceMode) -> ApprovedAdaptation:
    return ApprovedAdaptation(
        content_hash=sha256(content.encode()).hexdigest(), evidence=content, origin="experience_model",
        rules=(), guidance=tuple(InteractionGuidance(scene=scene, mode=mode) for mode in modes),
    )


def dialogue(store: PersistentMemoryStore, message: str, *, adapt: bool = True, use_memory: bool = True):
    return build_context(
        DialogueContext(()), message, "balanced", adapt=adapt, guidance_memories=store.active() if use_memory else (),
    )


def test_approved_voice_feedback_progresses_across_fresh_contexts_and_respects_withdrawal(store):
    consultation = "相談：転職の話で少し迷っている。"
    assert dialogue(store, consultation).speech_gap_ms == 0

    first = "今後の相談では文の間を長めに空けて、ゆっくり話してほしい。"
    previous, _ = store.create(
        first, facet="preference", adaptation=approved(first, "consultation", "unhurried", "slower_speech"),
    )
    context = dialogue(store, consultation)
    assert (context.speech_gap_ms, context.speech_speed_percent, context.speech_speed_source) == (360, 92, "approved")
    assert context.history_dependencies == ((previous.id, previous.revision, previous.content_hash),)
    assert context.acting_preferences is None  # Bounded VOICEVOX presentation, not prompt preferences.

    # Temporary urgency removes deliberate waiting without inferring a desire for fast speech.
    hurried = dialogue(store, "相談：今回は急いで答えて。選択肢を一緒に考えたい。")
    assert (hurried.speech_gap_ms, hurried.speech_speed_percent) == (0, 92)
    override = dialogue(store, "相談：今日は少し速く話してください。次に何ができる？")
    assert (override.speech_gap_ms, override.speech_speed_percent) == (360, 108)
    assert override.speech_speed_source == "current"
    assert dialogue(store, consultation).speech_speed_percent == 92
    assert dialogue(store, "技術説明：更新手順を教えて。").speech_gap_ms == 0
    assert dialogue(store, consultation, adapt=False).speech_speed_percent == 100
    assert dialogue(store, consultation, use_memory=False).speech_speed_percent == 100

    better = "今後の相談では文と文の間は半拍置いてほしい。話す速度は普通に戻してほしい。"
    revised = store.update(
        previous.id, better, expected_revision=previous.revision,
        adaptation=approved(better, "consultation", "brief_pause", "normal_speech"),
    )
    assert revised and revised.revision == previous.revision + 1
    improved = dialogue(store, consultation)
    assert (improved.speech_gap_ms, improved.speech_speed_percent, improved.speech_speed_source) == (180, 100, None)
    assert improved.history_dependencies == ((revised.id, revised.revision, revised.content_hash),)
    store.set_enabled(revised.id, False, expected_revision=revised.revision)
    withdrawn = dialogue(store, consultation)
    assert (withdrawn.speech_gap_ms, withdrawn.speech_speed_percent, withdrawn.history_dependencies) == (0, 100, ())


def test_voice_conflict_does_not_average_or_fall_through_to_another_scope(store):
    phrase = "相談：今後の選択を考えたい。"
    general = "普段は話す速さを普通に戻してほしい。"
    slower = "相談ではゆっくり話してほしい。"
    faster = "相談では少し速く話してほしい。"
    for text, scene, mode in (
        (general, "general", "normal_speech"), (slower, "consultation", "slower_speech"),
    ):
        store.create(text, facet="preference", adaptation=approved(text, scene, mode))
    assert dialogue(store, phrase).speech_speed_percent == 92  # Narrow scope overrides general.
    other, _ = store.create(faster, facet="preference", adaptation=approved(faster, "consultation", "faster_speech"))
    conflict = dialogue(store, phrase)
    assert (conflict.speech_speed_percent, conflict.speech_speed_source) == (100, None)
    assert conflict.history_dependencies == ()
    transient = dialogue(store, "相談：今回はゆっくり話して。")
    assert (transient.speech_speed_percent, transient.speech_speed_source) == (92, "current")
    store.set_enabled(other.id, False, expected_revision=other.revision)
    same_clause = dialogue(store, "相談：今回はゆっくり話して、同時に速く話して。")
    assert same_clause.speech_speed_percent == 100  # No fallback to the slower approved voice.


def test_short_current_urgency_removes_only_deliberate_gap(store):
    saved = "相談では文と文の間を長めに空けて、ゆっくり話してほしい。"
    store.create(
        saved, facet="preference", adaptation=approved(saved, "consultation", "unhurried", "slower_speech"),
    )
    explicit = "相談：今回は急いで"
    assert not extract_guidance_spans(explicit)  # Never a proposal or persistent preference.
    context = dialogue(store, explicit)
    assert (context.speech_gap_ms, context.speech_speed_percent, context.speech_speed_source) == (0, 92, "approved")
    for message in (
        "相談：今回は急いでなくていい。",
        "相談：今回は急いで答えてとは言ってない。",
        "相談：今回は急いで答えてもらう必要はない。",
        "相談：「今回は急いで」と引用して。",
        "相談：今回は急いで資料を作った。",
        "相談：次回から急いで答えてほしい。",
        "相談：その件について整理して。",
    ):
        later = dialogue(store, message)
        assert (later.speech_gap_ms, later.speech_speed_percent) == (360, 92), message


def test_compound_voice_preferences_are_reviewed_and_applied_independently(store):
    current = "普段は文の間を長めに空けて、速めに話してほしい。"
    baseline, _ = store.create(
        current, facet="preference", adaptation=approved(current, "general", "unhurried", "faster_speech"),
    )
    message = "技術説明ではゆっくり話して、雑談では普通に話してほしい。"
    turn = ExperienceTurn(turn_id="b" * 32, message=message, scene="development")
    window = ExperienceWindow(turns=(turn,), approved=())
    technical, casual = asyncio.run(local_proposals(window, ApprovedMemorySnapshot()))
    assert (technical.evidence[0].quote, casual.evidence[0].quote) == (
        "技術説明ではゆっくり話して", "雑談では普通に話してほしい",
    )
    assert technical.guidance == (InteractionGuidance(scene="development", mode="slower_speech"),)
    assert casual.guidance == (InteractionGuidance(scene="casual", mode="normal_speech"),)
    assert store.active() == (baseline,)
    assert dialogue(store, message).speech_speed_percent == 108

    apply_proposal(store, technical)
    assert dialogue(store, "技術説明：関数の戻り値の型を整理して。").speech_speed_percent == 92
    assert dialogue(store, "雑談：今日見た夕焼けの話をしよう。").speech_speed_percent == 108
    assert dialogue(store, "学習：分数の仕組みを教えて。").speech_speed_percent == 108
    apply_proposal(store, casual)
    assert dialogue(store, "雑談：今日見た夕焼けの話をしよう。").speech_speed_percent == 100
    hurry = dialogue(store, "今回は急いで。技術説明：関数の戻り値の型を整理して。")
    assert (hurry.speech_gap_ms, hurry.speech_speed_percent) == (0, 92)
    normal = dialogue(store, "技術説明：関数の戻り値の型を整理して。")
    assert (normal.speech_gap_ms, normal.speech_speed_percent) == (360, 92)


def test_short_compound_leaves_explanation_unresolved_without_explicit_preceding_scene():
    message = "説明はゆっくり、雑談は普段どおり"
    turn = ExperienceTurn(turn_id="b" * 32, message=message, scene="casual")
    only_casual, = asyncio.run(local_proposals(ExperienceWindow(turns=(turn,), approved=()), ApprovedMemorySnapshot()))
    assert only_casual.guidance == (InteractionGuidance(scene="casual", mode="normal_speech"),)

    previous = ExperienceTurn(turn_id="a" * 32, message="学習：分数の仕組みを教えて。", scene="learning")
    study, casual = asyncio.run(local_proposals(
        ExperienceWindow(turns=(previous, turn), approved=()), ApprovedMemorySnapshot(),
    ))
    assert study.guidance == (InteractionGuidance(scene="learning", mode="slower_speech"),)
    assert [item.quote for item in study.evidence] == [previous.message, "説明はゆっくり"]
    assert casual.guidance == only_casual.guidance and len(casual.evidence) == 1

    unspecified = previous.model_copy(update={"message": "別の例も聞きたい。"})
    again, = asyncio.run(local_proposals(
        ExperienceWindow(turns=(unspecified, turn), approved=()), ApprovedMemorySnapshot(),
    ))
    assert again.guidance == only_casual.guidance


@pytest.mark.parametrize("negative", [
    "学習はゆっくり、雑談は普段どおり。",
    "技術説明ではゆっくり話した、雑談では普段どおりだった。",
    "技術説明ではゆっくり話してほしくない、雑談は普段どおり。",
    "今回だけ技術説明ではゆっくり話して、雑談は普段どおり。",
    "「技術説明ではゆっくり話して、雑談では普通に話してほしい」と友人が言っていた。",
])
def test_compound_voice_preferences_do_not_generalize_narration_or_negative_examples(negative):
    assert not extract_guidance_spans(negative)


def test_model_cannot_move_compound_voice_preferences_across_scenes():
    evidence = ("技術説明ではゆっくり話して、雑談では普通に話してほしい。",)
    for scene, mode in (("development", "slower_speech"), ("casual", "normal_speech")):
        assert can_ground_guidance(InteractionGuidance(scene=scene, mode=mode), evidence)
    for scene in ("learning", "general", "casual"):
        assert not can_ground_guidance(InteractionGuidance(scene=scene, mode="slower_speech"), evidence)


@pytest.mark.parametrize("text", [
    "久しぶり。ゆっくり旅行できたよ。",
    "友人はゆっくり話してほしいと言ってた。",
    "今回は時間がないので、ゆっくり考えることだけは避けて教えて。",
    "仮にもう少し速く話したらどうなるか考えて。",
    "今後はゆっくり話してほしい。",
    "今の声、速すぎたかも。",
    "しずくが『ゆっくり話してください』と言ってた。",
])
def test_unrelated_evaluation_and_future_proposal_are_not_current_audio_commands(store, text):
    assert dialogue(store, text).speech_speed_percent == 100


def test_local_voice_modes_cannot_be_grounded_in_a_different_modality_or_direction():
    slower = InteractionGuidance(scene="learning", mode="slower_speech")
    faster = slower.model_copy(update={"mode": "faster_speech"})
    brief = InteractionGuidance(scene="consultation", mode="brief_pause")
    assert can_ground_guidance(slower, ("今後の勉強ではゆっくり話してほしい。",))
    assert not can_ground_guidance(faster, ("今後の勉強ではゆっくり話してほしい。",))
    assert not can_ground_guidance(slower, ("勉強では問題をゆっくり考えてほしい。",))
    explicit = "相談では次から文と文の間は半拍置いてほしい。"
    assert can_ground_guidance(brief, (explicit,))
    assert not can_ground_guidance(brief, ("相談では考える間を長めにとってほしい。",))
    assert [item.mode for block in extract_guidance_spans(explicit) for item in block.items] == ["brief_pause"]


def test_short_spoken_gap_does_not_mean_no_pause_or_a_short_explanation():
    gap = "今後の相談では文と文の間を短めに空けて"
    rate = "話す速さは少しゆっくりにしてほしい"
    combined = f"{gap}、{rate}。"
    modes = {item.mode for span in extract_guidance_spans(combined) for item in span.items}
    assert modes == {"brief_pause", "slower_speech"}
    assert can_ground_guidance(InteractionGuidance(scene="consultation", mode="brief_pause"), (gap, rate))
    assert not can_ground_guidance(InteractionGuidance(scene="consultation", mode="no_extra_pause"), (gap, rate))
    assert not extract_rule_spans(combined)

    separate = "学習では文間を短く残して、説明も短めにしてほしい。"
    assert [item.mode for span in extract_guidance_spans(separate) for item in span.items] == ["brief_pause"]
    assert [(rule.axis, rule.level) for span in extract_rule_spans(separate) for rule in span.rules] == [
        ("detail", "less"),
    ]
    no_gap = "相談ではこれから文と文の間を詰めてほしい。"
    assert [item.mode for span in extract_guidance_spans(no_gap) for item in span.items] == ["no_extra_pause"]
    assert not extract_guidance_spans("相談では文と文の間を短めに空けてほしくない。")


@pytest.mark.parametrize(("phrase", "mode", "milliseconds"), [
    ("少し空けて", "brief_pause", 180),
    ("ほんの少し置いて", "brief_pause", 180),
    ("長めに空けて", "unhurried", 360),
])
def test_common_direct_durations_select_the_corresponding_spoken_gap(store, phrase, mode, milliseconds):
    request = f"相談では文と文の間を{phrase}話してほしい。"
    assert [item.mode for span in extract_guidance_spans(request) for item in span.items] == [mode]
    assert dialogue(store, request).speech_gap_ms == milliseconds


def test_future_scoped_requests_do_not_apply_before_approval_or_block_a_one_turn_override(store):
    pending = (
        "今後の技術説明では、文と文の間を長めに空けてほしい。"
        "これからの技術説明ではゆっくり話してほしい。"
        "今後の技術説明では身振りを控えめにしてほしい。"
    )
    before = dialogue(store, pending)
    assert (before.speech_gap_ms, before.speech_speed_percent, before.speech_speed_source) == (0, 100, None)
    assert resolve_policy_from_snapshot((), "development", pending).sources["motion"] == "default"
    assert {item.mode for span in extract_guidance_spans(pending) for item in span.items} == {
        "unhurried", "slower_speech",
    }

    contrast = dialogue(store, "これからの相談ではゆっくり話してほしい、今回は速く話して。")
    assert (contrast.speech_speed_percent, contrast.speech_speed_source) == (108, "current")
    topic_not_policy = dialogue(store, "これからの予定をゆっくり話して。")
    assert (topic_not_policy.speech_speed_percent, topic_not_policy.speech_speed_source) == (92, "current")


@pytest.mark.parametrize("header", ["相談：", "技術相談 : ", "学習："])
def test_scene_header_preserves_one_turn_feedback_without_a_durable_proposal(store, header):
    for request, voice, motion in (
        ("今日は少し速く話してください。", (0, 108), "normal"),
        ("今回は文と文の間を長めに空けてほしい。", (360, 100), "normal"),
        ("今回は身振りを控えめにしてほしい。", (0, 100), "less"),
    ):
        message = header + request
        turn = ExperienceTurn(turn_id="a" * 32, message=message, scene=infer_scene(message))
        window = ExperienceWindow(turns=(turn,), approved=())
        assert not asyncio.run(local_proposals(window, ApprovedMemorySnapshot()))
        context = dialogue(store, message)
        assert (context.speech_gap_ms, context.speech_speed_percent) == voice
        policy = resolve_policy_from_snapshot((), turn.scene, message)
        assert policy.motion == motion
        assert policy.sources["motion"] == ("current" if motion == "less" else "default")
        assert store.active() == ()


def test_scene_header_temporary_clause_does_not_hide_separate_future_feedback(store):
    message = "相談：今日は少し速く話してください。今後の相談では身振りを控えめにしてほしい。"
    turn = ExperienceTurn(turn_id="a" * 32, message=message, scene="consultation")
    window = ExperienceWindow(turns=(turn,), approved=())
    proposal, = asyncio.run(local_proposals(window, ApprovedMemorySnapshot()))
    assert proposal.evidence[0].quote == "今後の相談では身振りを控えめにしてほしい"
    assert not proposal.guidance
    assert [(rule.scene, rule.axis, rule.level) for rule in proposal.rules] == [
        ("consultation", "motion", "less"),
    ]
    assert dialogue(store, message).speech_speed_percent == 108
    assert resolve_policy_from_snapshot((), "consultation", message).sources["motion"] == "default"
    assert store.active() == ()


@pytest.mark.parametrize("instruction", ["余計な間を入れず", "余分な間を置かず"])
def test_spoken_extra_pause_request_in_technical_consultation_keeps_its_scope(store, instruction):
    spoken = f"文と文の間に{instruction}、次の文に移ってほしい。"
    future = f"今後の技術相談では、{spoken}"
    assert infer_scene(future) == "development"
    rule = InteractionGuidance(scene="development", mode="no_extra_pause")
    wrong = InteractionGuidance(scene="consultation", mode="no_extra_pause")
    assert tuple(item for span in extract_guidance_spans(future) for item in span.items) == (rule,)
    assert can_ground_guidance(rule, (future,)) and not can_ground_guidance(wrong, (future,))

    turn_id = "a" * 32
    recorded = ExperienceTurn(turn_id=turn_id, message=future, scene="development")
    window = ExperienceWindow(turns=(recorded,), approved=())
    draft = ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", rules=(), guidance=(rule,),
        evidence=(EvidenceReference(turn_id=turn_id, quote=future),), target_id=None,
        summary="技術相談では文と文の間に余計な間を足さない",
    )
    candidate, = merge_model_proposals((), (draft, draft.model_copy(update={"guidance": (wrong,)})), window)
    assert candidate.guidance == (rule,) and candidate.source == "model"

    usual = "普段は文と文の間を空けて話してほしい。"
    store.create(usual, facet="preference", adaptation=approved(usual, "general", "unhurried"))
    assert dialogue(store, future).speech_gap_ms == 360  # Not applied before approval.
    assert dialogue(store, f"技術相談：今回は、{spoken}").speech_gap_ms == 0
    store.create(future, facet="preference", adaptation=approved(future, "development", "no_extra_pause"))
    assert dialogue(store, "技術相談：コードの更新を整理して。").speech_gap_ms == 0
    assert dialogue(store, "相談：仕事を変えるべきか迷う。").speech_gap_ms == 360

    filler = f"今後の技術相談では撮影の手順を話して、シャッターの間に{instruction}写真を撮ってほしい。"
    assert not extract_guidance_spans(filler) and not can_ground_guidance(rule, (filler,))


def test_presentation_feedback_is_scoped_and_never_treats_excess_as_a_request_to_increase():
    assert infer_scene("技術説明では設計の結論を伝えて") == "development"
    assert not extract_rule_spans("技術説明では先ほどの仕草が大きすぎた。")
    assert not extract_rule_spans("技術説明ではエラーの頻度を減らしてほしい。")
    changed = extract_rule_spans("技術説明では仕草が大きすぎたので、今後は控えめにしてほしい。")
    assert [(rule.scene, rule.axis, rule.level) for span in changed for rule in span.rules] == [
        ("development", "motion", "less"),
    ]
    assert not extract_rule_spans("勉強では具体例から説明してほしい。")  # Order isn't verbosity.
    focus = resolve_policy_from_snapshot((), "consultation", "相談：今回は目線を落ち着かせて。")
    assert (focus.gaze, focus.sources["gaze"]) == ("less", "current")


def test_current_compare_and_critique_are_not_steered_by_an_old_listening_preference(store):
    old = "相談ではまず話を聞いてほしい。"
    row, _ = store.create(old, facet="preference", adaptation=approved(old, "consultation", "listen_first"))
    context = dialogue(store, "相談：次にどうしようか迷っている。")
    assert context.acting_preferences and "まず話の要点" in context.acting_preferences
    assert context.history_dependencies == ((row.id, row.revision, row.content_hash),)
    for request in ("この二つの案を比較して。", "私の案の欠点を教えて。"):
        later = dialogue(store, "相談：" + request)
        assert not later.acting_preferences and not later.history_dependencies
