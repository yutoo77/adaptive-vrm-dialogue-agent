from hashlib import sha256

import pytest
from pydantic import ValidationError

from app.behavior_learning import (
    MAX_BEHAVIOR_EVIDENCE,
    BehaviorEvidence,
    BehaviorTarget,
    assess_behavior,
    behavior_step,
    default_step,
    project_behavior,
)
from app.longitudinal_memory import MemorySourceRef

RATE = BehaviorTarget(scene="consultation", axis="speech_rate")
CADENCE = BehaviorTarget(scene="development", axis="cadence")
MOTION = BehaviorTarget(scene="development", axis="motion")
EXPLANATION = BehaviorTarget(scene="learning", axis="explanation")


def signal(index, session, direction="less", *, observed=1, target=RATE):
    return BehaviorEvidence(
        ref=MemorySourceRef(
            id=f"candidate-source-{index}", revision=1, content_hash=sha256(str(index).encode()).hexdigest(),
        ),
        session_key=f"{session:032x}", target=target, direction=direction, observed_step=observed,
    )


def test_no_learning_from_observation_alone_or_repeating_one_session():
    unexplained = signal(3, 3, observed=None)
    elsewhere = signal(4, 4, target=MOTION)
    earlier_setting = signal(5, 5, observed=2)
    first = signal(1, 1)
    repeated = signal(2, 1)
    result = assess_behavior(RATE, 1, (first, repeated, unexplained, elsewhere, earlier_setting))
    assert (result.status, result.supporting_sessions, result.excluded) == ("insufficient", 1, 3)
    assert result.support == (first.ref,)
    assert result.after_step is None and result.projection is None


def test_distinct_comparable_sessions_support_one_adjacent_step_and_feedback_can_reverse_it():
    before = (signal(1, 1), signal(2, 2))
    proposed = assess_behavior(RATE, 1, before)
    assert proposed.status == "candidate"
    assert (proposed.before_step, proposed.observed_step, proposed.after_step) == (1, 1, 0)
    assert proposed.projection.guidance[0].mode == "slower_speech"
    assert proposed.support == tuple(row.ref for row in before)
    assert assess_behavior(RATE, 1, before[:1]).status == "insufficient"  # Revoked evidence changes the verdict.

    after = (signal(3, 3, "more", observed=0), signal(4, 4, "more", observed=0))
    corrected = assess_behavior(RATE, 0, before + after)
    assert (corrected.status, corrected.after_step, corrected.excluded) == ("candidate", 1, 2)
    assert corrected.projection.guidance[0].mode == "normal_speech"
    assert corrected.support == tuple(row.ref for row in after)


def test_opposition_and_same_session_disagreement_cannot_be_outvoted_by_repetitions():
    unanimous = tuple(signal(index, index) for index in range(1, 6))
    opposed = signal(8, 8, "keep")
    result = assess_behavior(RATE, 1, (*unanimous, opposed, opposed))
    assert (result.status, result.supporting_sessions, result.opposing_sessions) == ("conflict", 5, 1)
    assert result.opposition == (opposed.ref,) and result.projection is None

    own_conflict = signal(9, 4, "more")
    result = assess_behavior(RATE, 1, (*unanimous, own_conflict))
    assert (result.status, result.supporting_sessions, result.opposing_sessions) == ("conflict", 4, 1)
    assert own_conflict.ref in result.opposition and signal(4, 4).ref not in result.support


def test_observed_concrete_action_may_be_kept_without_previous_approval_but_not_blindly_generalized():
    delivered = (
        signal(1, 1, "keep", observed=2, target=EXPLANATION), signal(2, 2, "keep", observed=2, target=EXPLANATION),
    )
    result = assess_behavior(EXPLANATION, None, delivered)
    assert (result.direction, result.before_step, result.observed_step, result.after_step) == ("keep", 1, 2, 2)
    assert result.projection.guidance[0].mode == "example_first"
    assert assess_behavior(EXPLANATION, None, delivered[:1]).status == "insufficient"
    assert assess_behavior(EXPLANATION, 1, delivered).status == "insufficient"  # A known setting is not overwritten.

    other_variant = signal(3, 3, "keep", observed=0, target=EXPLANATION)
    opposed = assess_behavior(EXPLANATION, None, (*delivered, other_variant))
    assert opposed.status == "conflict" and opposed.opposition == (other_variant.ref,)
    assert opposed.after_step is None and opposed.excluded == 0
    assert assess_behavior(RATE, None, (signal(1, 1, "keep"), signal(2, 2, "keep"))).status == "neutral_keep"


def test_keeping_a_delivered_action_is_not_an_increment_and_confirms_only_that_scene():
    approved_scope = MOTION
    opposite_scope = BehaviorTarget(scene="general", axis="motion")
    rows = (
        signal(1, 1, "keep", observed=0, target=approved_scope),
        signal(2, 2, "keep", observed=0, target=approved_scope),
        signal(3, 3, "more", observed=0, target=opposite_scope),
    )
    result = assess_behavior(approved_scope, 0, rows)
    assert (result.status, result.after_step, result.excluded) == ("candidate", 0, 1)
    rule, = result.projection.rules
    assert (rule.scene, rule.axis, rule.level) == ("development", "motion", "less")


def test_cadence_steps_do_not_skip_and_the_bound_is_not_a_new_policy():
    initial = (signal(1, 1, "more", observed=0, target=CADENCE), signal(2, 2, "more", observed=0, target=CADENCE))
    assert default_step("cadence") == 0
    middle = assess_behavior(CADENCE, 0, initial)
    assert middle.after_step == 1 and middle.projection.guidance[0].mode == "brief_pause"
    latest = (signal(3, 1, "more", observed=1, target=CADENCE), signal(4, 2, "more", observed=1, target=CADENCE))
    longer = assess_behavior(CADENCE, 1, (*initial, *latest))
    assert longer.after_step == 2 and longer.projection.guidance[0].mode == "unhurried"
    boundary = tuple(signal(index, index, "more", observed=2, target=CADENCE) for index in (5, 6))
    capped = assess_behavior(CADENCE, 2, (*initial, *latest, *boundary))
    assert capped.status == "at_boundary" and capped.after_step is None


def test_result_is_deterministic_and_uses_at_most_five_distinct_lineage_sources():
    evidence = tuple(signal(index, index) for index in range(1, 8))
    result = assess_behavior(RATE, 1, evidence)
    assert result == assess_behavior(RATE, 1, tuple(reversed(evidence)))
    assert result.supporting_sessions == 7 and len(result.support) == 5
    assert len({ref.id for ref in result.support}) == 5


def test_record_cannot_be_replayed_as_two_sessions_or_conflicting_revisions():
    row = signal(1, 1)
    replay = row.model_copy(update={"session_key": "b" * 32})
    contradictory = row.model_copy(update={"ref": row.ref.model_copy(update={"revision": 2}), "direction": "more"})
    result = assess_behavior(RATE, 1, (row, replay, contradictory, signal(2, 2)))
    assert result.status == "insufficient" and result.supporting_sessions == 1 and result.excluded == 3
    assert assess_behavior(RATE, 1, (row,) * (MAX_BEHAVIOR_EVIDENCE + 1)).status == "too_many"


def test_projection_and_input_shape_do_not_allow_arbitrary_values_or_transcript_fields():
    neutral = project_behavior(EXPLANATION, 1)
    assert neutral.rules == neutral.guidance == ()
    assert behavior_step(EXPLANATION, project_behavior(EXPLANATION, 2)) == 2
    assert behavior_step(EXPLANATION, project_behavior(RATE, 2)) is None
    with pytest.raises(ValueError):
        project_behavior(MOTION, 3)
    with pytest.raises(ValueError):
        assess_behavior(CADENCE, True, ())
    payload = signal(1, 1).model_dump()
    with pytest.raises(ValidationError):
        BehaviorEvidence.model_validate({**payload, "message": "保存しない会話本文"})
    with pytest.raises(ValidationError):
        BehaviorEvidence.model_validate({**payload, "observed_step": True})
