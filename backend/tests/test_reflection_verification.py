from __future__ import annotations

import pytest

from app.adaptive_contract import AdaptiveRule, InteractionGuidance
from app.experience_evidence import (
    ApprovedMemoryRef,
    EvidenceReference,
    ExperienceDraft,
    ExperienceTurn,
    ExperienceWindow,
)
from app.experience_proposals import adjudicate_verification, compare_verification
from app.longitudinal_memory import MemoryTimeline

FIRST_ID, SECOND_ID, APPROVED_ID = "a" * 32, "b" * 32, "c" * 32
FIRST_TEXT = "凪原講座の教え方は記録と照合して。今後の学習では説明の入り口に身近な具体例を出してほしい。"
EXAMPLE = "今後の学習では説明の入り口に身近な具体例を出してほしい。"
CONCEPT = "今後の学習では先に全体像を説明してほしい。"


def _draft(quote: str, mode="example_first", *, turn_id: str = FIRST_ID, **changes) -> ExperienceDraft:
    return ExperienceDraft(
        kind="semantic", facet="preference", rules=(),
        evidence=(EvidenceReference(turn_id=turn_id, quote=quote),),
        guidance=(InteractionGuidance(scene="learning", mode=mode),),
        operation="remember", target_id=None, summary=None,
    ).model_copy(update=changes)


def _before(text: str = FIRST_TEXT, *more: tuple[str, str]) -> ExperienceWindow:
    return ExperienceWindow(turns=tuple(
        ExperienceTurn(turn_id=turn_id, scene="learning", message=message)
        for turn_id, message in ((FIRST_ID, text), *more)
    ), approved=())


def _expanded(before: ExperienceWindow, *guidance: InteractionGuidance) -> ExperienceWindow:
    return before.model_copy(update={"approved": (ApprovedMemoryRef(
        id=APPROVED_ID, revision=1, content="凪原講座は個別に構造を最初に読み合わせ、最後に実物を見比べる。",
        rules=(), guidance=guidance, kind="semantic", facet="preference", timeline=MemoryTimeline(
            topic="凪原講座", attribute="教え方",
        ),
    ),)})


@pytest.mark.parametrize("second_mode", ("wrong_target", "omission", "summary_only"))
def test_scoped_first_survives_untyped_approved_comparison_and_weaker_second_pass(second_mode: str) -> None:
    before = _before()
    after = _expanded(before)
    first = _draft(EXAMPLE, summary="学習では、身近な具体例から説明を始めてほしい。")
    second = ()
    if second_mode == "wrong_target":
        second = (_draft(FIRST_TEXT, operation="update", target_id=APPROVED_ID),)
    elif second_mode == "summary_only":
        second = (_draft(EXAMPLE, summary="今後の学習では具体例を先に見せてほしい。"),)
    result = adjudicate_verification((first,), before, second, after)
    assert result.drafts == (first,)
    assert result.decisions[0 if second_mode != "wrong_target" else 1].reason == (
        "same_policy_same_evidence" if second_mode == "summary_only" else "explicit_first_no_counterevidence"
    )
    if second_mode == "wrong_target":
        assert result.decisions[0].reason == "second_pass_failed_grounding"
    counts = compare_verification((first,), before, result.drafts, after)
    assert (counts.initial, counts.final, counts.retained) == (1, 1, 1)


def test_new_scoped_approved_record_does_not_cancel_direct_new_wish_but_holds_an_unclear_one() -> None:
    prior = InteractionGuidance(scene="learning", mode="concept_first")
    before = _before()
    first = _draft(EXAMPLE)
    assert adjudicate_verification((first,), before, (), _expanded(before, prior)).drafts == (first,)

    uncertain = "学習ではもう少し説明の入り方が分かると助かります。"
    before = _before(uncertain)
    first = _draft(uncertain)
    result = adjudicate_verification((first,), before, (), _expanded(before, prior))
    assert result.drafts == () and result.decisions[0].reason == "approved_conflict"


def test_already_approved_equivalent_policy_is_not_revived_after_stage_two_omits_it() -> None:
    before = _before()
    first = _draft(EXAMPLE)
    result = adjudicate_verification((first,), before, (), _expanded(before, first.guidance[0]))
    assert result.drafts == () and result.decisions[0].reason == "approved_duplicate"


def test_later_direct_owner_correction_overrules_first_even_if_verifier_misses_it() -> None:
    before = _before(FIRST_TEXT, (SECOND_ID, CONCEPT))
    first = _draft(EXAMPLE)
    second = _draft(CONCEPT, "concept_first", turn_id=SECOND_ID)
    after = _expanded(before)
    result = adjudicate_verification((first,), before, (), after)
    assert result.drafts == () and result.decisions[0].reason == "later_owner_conflict"
    result = adjudicate_verification((first,), before, (second,), after)
    assert result.drafts == (second,)


def test_stronger_second_owner_evidence_revises_same_policy() -> None:
    earlier = "学習では説明の入り方が分かると助かります。"
    before = _before(earlier, (SECOND_ID, EXAMPLE))
    first = _draft(earlier)
    second = _draft(EXAMPLE, turn_id=SECOND_ID)
    result = adjudicate_verification((first,), before, (second,), _expanded(before))
    assert result.drafts == (second,)
    assert result.decisions[0].disposition == "revised" and result.decisions[0].reason == "stronger_owner_evidence"


def test_second_pass_cannot_choose_two_unsupported_directions_on_one_axis() -> None:
    wording = "今後の学習では何となく気持ちが楽になると助かる。"
    before = _before(wording)
    second = tuple(_draft(wording, guidance=(), rules=(
        AdaptiveRule(scene="learning", axis="motion", level=level),
    )) for level in ("less", "more"))
    result = adjudicate_verification((), before, second, _expanded(before))
    assert result.drafts == ()
    assert {row.reason for row in result.decisions} == {"competing_directions"}
