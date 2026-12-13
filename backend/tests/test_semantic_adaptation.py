from __future__ import annotations

import asyncio
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest

from app.adaptive_contract import AdaptiveRule, ApprovedAdaptation, InteractionGuidance
from app.automatic_preferences import ExplicitPreference, save_explicit_preferences
from app.behavior_learning import BehaviorTarget
from app.behavior_reflection import BehaviorAction, BehaviorCapture
from app.context_builder import build_context
from app.conversation import DialogueContext, MemoryDependency
from app.experience_evidence import PresentationReport
from app.experience_reflection import ExperienceReflection
from app.persistent_memory import PersistentMemoryStore
from app.reflection_budget import ReflectionBudget
from app.semantic_adaptation import (
    AdaptationDraft,
    AdaptationInference,
    AdaptationVerification,
    AdaptationWindow,
    DeliveredBehavior,
    DeliveredStep,
    adaptation_verification_needed,
    validate_adaptation,
)
from app.semantic_adaptation_learning import SemanticAdaptationLearning

_OLD = "1" * 32
_COMMITTED = "2" * 32
_SESSION = "semantic-adaptation-testing"
_DIRECT = "これから、勉強のときは、説明の第一声に暮らしの話があると頭に入るから、そんなふうにしてほしい。"
_MIXED = "さっきの説明、身近な買い物から入ってくれたのがすごくよかった。でも、ことばを追うのに少し速かったかも。"


def _draft(action: str, quote: str, **extras) -> AdaptationDraft:
    attributes = {key: None for key in (
        "rule", "guidance", "previous_turn_id", "facet", "direction", "strength", "observed_step",
    )}
    return AdaptationDraft.model_validate({
        **attributes, "action": action, "quote": quote, "scope": "ongoing", **extras,
    })


def _context(store: PersistentMemoryStore, message: str):
    return build_context(DialogueContext(()), message, "balanced", adapt=True,
                         guidance_memories=store.active(include_behavior=True))


def _previous(
    service: ExperienceReflection, message: str, *, session: str = _SESSION, explicit_external: bool = True,
    prior_external: bool = True, ack: bool = True, completed: bool = True, rate: int = 100,
    policy: MemoryDependency | None = None, reply: str = "たとえば、小さな買い物を思い浮かべてみましょう。",
) -> BehaviorCapture | None:
    service.behavior.set_automatic(session, True)
    generation = service.capture_generation(session)
    service.record(
        session, _OLD, "勉強に付き合ってください。", "learning", generation=generation,
        assistant_reply=reply, selected_speed_percent=rate,
        allow_review=False, allow_semantic_behavior=prior_external,
        applied_policy_versions=(policy,) if policy else (),
    )
    if ack:
        service.report_presentation(session, _OLD, PresentationReport(
            displayed=True, speech="started", segment=0, rate_percent=round(.96 * rate),
        ))
        if completed:
            service.report_presentation(session, _OLD, PresentationReport(speech="completed", segment=0))
    service.record(
        session, _COMMITTED, message, "learning", generation=generation,
        allow_review=False, allow_semantic_behavior=explicit_external,
    )
    return service.behavior.take_semantic_capture(session, _COMMITTED)


def _mixed_drafts() -> tuple[AdaptationDraft, ...]:
    return (
        _draft("feedback", "身近な買い物から入ってくれたのがすごくよかった", scope="immediate",
               previous_turn_id=_OLD, observed_step=2, facet="explanation", direction="keep", strength="clear"),
        _draft("feedback", "ことばを追うのに少し速かった", scope="immediate",
               previous_turn_id=_OLD, observed_step=1, facet="speech_rate", direction="less", strength="clear"),
    )


def test_feedback_about_the_order_of_an_overview_must_match_the_delivered_step() -> None:
    text = "さっきの話、最初に全体の構造を見渡せたおかげで追いやすかった。"
    window = AdaptationWindow(
        turn_id=_COMMITTED, message=text, explicit=False, experience=True,
        previous=DeliveredBehavior(turn_id=_OLD, scene="development", steps=(
            DeliveredStep(facet="explanation", step=0),
        )),
    )
    proposal = _draft(
        "feedback", text, scope="immediate", previous_turn_id=_OLD, observed_step=0,
        facet="explanation", direction="keep", strength="clear",
    )
    assert validate_adaptation(window, (proposal,)).feedback[0].explanation_step == 0
    assert not validate_adaptation(window, (proposal.model_copy(update={"observed_step": 2}),)).feedback


def test_semantic_opening_feedback_reaches_durable_policy_and_restores_without_raw_reply() -> None:
    prior_reply = "うん、一緒に順番に考えよう。全体を三つに分けると、準備、実行、点検の順番になるよ。"
    owner = "骨組みが頭に入っていたので、あとから項目がいくら増えても迷わなかったよ。"
    proposal = _draft(
        "feedback", owner, scope="immediate", previous_turn_id=_OLD, observed_step=0,
        facet="explanation", direction="keep", strength="clear",
    )
    with closing(PersistentMemoryStore.in_memory()) as store:
        service = ExperienceReflection(store)
        assert _previous(service, owner, reply=prior_reply, ack=False, session="not-delivered-first") is None
        for index, session in enumerate(("overview-owner-first", "overview-owner-second")):
            capture = _previous(service, owner, reply=prior_reply, session=session)
            assert capture is not None
            assert DeliveredStep(facet="explanation", step=0) in capture.previous.steps
            assert prior_reply not in capture.previous.model_dump_json()
            window = AdaptationWindow(
                turn_id=_COMMITTED, message=owner, previous=capture.previous, explicit=False, experience=True,
            )
            assert not validate_adaptation(window, (proposal,), require_verified_feedback=True).feedback
            checked = validate_adaptation(window, (proposal,), verified=(0,), require_verified_feedback=True)
            assert len(checked.feedback) == 1 and not checked.feedback[0].tentative
            assert service.behavior.apply_semantic(capture, checked.feedback, ()) == 1
            assert service.behavior.apply_semantic(capture, checked.feedback, ()) == 0
            assert _context(store, "学習：全体の流れを一緒に考えよう。").approved_opening == (
                "concept_first" if index else None
            )

        assert _context(store, "雑談：夕焼けのことを話そう。").approved_opening is None
        policy, = store.behavior.policies()
        saved = store.get(policy.id)
        assert saved is not None and policy.enabled
        ref = (saved.id, saved.revision, saved.content_hash)
        undo = "いま聞いた型は私の頼んだ調整から外して。これを定番としなくていい。"
        applied = _previous(service, undo, reply=prior_reply, policy=ref, session="applied-overview-to-undo")
        assert applied is not None and applied.previous.rollback_facets == ("explanation",)
        turn = AdaptationWindow(
            turn_id=_COMMITTED, message=undo, previous=applied.previous, explicit=False, experience=True,
        )
        rollback = _draft(
            "rollback", "いま聞いた型は私の頼んだ調整から外して", scope="immediate", previous_turn_id=_OLD,
            facet="explanation", strength="clear", observed_step=0,
        )
        checked_undo = validate_adaptation(turn, (rollback,), verified=(0,), require_verified_feedback=True)
        assert checked_undo.rollback == ("explanation",)
        assert service.behavior.apply_semantic(applied, (), checked_undo.rollback) == 1
        assert _context(store, "学習：全体の流れを一緒に考えよう。").approved_opening is None
        assert service.behavior.apply_semantic(applied, (), checked_undo.rollback) == 0


def test_independent_semantics_resolve_indirect_standing_scope_but_not_known_wrong_scope() -> None:
    text = "初めて習う内容なら、はじめに地図をくれる形が手になじむ。今日は急いでいるから一言だけ。"
    witness = "初めて習う内容なら、はじめに地図をくれる形が手になじむ"
    pick = InteractionGuidance(scene="learning", mode="concept_first")
    window = AdaptationWindow(turn_id=_COMMITTED, message=text, previous=None, explicit=True, experience=False)
    ongoing = _draft("set", witness, guidance=pick)
    temporary = _draft("set", "一言だけ", guidance=pick)
    assert not validate_adaptation(window, (ongoing,), verified=(0,)).preferences
    validated = validate_adaptation(
        window, (ongoing, temporary), verified=(0, 1), require_verified_feedback=True,
    )
    assert [item.item for item in validated.preferences] == [pick]
    narrowed = "勉強のときは最初に全体像を教えて。"
    conflict = _draft("set", narrowed, guidance=InteractionGuidance(scene="general", mode="concept_first"))
    assert not validate_adaptation(
        window.model_copy(update={"message": narrowed}), (conflict,), verified=(0,), require_verified_feedback=True,
    ).preferences


def test_experience_uses_confirmed_action_and_keeps_hedge_from_surrounding_clause() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        service = ExperienceReflection(store)
        for owner in ("observer-synthetic-01", "observer-synthetic-02"):
            receipt = _previous(service, _MIXED, session=owner)
            assert receipt is not None and receipt.previous.turn_id == _OLD
            window = AdaptationWindow(
                turn_id=_COMMITTED, message=_MIXED, previous=receipt.previous, explicit=False, experience=True,
            )
            judged = validate_adaptation(window, _mixed_drafts())
            assert [((r.facet, r.direction), r.tentative) for r in judged.feedback] == [
                (("explanation", "keep"), False), (("speech_rate", "less"), True),
            ]
            assert service.behavior.apply_semantic(receipt, judged.feedback, judged.rollback) == 2
            assert service.behavior.apply_semantic(receipt, judged.feedback, judged.rollback) == 0
        policies = [policy for policy in store.behavior.policies() if policy.enabled]
        assert [(item.target.axis, item.step) for item in policies] == [("explanation", 2)]
        context = _context(store, "学習：割合の仕組みを一緒に考えよう")
        assert context.approved_opening == "example_first"
        assert context.speech_speed_percent == 100
        assert _context(store, "雑談：夕焼けのことを話す。").approved_opening is None


@pytest.mark.parametrize(("message", "quote", "hedge"), [
    ("いま聴いたら、一語ずつのペースに付いていけなかった。", "一語ずつのペースに付いていけなかった", False),
    (
        "前の声では、言葉を聞き終える前に次が来た。でも慣れない用語で私が聞き取れなかっただけかも。",
        "言葉を聞き終える前に次が来た", True,
    ),
    ("前の声では、一語ずつ聞こえる前に次が来たような気もする。", "一語ずつ聞こえる前に次が来た", True),
])
def test_ordinary_voice_comparisons_refer_to_confirmed_pace_without_hardwired_speed_words(
    message: str, quote: str, hedge: bool,
) -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        capture = _previous(ExperienceReflection(store), message)
        assert capture is not None
        window = AdaptationWindow(
            turn_id=_COMMITTED, message=message, previous=capture.previous, explicit=False, experience=True,
        )
        candidate = _draft(
            "feedback", quote, scope="immediate", previous_turn_id=_OLD, observed_step=1,
            facet="speech_rate", direction="less", strength="clear",
        )
        (feedback,) = validate_adaptation(window, (candidate,)).feedback
        assert feedback.tentative is hedge


@pytest.mark.parametrize(("options", "expected"), [
    ({"prior_external": False}, None),
    ({"explicit_external": False}, None),
    ({"ack": False}, None),
    ({"completed": False}, {"explanation"}),
])
def test_behavior_wire_never_invents_delivery_or_recovers_an_unconsented_receipt(options, expected) -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        capture = _previous(ExperienceReflection(store), _MIXED, **options)
        if expected is None:
            assert capture is None
        else:
            assert capture is not None and {row.facet for row in capture.previous.steps} == expected
            window = AdaptationWindow(
                turn_id=_COMMITTED, message=_MIXED, previous=capture.previous, explicit=False, experience=True,
            )
            result = validate_adaptation(window, _mixed_drafts())
            assert {row.facet for row in result.feedback} == expected


def test_external_withdrawal_invalidates_prior_receipt_even_when_owner_reenables_before_next_turn() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        service = ExperienceReflection(store)
        service.behavior.set_automatic(_SESSION, True)
        generation = service.capture_generation(_SESSION)
        service.record(
            _SESSION, _OLD, "勉強に付き合ってください。", "learning", generation=generation,
            assistant_reply="たとえば、小さな買い物を想像してください。", selected_speed_percent=100,
            allow_review=False, allow_semantic_behavior=True,
        )
        service.report_presentation(_SESSION, _OLD, PresentationReport(
            displayed=True, speech="started", segment=0, rate_percent=96,
        ))
        service.report_presentation(_SESSION, _OLD, PresentationReport(speech="completed", segment=0))
        service.pause_semantic_behavior(_SESSION)
        service.record(
            _SESSION, _COMMITTED, "さっきの話速はちょっと速すぎた。", "learning", generation=generation,
            allow_review=False, allow_semantic_behavior=True,
        )
        assert service.behavior.take_semantic_capture(_SESSION, _COMMITTED) is None
        row, = store.behavior.evidence()
        assert row.target.axis == "speech_rate" and row.direction == "less"


def test_direct_semantics_require_a_second_check_scope_matches_and_never_apply_oneoff() -> None:
    second = "相談するときは、文と文の間に小さく息継ぎがあるほうが、道筋を追えるんだ。"
    oneoff = "今日だけは速い声で読んでもらえると助かる。"
    window = AdaptationWindow(
        turn_id=_COMMITTED, message=_DIRECT + second + oneoff, previous=None, explicit=True, experience=False,
    )
    items = (
        _draft("set", _DIRECT, guidance=InteractionGuidance(scene="learning", mode="example_first")),
        _draft("set", second, guidance=InteractionGuidance(scene="consultation", mode="brief_pause")),
        _draft("set", oneoff, guidance=InteractionGuidance(scene="general", mode="faster_speech")),
        _draft("set", _DIRECT, guidance=InteractionGuidance(scene="general", mode="concept_first")),
    )
    assert not validate_adaptation(window, items).preferences
    assert not validate_adaptation(window, items, verified=(0, 7)).preferences
    checked = validate_adaptation(window, items, verified=(0, 1, 2, 3))
    assert len(checked.preferences) == 2
    with closing(PersistentMemoryStore.in_memory()) as store:
        assert save_explicit_preferences(store, checked.preferences, window.turn_id)
        learning = _context(store, "学習：この仕組みを教えてください。")
        consultation = _context(store, "相談：どれを選べばいいか考えよう。")
        assert "身近な具体例から" in learning.acting_preferences
        assert consultation.speech_gap_ms == 180
        assert learning.speech_speed_percent == consultation.speech_speed_percent == 100


def test_limited_and_ongoing_contexts_are_not_blended_by_semantic_preferences() -> None:
    technical = "コードが思いどおりにならないときは、全体の仕掛けを先に聞けるのがいいな。"
    study = "授業の話なら、聞き慣れたたとえを最初に一つ置いてくれると頭に入る。"
    today = "今日の相談は大事なところをゆっくり読んでほしい。"
    future = "いつもの相談なら、早口じゃなくゆっくり話してくれるほうが落ち着く。"
    window = AdaptationWindow(
        turn_id=_COMMITTED, message=technical+study+today+future, previous=None, explicit=True, experience=False,
    )
    items = (
        _draft("set", technical, guidance=InteractionGuidance(scene="development", mode="concept_first")),
        _draft("set", study, guidance=InteractionGuidance(scene="learning", mode="example_first")),
        _draft("set", today, guidance=InteractionGuidance(scene="consultation", mode="faster_speech")),
        _draft("set", future, guidance=InteractionGuidance(scene="consultation", mode="slower_speech")),
        _draft("set", technical, guidance=InteractionGuidance(scene="general", mode="example_first")),
    )
    checked = validate_adaptation(window, items, verified=(0, 1, 2, 3, 4))
    assert [item.item for item in checked.preferences] == [
        items[0].guidance, items[1].guidance, items[3].guidance,
    ]


def test_informal_mixed_request_keeps_recurrences_but_not_todays_exception() -> None:
    temporary = "今日は開発の話だから説明を短くして"
    learning = "教わるときは身の回りの場面から聞けると頭に残る"
    consultation = "悩みごとの相談では文の後に一呼吸あると気持ちを戻せる"
    window = AdaptationWindow(
        turn_id=_COMMITTED, message=f"{temporary}、ただ{learning}し、{consultation}。",
        previous=None, explicit=True, experience=False,
    )
    drafts = (
        _draft("set", temporary, guidance=InteractionGuidance(scene="development", mode="concept_first")),
        _draft("set", learning, guidance=InteractionGuidance(scene="learning", mode="example_first")),
        _draft("set", consultation, guidance=InteractionGuidance(scene="consultation", mode="brief_pause")),
        _draft("set", consultation, guidance=InteractionGuidance(scene="general", mode="brief_pause")),
    )
    checked = validate_adaptation(window, drafts, verified=(0, 1, 2, 3), require_verified_feedback=True)
    assert [row.item for row in checked.preferences] == [drafts[1].guidance, drafts[2].guidance]


def test_mixed_recent_and_old_deliveries_are_not_combined_into_one_vote() -> None:
    old = "前回は声が聞こえにくかったという話じゃなく"
    recent = "さっき聴いたほうは言葉が次々と来て、少し追いづらかった"
    window = AdaptationWindow(
        turn_id=_COMMITTED, message=f"{old}、{recent}。", explicit=False, experience=True,
        previous=DeliveredBehavior(turn_id=_OLD, scene="learning", steps=(
            DeliveredStep(facet="speech_rate", step=1),
        )),
    )
    actual = _draft(
        "feedback", recent, scope="immediate", previous_turn_id=_OLD, observed_step=1,
        facet="speech_rate", direction="less", strength="clear",
    )
    unrelated = actual.model_copy(update={"quote": old})
    result = validate_adaptation(
        window, (actual, unrelated), verified=(0, 1), tentative=(0,), require_verified_feedback=True,
    )
    assert len(result.feedback) == 1 and result.feedback[0].quote == recent and result.feedback[0].tentative


def test_explicit_scope_can_span_quoted_old_preference_and_unquoted_actual_correction() -> None:
    past = "学習するときの「まず定義」はちょっと違った。"
    actual = "これから、身の回りの話を先に持ってきてくれると助かる。"
    window = AdaptationWindow(
        turn_id=_COMMITTED, message=past+actual, previous=None, explicit=True, experience=False,
    )
    real = InteractionGuidance(scene="learning", mode="example_first")
    old = InteractionGuidance(scene="learning", mode="concept_first")
    for quote in (actual, past+actual):
        checked = validate_adaptation(window, (_draft("set", quote, guidance=real),), verified=(0,))
        assert len(checked.preferences) == 1 and checked.preferences[0].item == real
    assert not validate_adaptation(window, (_draft("set", past, guidance=old),), verified=(0,)).preferences
    dishonest = AdaptationWindow(
        turn_id=_COMMITTED, message="友達は「今後の学習はたとえからがいい」と言っていた。",
        previous=None, explicit=True, experience=False,
    )
    assert not validate_adaptation(
        dishonest, (_draft("set", "今後の学習はたとえからがいい", guidance=real),), verified=(0,),
    ).preferences


def test_natural_retirement_uses_old_quoted_setting_without_undoing_another_scene() -> None:
    prior = "悩みの相談をするときの「最後まで聞き役」というのはそういう意味じゃなかった。"
    current = "相談では聞き役と固定しないで、普通の返し方に戻そう。"
    learning = "コードを一緒に直してる間は、先に全体の原理を挙げてくれると理解できる。"
    fixed = InteractionGuidance(scene="consultation", mode="listen_first")
    development = InteractionGuidance(scene="development", mode="compare_options")
    window = AdaptationWindow(
        turn_id=_COMMITTED, message=prior+current+learning, previous=None, explicit=True, experience=False,
    )
    candidate = _draft("retire", prior+current, guidance=fixed)
    setting = _draft("set", learning, guidance=InteractionGuidance(scene="development", mode="concept_first"))
    checked = validate_adaptation(window, (candidate, setting), verified=(0, 1))
    assert checked.preferences[0].item == fixed and checked.preferences[0].retire
    assert checked.preferences[1].item == setting.guidance
    with closing(PersistentMemoryStore.in_memory()) as store:
        assert save_explicit_preferences(store, (
            ExplicitPreference(fixed, "相談では意見を言い切るまで待ってほしい。"),
            ExplicitPreference(development, "開発は最初に選択肢の比較があると助かる。"),
        ), _OLD)
        assert save_explicit_preferences(store, checked.preferences[:1], _COMMITTED)
        active_modes = {mode for row in store.active() if row.adaptation for mode in row.adaptation.guidance}
        assert active_modes == {development}


@pytest.mark.parametrize("control", ["conversation", "disable", "delete", "edit"])
def test_owner_policy_changes_atomically_supersede_scoped_inference_and_old_receipts(control):
    with closing(PersistentMemoryStore.in_memory()) as store:
        service = ExperienceReflection(store)
        for session in ("speed-alpha", "speed-bravo"):
            assert _previous(service, "今の話速はちょっと速すぎた。", session=session, prior_external=False) is None
        for session in ("opening-alpha", "opening-bravo"):
            capture = _previous(service, _MIXED, session=session)
            assert capture is not None
            window = AdaptationWindow(
                turn_id=_COMMITTED, message=_MIXED, previous=capture.previous, explicit=False, experience=True,
            )
            checked = validate_adaptation(window, _mixed_drafts(), verified=(0,), require_verified_feedback=True)
            assert service.behavior.apply_semantic(capture, checked.feedback, ()) == 1
        slower = BehaviorTarget(scene="learning", axis="speech_rate")
        opening = BehaviorTarget(scene="learning", axis="explanation")
        neighboring = BehaviorTarget(scene="consultation", axis="speech_rate")
        nearby_epochs = (store.behavior.epoch(opening), store.behavior.epoch(neighboring))
        initial = _context(store, "学習：準備の流れを一緒に考えよう。")
        assert initial.speech_speed_percent == 92 and initial.approved_opening == "example_first"

        # A model is interpreting a real delivery from before the owner's intervention.
        reaction = "一語ずつ拾える、あの速さなら耳だけでも道筋が分かったよ。"
        deferred = _previous(service, reaction, session="before-explicit-setting", rate=92)
        assert deferred is not None
        window = AdaptationWindow(
            turn_id=_COMMITTED, message=reaction, previous=deferred.previous, explicit=False, experience=True,
        )
        checked = validate_adaptation(window, (
            _draft("feedback", reaction, scope="immediate", previous_turn_id=_OLD, facet="speech_rate",
                   observed_step=0, direction="keep", strength="clear"),
        ), verified=(0,), require_verified_feedback=True)
        assert len(checked.feedback) == 1
        # Another acknowledged delivery is still waiting for its first user feedback.
        late_session = "no-feedback-until-after-the-edit"
        service.behavior.set_automatic(late_session, True)
        late_generation = service.capture_generation(late_session)
        service.record(
            late_session, _OLD, "勉強の続きを教えて。", "learning", generation=late_generation,
            assistant_reply="たとえば、小さな買い物を思い浮かべてみましょう。", selected_speed_percent=92,
            allow_review=False, allow_semantic_behavior=True,
        )
        service.report_presentation(late_session, _OLD, PresentationReport(
            displayed=True, speech="started", segment=0, rate_percent=88,
        ))
        service.report_presentation(late_session, _OLD, PresentationReport(speech="completed", segment=0))

        request = "学びのときの読み上げは、少し前のめりなぐらいが耳になじむ。"
        faster = InteractionGuidance(scene="learning", mode="faster_speech")
        if control == "conversation":
            preference_window = AdaptationWindow(
                turn_id=_COMMITTED, message=request, previous=None, explicit=True, experience=False,
            )
            change = validate_adaptation(preference_window, (_draft("set", request, guidance=faster),),
                                         verified=(0,), require_verified_feedback=True)
            assert save_explicit_preferences(store, change.preferences, _COMMITTED, preserve_manual=True)
            owner, = tuple(row for row in store.active() if row.automatic_evidence is not None)
        else:
            owner, created = store.create(request, facet="preference", adaptation=ApprovedAdaptation(
                origin="rules", content_hash=sha256(request.encode()).hexdigest(), evidence=request,
                rules=(), guidance=(faster,),
            ))
            assert created
        faster_context = _context(store, "学習：準備の流れを一緒に考えよう。")
        assert faster_context.speech_speed_percent == 108 and faster_context.approved_opening == "example_first"
        retired, = tuple(row for row in store.behavior.policies() if row.target == slower)
        assert not retired.eligible and not retired.enabled

        # Neither removal of the covering direct rule nor retries can revive the old B policy.
        if control == "conversation":
            assert save_explicit_preferences(store, (ExplicitPreference(faster, "もう速さは既定で。", True),), _OLD)
        elif control == "disable":
            assert store.set_enabled(owner.id, False, expected_revision=owner.revision)
        elif control == "delete":
            assert store.delete(owner.id, expected_revision=owner.revision)
        else:
            assert store.update(owner.id, "説明のときの音声の希望はなくなりました。", expected_revision=owner.revision)
        assert service.behavior.apply_semantic(deferred, checked.feedback, ()) == 0
        service.record(
            late_session, _COMMITTED, "さっきの話速はちょうどよかった。", "learning", generation=late_generation,
            allow_review=False, allow_semantic_behavior=True,
        )
        late = service.behavior.take_semantic_capture(late_session, _COMMITTED)
        assert late is not None and late.previous.steps == (DeliveredStep(facet="explanation", step=2),)
        assert store.behavior.evidence(after=slower) == ()
        assert any(row.target == slower for row in store.behavior.evidence())
        restored = _context(store, "学習：準備の流れを一緒に考えよう。")
        assert restored.speech_speed_percent == 100 and restored.approved_opening == "example_first"
        assert (store.behavior.epoch(opening), store.behavior.epoch(neighboring)) == nearby_epochs


def test_verified_rollback_requires_actual_matching_automatic_policy_and_is_stale_after_discard() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        service = ExperienceReflection(store)
        # Two independently reviewed complete sessions generate a real previous automatic policy.
        for session in ("seeded-learning-alpha", "seeded-learning-bravo"):
            assert _previous(service, "今の話速はちょっと速すぎた。", session=session, prior_external=False) is None
        policy, = store.behavior.policies()
        row = store.get(policy.id)
        assert row is not None and policy.enabled
        ref = (row.id, row.revision, row.content_hash)

        message = "さっきの話速。やっぱり話すテンポは前の方がよかったので戻して。"
        no_application = _previous(service, message, rate=92, session="still-renders-the-same")
        assert no_application is not None and not no_application.previous.rollback_facets
        capture = _previous(service, message, rate=92, policy=ref, session="rollback-with-owner")
        assert capture is not None and capture.previous.rollback_facets == ("speech_rate",)
        window = AdaptationWindow(
            turn_id=_COMMITTED, message=message, previous=capture.previous, explicit=False, experience=True,
        )
        draft = _draft("rollback", "やっぱり話すテンポは前の方がよかったので戻して", scope="immediate",
                       previous_turn_id=_OLD, observed_step=0, facet="speech_rate", strength="clear")
        assert not validate_adaptation(window, (draft,)).rollback
        checked = validate_adaptation(window, (draft,), verified=(0,))
        assert checked.rollback == ("speech_rate",)
        service.behavior.interrupt(capture.session_id)
        assert service.behavior.apply_semantic(capture, checked.feedback, checked.rollback) == 0
        fresh = _previous(service, message, rate=92, policy=ref, session="rollback-fresh-proof")
        assert fresh is not None
        assert service.behavior.apply_semantic(fresh, checked.feedback, checked.rollback) == 1
        assert _context(store, "学習：この仕組みを教えてください。").speech_speed_percent == 100
        assert service.behavior.apply_semantic(fresh, checked.feedback, checked.rollback) == 0


@pytest.mark.parametrize("quoted_mark", [True, False])
def test_polite_rollback_request_can_be_reviewed_without_punctuation_depending_on_quote(quoted_mark):
    request = "前の小さな身振りに戻してもらえませんか？"
    window = AdaptationWindow(
        turn_id=_COMMITTED, message=request, explicit=False, experience=True,
        previous=DeliveredBehavior(
            turn_id=_OLD, scene="consultation", steps=(DeliveredStep(facet="motion", step=2),),
            rollback_facets=("motion",),
        ),
    )
    draft = _draft(
        "rollback", request if quoted_mark else request[:-1], scope="immediate", previous_turn_id=_OLD,
        facet="motion", observed_step=2, strength="clear",
    )
    assert adaptation_verification_needed(window, (draft,))
    assert validate_adaptation(window, (draft,), require_verified_feedback=True).rollback == ()
    assert validate_adaptation(window, (draft,), verified=(0,), require_verified_feedback=True).rollback == ("motion",)
    assert not adaptation_verification_needed(window, (draft.model_copy(update={"observed_step": 1}),))

    # A genuine question does not obtain action authority from its punctuation.
    question = "身振りを小さくすると、話の意味が伝わりにくくなりますか？"
    inquiry = window.model_copy(update={"message": question})
    inquiry_draft = draft.model_copy(update={"quote": question if quoted_mark else question[:-1]})
    assert not validate_adaptation(inquiry, (inquiry_draft,), require_verified_feedback=True).rollback
    hypothetical = "もし前の小さな身振りだったら、画面ではどんなふうに見えますか？"
    conditional = window.model_copy(update={"message": hypothetical})
    assert not adaptation_verification_needed(
        conditional,
        (draft.model_copy(update={"quote": hypothetical if quoted_mark else hypothetical[:-1]}),),
    )
    # Omitting the mark does not turn standing-preference or evaluation questions into writes.
    assert not adaptation_verification_needed(window, (
        draft.model_copy(update={"action": "feedback", "direction": "less"}),
    ))
    setting = "相談中は小さく動くのがいいですか？"
    assert not adaptation_verification_needed(window.model_copy(update={
        "message": setting, "explicit": True, "experience": False, "previous": None,
    }), (
        _draft("set", setting if quoted_mark else setting[:-1],
               guidance=InteractionGuidance(scene="consultation", mode="listen_first")),
    ))


class _Extractor:
    model = "gpt-6-luna"

    def __init__(self, hold: bool) -> None:
        self.waiting = asyncio.Event()
        self.finish = asyncio.Event()
        if not hold:
            self.finish.set()
        self.inferring: list[AdaptationWindow] = []
        self.verifying: list[AdaptationWindow] = []

    async def infer(self, window: AdaptationWindow) -> AdaptationInference:
        self.inferring.append(window)
        self.waiting.set()
        try:
            await self.finish.wait()
        except asyncio.CancelledError:
            await self.finish.wait()
        return AdaptationInference(drafts=(
            _draft("set", window.message, guidance=InteractionGuidance(scene="learning", mode="example_first")),
        ))

    async def verify(self, window: AdaptationWindow, drafts) -> AdaptationVerification:
        self.verifying.append(window)
        return AdaptationVerification(accepted=(0,))


def test_natural_preference_and_unrelated_chatter_use_the_semantic_entrypoint(tmp_path: Path) -> None:
    async def run() -> None:
        db = tmp_path / "synthetic-schedule-hints.sqlite3"
        choice = "難しいことをほどく時には、入口を知らない単語より日常の光景にしてもらえます？"
        unrelated = "普段は手製の冊子を組み立ててる。"
        temporary = "今日この箇所だけ、日常の光景から始めてくれます？"

        class Reviewer:
            model = "gpt-6-luna"
            saw: list[str] = []
            reviewed: list[str] = []

            async def infer(self, window: AdaptationWindow) -> AdaptationInference:
                self.saw.append(window.message)
                return AdaptationInference(drafts=() if window.message == unrelated else (
                    _draft("set", window.message, guidance=InteractionGuidance(
                        scene="learning", mode="example_first" if window.message == choice else "concept_first",
                    )),
                ))

            async def verify(self, window: AdaptationWindow, drafts) -> AdaptationVerification:
                assert drafts and drafts[0].quote == window.message
                self.reviewed.append(window.message)
                return AdaptationVerification(accepted=(0,) if window.message == choice else ())

        with closing(PersistentMemoryStore(db)) as store, closing(
            ReflectionBudget(db, "gpt-6-luna", max_calls=6, max_usd=1, min_interval_seconds=0),
        ) as budget:
            model = Reviewer()
            service = SemanticAdaptationLearning(
                store, ExperienceReflection(store).behavior, model, budget,
                asyncio.Lock(), asyncio.Lock(), debounce=0,
            )
            try:
                # Unrelated turns may cost one interpretation, never an
                # independent verification call unless a real draft exists.
                for idx, message in enumerate((choice, unrelated, temporary)):
                    service.record(_SESSION, f"{idx:032x}", message, explicit=True, experience=False)
                async with asyncio.timeout(3):
                    while len(model.reviewed) < 2 or service.status(_SESSION)["status"] != "no_candidates":
                        await asyncio.sleep(.01)
                assert model.saw == [choice, unrelated, temporary]
                assert model.reviewed == [choice, temporary]
                memory, = store.active()
                assert memory.automatic_evidence is not None
                assert memory.automatic_evidence.signals[0].quote == choice
                applied = _context(store, "学習：割合の仕組みを説明して。")
                assert "身近な具体例" in (applied.acting_preferences or "")
                assert applied.guidance_dependencies
            finally:
                await service.aclose()
    asyncio.run(run())


@pytest.mark.parametrize("pause", [None, "owner_optout", "grant_changed", "edit", "unrelated_edit", "budget"])
def test_semantic_adaptation_uses_one_shared_budget_and_no_foreground_lock(tmp_path: Path, pause: str | None) -> None:
    async def run() -> None:
        db = tmp_path / "synthetic-adaptation.sqlite3"
        store = PersistentMemoryStore(db)
        budget = ReflectionBudget(db, "gpt-6-luna", max_calls=1 if pause == "budget" else 2,
                                  max_usd=1, min_interval_seconds=0)
        lock = asyncio.Lock()
        model = _Extractor(hold=pause in {"owner_optout", "grant_changed", "edit", "unrelated_edit"})
        authorized = True
        service = SemanticAdaptationLearning(
            store, ExperienceReflection(store).behavior, model, budget, lock, asyncio.Lock(), debounce=0,
        )
        try:
            service.record(_SESSION, _OLD, _DIRECT, explicit=False, experience=False)
            service.record(_SESSION, _OLD, "これは秘密のパスワードです。", explicit=True, experience=True)
            assert service.status(_SESSION)["status"] == "idle"
            service.record(
                _SESSION, _COMMITTED, _DIRECT, explicit=True, experience=False, authorized=lambda: authorized,
            )
            if pause != "budget":
                await asyncio.wait_for(model.waiting.wait(), 2)
                assert model.inferring[0].previous is None
            assert not lock.locked()
            if pause == "owner_optout":
                service.revoke(_SESSION)
            elif pause == "grant_changed":
                authorized = False
            elif pause in {"edit", "unrelated_edit"}:
                manual = "勉強では結論から説明するのが好みです。"
                store.create(manual, facet="preference", adaptation=ApprovedAdaptation(
                    origin="rules", content_hash=sha256(manual.encode()).hexdigest(), evidence=manual, rules=(),
                    guidance=(InteractionGuidance(
                        scene="learning", mode="concept_first" if pause == "edit" else "faster_speech",
                    ),),
                ))
            model.finish.set()
            async with asyncio.timeout(2):
                while service.status(_SESSION)["status"] in {"queued", "reading", "verifying"}:
                    await asyncio.sleep(.01)
            assert service.status(_SESSION)["status"] == (
                "idle" if pause == "owner_optout" else "stale" if pause in {"edit", "grant_changed"}
                else "daily_budget" if pause == "budget" else "saved"
            )
            assert bool(model.inferring) == (pause != "budget")
            assert bool(model.verifying) == (pause not in {"owner_optout", "grant_changed", "budget"})
            automatic = tuple(row for row in store.active() if row.automatic_evidence is not None)
            assert len(automatic) == int(pause in {None, "unrelated_edit"})
        finally:
            model.finish.set()
            await service.aclose()
            budget.close()
            store.close()
    asyncio.run(run())


def test_verified_weak_delivery_is_not_preempted_by_an_early_lexical_vote(tmp_path) -> None:
    message = "さっきの話速はちょっと速すぎた。"

    class Reviewer:
        model = "gpt-6-luna"

        async def infer(self, window):
            assert window.previous is not None
            return AdaptationInference(drafts=(_draft(
                "feedback", message, scope="immediate", previous_turn_id=_OLD, facet="speech_rate",
                observed_step=1, direction="less", strength="clear",
            ),))

        async def verify(self, window, drafts):
            assert len(drafts) == 1 and window.previous is not None
            return AdaptationVerification(accepted=(0,), tentative=(0,))

    async def run() -> None:
        db = tmp_path / "synthetic-weak-delivery.sqlite3"
        with closing(PersistentMemoryStore(db)) as store, closing(ReflectionBudget(
            db, "gpt-6-luna", max_calls=4, max_usd=1, min_interval_seconds=0,
        )) as budget:
            experiences = ExperienceReflection(store)
            service = SemanticAdaptationLearning(
                store, experiences.behavior, Reviewer(), budget, asyncio.Lock(), asyncio.Lock(), debounce=0,
            )
            try:
                for index, session in enumerate(("weak-speech-first", "weak-speech-second")):
                    receipt = _previous(experiences, message, session=session)
                    assert receipt is not None and receipt.feedback_hint
                    # Same receipt would be a clear vote locally, but external verification controls this facet.
                    assert len(store.behavior.evidence()) == index
                    service.record(session, _COMMITTED, message, explicit=False, experience=True, capture=receipt)
                    async with asyncio.timeout(2):
                        while service.status(session)["status"] in {"queued", "reading", "verifying"}:
                            await asyncio.sleep(.01)
                    assert service.status(session)["status"] == "saved"
                assert [row.strength for row in store.behavior.evidence()] == ["tentative", "tentative"]
                assert not store.behavior.policies()
                assert _context(store, "学習：この仕組みを教えてください。").speech_speed_percent == 100
            finally:
                await service.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("delete_during", ["queue", "inference"])
def test_deleted_owner_policy_prunes_only_its_delivered_facet_before_next_model_call(
    tmp_path: Path, delete_during: str,
) -> None:
    class Reviewer:
        model = "gpt-6-luna"

        def __init__(self) -> None:
            self.inferred: list[AdaptationWindow] = []
            self.reviewed: list[AdaptationWindow] = []
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def infer(self, window: AdaptationWindow) -> AdaptationInference:
            self.inferred.append(window)
            self.started.set()
            await self.release.wait()
            return AdaptationInference(drafts=_mixed_drafts())

        async def verify(self, window: AdaptationWindow, drafts) -> AdaptationVerification:
            self.reviewed.append(window)
            return AdaptationVerification(accepted=(0, 1))

    async def exercise() -> None:
        db = tmp_path / "synthetic-receipt-queue.sqlite3"
        with closing(PersistentMemoryStore(db)) as store, closing(ReflectionBudget(
            db, "gpt-6-luna", max_calls=2, max_usd=1, min_interval_seconds=0,
        )) as budget:
            content = "以前は勉強の説明を少し速く読むのが好みでした。"
            preference, _ = store.create(content, facet="preference", adaptation=ApprovedAdaptation(
                origin="rules", content_hash=sha256(content.encode()).hexdigest(), evidence=content, rules=(),
                guidance=(InteractionGuidance(scene="learning", mode="faster_speech"),),
            ))
            experiences = ExperienceReflection(store)
            capture = _previous(experiences, _MIXED)
            assert capture is not None
            lane = asyncio.Lock()
            await lane.acquire()
            provider = Reviewer()
            service = SemanticAdaptationLearning(
                store, experiences.behavior, provider, budget, asyncio.Lock(), lane, debounce=0,
            )
            try:
                service.record(_SESSION, _COMMITTED, _MIXED, explicit=False, experience=True, capture=capture)
                if delete_during == "inference":
                    lane.release()
                    await asyncio.wait_for(provider.started.wait(), 2)
                assert store.delete(preference.id, expected_revision=preference.revision)
                provider.release.set()
                if lane.locked() and delete_during == "queue":
                    lane.release()
                async with asyncio.timeout(2):
                    while service.status(_SESSION)["status"] in {"queued", "reading", "verifying"}:
                        await asyncio.sleep(.01)
                received, = provider.inferred
                reviewed, = provider.reviewed
                assert received.previous and reviewed.previous
                expected_before = {"explanation", "speech_rate"} if delete_during == "inference" else {"explanation"}
                assert {step.facet for step in received.previous.steps} == expected_before
                assert {step.facet for step in reviewed.previous.steps} == {"explanation"}
                assert [row.target.axis for row in store.behavior.evidence()] == ["explanation"]
                assert service.status(_SESSION)["status"] == "saved"
            finally:
                provider.release.set()
                await service.aclose()
    asyncio.run(exercise())


def test_explicit_preference_write_guard_sees_legacy_roundtrip_from_another_connection(tmp_path: Path) -> None:
    db = tmp_path / "synthetic-preference-stamps.sqlite3"
    with closing(PersistentMemoryStore(db)) as learner, closing(PersistentMemoryStore(db)) as owner:
        original_stamp = learner.behavior.preference_stamp()
        legacy, _ = owner.create("説明は短めが好み。", facet="preference")
        assert owner.delete(legacy.id, expected_revision=legacy.revision)
        blocked, general_motion, consultation_motion = (
            ExplicitPreference(AdaptiveRule(scene=scene, axis=axis, level="more"), quote)
            for scene, axis, quote in (
                ("learning", "detail", "勉強では今より詳しく話して。"),
                ("general", "motion", "普段は身振りを増やして。"),
                ("consultation", "motion", "相談中も身振りを増やして。"),
            )
        )
        notice = save_explicit_preferences(
            learner, (blocked, general_motion, consultation_motion), _COMMITTED, expected=original_stamp,
        )
        assert notice and "一部" in notice
        stored = tuple(row.adaptation.rules[0] for row in learner.active() if row.adaptation)
        # The general legacy detail slot relates to learning detail but not
        # motion. Our own general-motion write doesn't fence the same batch's
        # consultation-motion directive.
        assert set(stored) == {general_motion.item, consultation_motion.item}

        before_clear = learner.behavior.preference_stamp()
        owner.clear()
        # The reset invalidates even targets with no previously visible row.
        save_explicit_preferences(learner, (blocked,), _COMMITTED, expected=before_clear)
        assert not learner.active()


@pytest.mark.parametrize("opposition", [False, True])
def test_tentative_agreement_over_three_deliveries_in_one_session_can_only_move_one_step(opposition):
    with closing(PersistentMemoryStore.in_memory()) as store:
        service = ExperienceReflection(store)
        service.behavior.set_automatic(_SESSION, True)
        generation = service.capture_generation(_SESSION)
        topics = ("月の満ち欠け", "ろうそくの炎", "紙の折り目")
        owner = "耳に残る前に、もう続きにいっちゃった気がする。"
        contrary = "逆に、これくらいじゃないと間が空いてしまう気がする。"
        for index, topic in enumerate(topics):
            delivery_id, feedback_id = f"{index * 2 + 42:032x}", f"{index * 2 + 43:032x}"
            service.record(
                _SESSION, delivery_id, topic + "の成り立ちを知りたい。", "learning", generation=generation,
                assistant_reply=f"{topic}では、まず全体の仕組みを見ていきましょう。",
                selected_speed_percent=100, allow_review=False, allow_semantic_behavior=True,
            )
            service.report_presentation(_SESSION, delivery_id, PresentationReport(
                displayed=True, speech="started", segment=0, rate_percent=96,
            ))
            service.report_presentation(_SESSION, delivery_id, PresentationReport(speech="completed", segment=0))
            is_contrary = opposition and index == 1
            message = contrary if is_contrary else owner
            service.record(
                _SESSION, feedback_id, message, "learning", generation=generation,
                allow_review=False, allow_semantic_behavior=True,
            )
            capture = service.behavior.take_semantic_capture(_SESSION, feedback_id)
            assert capture is not None and capture.previous.turn_id == delivery_id
            window = AdaptationWindow(
                turn_id=feedback_id, message=message, previous=capture.previous, explicit=False, experience=True,
            )
            draft = _draft(
                "feedback", message, scope="immediate", previous_turn_id=delivery_id, facet="speech_rate",
                observed_step=1, direction="more" if is_contrary else "less", strength="tentative",
            )
            assert not validate_adaptation(window, (draft,), semantic_scope=True).feedback
            checked = validate_adaptation(window, (draft,), verified=(0,), tentative=(0,), semantic_scope=True)
            assert service.behavior.apply_semantic(capture, checked.feedback, ()) == 1
            assert service.behavior.apply_semantic(capture, checked.feedback, ()) == 0
            expected = 92 if index == 2 and not opposition else 100
            assert _context(store, "学習：ものの仕組みを教えてください。").speech_speed_percent == expected
        rows = store.behavior.evidence()
        assert len(rows) == 3
        assert len({row.session_key for row in rows}) == 1
        assert len({row.delivery_key for row in rows}) == 3 and all(row.delivery_key for row in rows)
        if not opposition:
            policy, = store.behavior.policies()
            assert policy.step == 0
            evidence, = service.behavior._snapshot(_SESSION)["policies"]
            assert evidence["support_count"] == evidence["tentative_support_count"] == 3
            store.behavior.rollback(policy.id)
            assert _context(store, "学習：ものの仕組みを教えてください。").speech_speed_percent == 100


def test_deleting_unused_weak_evidence_does_not_restore_it_or_consume_other_evidence():
    message = "いま聴いたら、一語ずつのペースに付いていけなかった気がする。"
    with closing(PersistentMemoryStore.in_memory()) as store:
        service = ExperienceReflection(store)
        captured = []
        for session in ("deleted-evidence-first", "deleted-evidence-second"):
            receipt = _previous(service, message, session=session)
            assert receipt is not None
            window = AdaptationWindow(
                turn_id=_COMMITTED, message=message, previous=receipt.previous, explicit=False, experience=True,
            )
            outcome = validate_adaptation(window, (
                _draft("feedback", message, scope="immediate", previous_turn_id=_OLD, facet="speech_rate",
                       observed_step=1, direction="less", strength="tentative"),
            ), verified=(0,), require_verified_feedback=True)
            assert service.behavior.apply_semantic(receipt, outcome.feedback, ()) == 1
            captured.append((receipt, outcome.feedback))
        first, second = store.behavior.evidence()
        assert not store.behavior.policies()
        service.behavior.act(captured[0][0].session_id, BehaviorAction(
            action="delete_evidence", target_id=first.ref.id,
        ))
        assert service.behavior.apply_semantic(*captured[0], ()) == 0
        assert store.behavior.evidence(after=first.target) == (second,)
        assert not store.behavior.policies()
