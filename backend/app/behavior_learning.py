"""Deterministic assessment of explicitly saved, action-bound behavior feedback.

This module neither records feedback nor applies proposals. The caller must only
provide authorized, current references and recheck them before saving an approval.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.adaptive_contract import AdaptiveRule, GuidanceMode, InteractionGuidance, Level, Scene
from app.longitudinal_memory import MemorySourceRef

BehaviorAxis = Literal["speech_rate", "cadence", "motion", "explanation"]
BehaviorDirection = Literal["less", "more", "keep"]
BehaviorStep = Annotated[int, Field(strict=True, ge=0, le=2)]
AssessmentStatus = Literal["candidate", "insufficient", "conflict", "at_boundary", "neutral_keep", "too_many"]

MIN_BEHAVIOR_SESSIONS = 2
MAX_BEHAVIOR_EVIDENCE = 96
MAX_BEHAVIOR_REFERENCES = 5  # The existing SQLite lineage stores at most five distinct source records.
_AUTOMATIC_MIN_WEIGHT = 6  # Two clear or three consistently tentative deliveries; never a single vote.

_LEVELS: tuple[Level, ...] = ("less", "normal", "more")
_MODES: dict[BehaviorAxis, tuple[GuidanceMode | None, ...]] = {
    "speech_rate": ("slower_speech", "normal_speech", "faster_speech"),  # 92 / 100 / 108 percent.
    "cadence": ("no_extra_pause", "brief_pause", "unhurried"),  # 0 / 180 / 360 milliseconds.
    "explanation": ("concept_first", None, "example_first"),
}


class BehaviorTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scene: Scene
    axis: BehaviorAxis


class BehaviorEvidence(BaseModel):
    """Typed owner feedback, not a copy of a conversation or delivery acknowledgement."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ref: MemorySourceRef
    session_key: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    target: BehaviorTarget
    direction: BehaviorDirection
    observed_step: BehaviorStep | None
    # Separate from the session pseudonym; absent on legacy records and manually reviewed evidence.
    delivery_key: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")] | None = None
    automatic: bool = False
    strength: Literal["clear", "tentative"] = "clear"


class BehaviorProjection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rules: tuple[AdaptiveRule, ...] = ()
    guidance: tuple[InteractionGuidance, ...] = ()


class BehaviorAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target: BehaviorTarget
    status: AssessmentStatus
    before_step: BehaviorStep
    # The observed variant can differ from a neutral persisted baseline when confirming a behavior to keep.
    observed_step: BehaviorStep
    after_step: BehaviorStep | None = None
    direction: BehaviorDirection | None = None
    support: tuple[MemorySourceRef, ...] = Field(default=(), max_length=MAX_BEHAVIOR_REFERENCES)
    opposition: tuple[MemorySourceRef, ...] = Field(default=(), max_length=MAX_BEHAVIOR_REFERENCES)
    supporting_sessions: Annotated[int, Field(ge=0)] = 0
    opposing_sessions: Annotated[int, Field(ge=0)] = 0
    excluded: Annotated[int, Field(ge=0)] = 0
    projection: BehaviorProjection | None = None


def default_step(axis: BehaviorAxis) -> int:
    return 0 if axis == "cadence" else 1


def project_behavior(target: BehaviorTarget, step: int) -> BehaviorProjection:
    """Translate adjacent, allowlisted levels into the existing adaptation contract."""
    if type(step) is not int or not 0 <= step <= 2:
        raise ValueError("Behavior step must be one of 0, 1, 2.")
    if target.axis == "motion":
        return BehaviorProjection(rules=(AdaptiveRule(scene=target.scene, axis="motion", level=_LEVELS[step]),))
    mode = _MODES[target.axis][step]
    return BehaviorProjection(guidance=(InteractionGuidance(scene=target.scene, mode=mode),)) if mode else (
        BehaviorProjection()  # Returning explanation to neutral removes learned ordering, not other settings.
    )


def behavior_step(target: BehaviorTarget, projection: BehaviorProjection) -> int | None:
    """Reverse a single compatible projection; never guess from an unrelated or mixed directive."""
    for step in range(3):
        expected = project_behavior(target, step)
        if (expected.rules or expected.guidance) and projection == expected:
            return step
    return None


@dataclass(frozen=True, slots=True)
class _Vote:
    key: str
    rows: tuple[BehaviorEvidence, ...]

    @property
    def directions(self) -> set[BehaviorDirection]:
        return {row.direction for row in self.rows}

    @property
    def weight(self) -> int:
        return max(3 if row.strength == "clear" else 2 for row in self.rows)


def _votes(rows: Sequence[BehaviorEvidence], *, delivered: bool = False) -> tuple[_Vote, ...]:
    grouped: dict[str, list[BehaviorEvidence]] = {}
    for row in sorted(rows, key=lambda row: (row.session_key, row.strength != "clear", row.ref.id)):
        key = "delivery:" + row.delivery_key if delivered and row.delivery_key else "session:" + row.session_key
        grouped.setdefault(key, []).append(row)
    return tuple(_Vote(key, tuple(variants)) for key, variants in grouped.items())


def _one_ref_each(votes: Sequence[_Vote], direction: BehaviorDirection | None = None) -> tuple[MemorySourceRef, ...]:
    return tuple(next(row.ref for row in vote.rows if direction is None or row.direction != direction)
                 for vote in votes[:MAX_BEHAVIOR_REFERENCES])


def _judge(
    target: BehaviorTarget, *, before: int, observed: int, votes: tuple[_Vote, ...], excluded: int,
    keep_only: bool = False, weighted: bool = False,
) -> BehaviorAssessment:
    directions: tuple[BehaviorDirection, ...] = ("less", "more", "keep")
    if keep_only:
        directions = ("keep",)
    counts = {
        direction: sum((vote.weight if weighted else 1) for vote in votes if vote.directions == {direction})
        for direction in directions
    }
    leading = max(directions, key=counts.__getitem__) if votes else None
    supports = tuple(vote for vote in votes if vote.directions == {leading})
    opposes = tuple(vote for vote in votes if vote.directions - {leading})
    status: AssessmentStatus = "insufficient"
    after = None
    if opposes:
        status = "conflict"
    elif leading is not None and counts[leading] >= (_AUTOMATIC_MIN_WEIGHT if weighted else MIN_BEHAVIOR_SESSIONS):
        if leading == "keep":
            status, after = ("neutral_keep", None) if observed == default_step(target.axis) else (
                "candidate", observed,
            )
        else:
            proposed = observed + (1 if leading == "more" else -1)
            status, after = ("candidate", proposed) if 0 <= proposed <= 2 else ("at_boundary", None)
    return BehaviorAssessment(
        target=target, status=status, before_step=before, observed_step=observed, after_step=after,
        direction=leading, support=_one_ref_each(supports), opposition=_one_ref_each(opposes, leading),
        supporting_sessions=len(supports), opposing_sessions=len(opposes), excluded=excluded,
        projection=project_behavior(target, after) if after is not None else None,
    )


def _opposes_step(row: BehaviorEvidence, step: int) -> bool:
    seen = row.observed_step
    if seen is None:
        return False
    if row.direction == "keep":
        return step != seen
    return step <= seen if row.direction == "more" else step >= seen


def assess_behavior(
    target: BehaviorTarget, current_step: int | None, evidence: Sequence[BehaviorEvidence],
) -> BehaviorAssessment:
    """Assess at most one adjacent step or preserve one repeatedly observed variant.

    Repeated messages from one session are one vote. Two disagreeing votes aren't
    averaged; unknown delivery, exact-scope mismatch, and superseded settings are
    not votes about the current action. The caller supplies the current authorized
    evidence window, excluding already-consumed or revoked records.
    """
    return _assess(target, current_step, evidence, weighted=False)


def _assess(
    target: BehaviorTarget, current_step: int | None, evidence: Sequence[BehaviorEvidence], *, weighted: bool,
) -> BehaviorAssessment:
    before = default_step(target.axis) if current_step is None else current_step
    project_behavior(target, before)  # Reject invalid input even if the inputs include no matching evidence.
    if len(evidence) > MAX_BEHAVIOR_EVIDENCE:
        return BehaviorAssessment(
            target=target, status="too_many", before_step=before, observed_step=before, excluded=len(evidence),
        )

    unique: dict[str, BehaviorEvidence] = {}
    contradictory_ids: set[str] = set()
    for row in evidence:
        previous = unique.setdefault(row.ref.id, row)
        if previous != row:
            contradictory_ids.add(row.ref.id)
    matching = tuple(
        row for row in unique.values()
        if row.target == target and row.observed_step is not None and row.ref.id not in contradictory_ids
    )

    def at(step: int, *, keep_only: bool = False) -> BehaviorAssessment:
        rows = tuple(row for row in matching if row.observed_step == step)
        return _judge(
            target, before=before, observed=step, votes=_votes(rows, delivered=weighted),
            excluded=len(evidence) - len(rows), keep_only=keep_only, weighted=weighted,
        )

    baseline = at(before)
    if (current_step is not None and not weighted) or baseline.status == "conflict":
        return baseline

    # With no saved policy, repeated praise of the *same concretely delivered*
    # variant can propose preserving it. This doesn't explore an untried level.
    observed_keeps = tuple(sorted({
        row.observed_step for row in matching
        if row.observed_step is not None and row.observed_step != before and row.direction == "keep"
    })) if current_step is None else ()
    candidates = (baseline, *(at(step, keep_only=True) for step in observed_keeps))
    proposed = next((item for item in candidates if item.after_step is not None), None)
    if proposed and proposed.after_step is not None:
        counterexamples = tuple(row for row in matching if _opposes_step(row, proposed.after_step))
        opposition = _votes(counterexamples, delivered=weighted)
        if opposition:
            opposing_keys = {vote.key for vote in opposition}
            observed = tuple(row for row in matching if row.observed_step == proposed.observed_step)
            reviewers = tuple(
                vote for vote in _votes(observed, delivered=weighted)
                if vote.directions == {proposed.direction} and vote.key not in opposing_keys
            )
            return proposed.model_copy(update={
                "status": "conflict", "after_step": None, "projection": None,
                "support": _one_ref_each(reviewers), "supporting_sessions": len(reviewers),
                "opposition": _one_ref_each(opposition), "opposing_sessions": len(opposition),
                "excluded": len(evidence) - len({row.ref.id for row in (*observed, *counterexamples)}),
            })
        return proposed
    return max(candidates, key=lambda item: (item.status == "conflict", item.supporting_sessions))


def assess_automatic_behavior(
    target: BehaviorTarget, current_step: int | None, evidence: Sequence[BehaviorEvidence],
) -> BehaviorAssessment:
    """Accumulate only comparable witnessed deliveries, with conservative votes for legacy rows."""
    matching = tuple(row for row in evidence if row.target == target and row.automatic)
    with_delivery = {row.session_key for row in matching if row.delivery_key}
    # Do not treat a legacy receipt as independent of new deliveries in the
    # same session: the legacy row has no delivery identity to prove it.
    eligible = tuple(row for row in matching if row.delivery_key or row.session_key not in with_delivery)
    return _assess(target, current_step, eligible, weighted=True)
