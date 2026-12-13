"""Local owner-controlled projection from observed experiences to reversible policies."""
from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from hashlib import sha256
from time import monotonic
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, model_validator

from app.adaptive_contract import ApprovedAdaptation, Scene
from app.adaptive_policy import extract_rule_spans, infer_scene, may_reflect, stored_rules, transient_feedback
from app.behavior_learning import (
    BehaviorAssessment,
    BehaviorEvidence,
    BehaviorTarget,
    assess_automatic_behavior,
    assess_behavior,
)
from app.behavior_observation import (
    BehaviorFacet,
    FeedbackSignal,
    behavior_feedback_clauses,
    delivered_step,
    explanation_opening,
    explicit_behavior_feedback,
)
from app.behavior_store import SavedBehaviorPolicy, behavior_evidence_fields, canonical_behavior_hash
from app.conversation import MemoryDependency
from app.experience_evidence import ExperiencePresentation, SessionId, TurnId
from app.interaction_guidance import extract_guidance_spans, stored_guidance
from app.longitudinal_memory import MemorySourceRef
from app.persistent_memory import PersistentMemoryStore
from app.semantic_adaptation import DeliveredBehavior, DeliveredStep

_SCENE_LABEL = {
    "general": "共通", "casual": "雑談", "consultation": "相談", "learning": "学習", "development": "技術相談",
}
_FACET_LABEL = {"explanation": "説明順", "speech_rate": "話速", "cadence": "文間", "motion": "身振り"}
_STEPS = {
    "explanation": ("全体像から", "指定なし", "具体例から"),
    "speech_rate": ("少しゆっくり", "既定", "少し速め"),
    "cadence": ("追加なし", "短い間", "長めの間"),
    "motion": ("控えめ", "通常", "豊か"),
}
_DIRECTION = {
    "explanation": {
        "less": "具体例が先だと分かりにくい", "more": "全体像が先だと分かりにくい", "keep": "この順序が役立った",
    },
    "speech_rate": {"less": "もっとゆっくり", "more": "もっと速く", "keep": "ちょうどよい"},
    "cadence": {"less": "もっと短い間", "more": "もっと長い間", "keep": "ちょうどよい"},
    "motion": {"less": "もっと控えめ", "more": "もう少し豊かに", "keep": "ちょうどよい"},
}
_RETRACT_LEARNED = re.compile(
    r"(?:前の|これまでの|今までの|以前の)?(?P<scene>相談|学習|勉強|雑談|開発|技術相談)"
    r"(?:のときの|中の|の)(?P<axis>話速|話す速さ|文間|間合い|身振り|仕草|説明順|説明の順番)"
    r"の(?:自動調整|学習|学習した方針)(?:を|は)"
    r"(?:取り消して|取り消す|撤回して|撤回する|忘れて|やめて|やめる)(?:ください|ね)?[。！!]*"
)
_LEARNED_AXIS = {
    "話速": "speech_rate", "話す速さ": "speech_rate", "文間": "cadence", "間合い": "cadence",
    "身振り": "motion", "仕草": "motion", "説明順": "explanation", "説明の順番": "explanation",
}
_FACETS: tuple[BehaviorFacet, ...] = ("explanation", "speech_rate", "cadence", "motion")
_CONTINUING = re.compile(
    r"今後|これから|普段|いつも|毎回|次回から|"
    r"(?:相談|開発|技術相談|学習|勉強|雑談)(?:のとき(?:は)?|では|なら)|"
    r"(?:の)?学習(?:を|は)(?:撤回|取り消|忘れ|やめ)"
)


class BehaviorAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "enable", "disable", "pause_automatic", "save_evidence", "delete_evidence", "reflect", "approve", "hold",
        "reject", "rollback",
    ]
    target_id: TurnId | None = None

    @model_validator(mode="after")
    def require_target(self) -> BehaviorAction:
        if (self.action not in {"enable", "disable", "pause_automatic", "reflect"}) != (self.target_id is not None):
            raise ValueError("An explicit target is required for this change.")
        return self


@dataclass(frozen=True, slots=True)
class _Observation:
    evidence: BehaviorEvidence
    quote: str
    epoch: tuple[int, int]


@dataclass(frozen=True, slots=True)
class BehaviorCapture:
    """Internal authority minted after a preceding action was reported as delivered."""

    session_id: str
    feedback_turn: str
    token: str
    previous: DeliveredBehavior
    epochs: tuple[tuple[BehaviorFacet, tuple[int, int]], ...]
    rollbacks: tuple[tuple[BehaviorFacet, MemoryDependency], ...]
    feedback_hint: bool = False


@dataclass
class _Session:
    pseudonym: str
    deadline: float
    previous_turn: str | None = None
    previous_opening: int | None = None
    previous_epochs: dict[BehaviorTarget, tuple[int, int]] = field(default_factory=dict)
    observations: dict[str, _Observation] = field(default_factory=dict)
    review: dict[str, str] = field(default_factory=dict)
    manual: bool = False
    automatic: bool = False
    automatic_notice: str | None = None
    semantic_token: str = field(default_factory=lambda: uuid4().hex)
    semantic_capture: BehaviorCapture | None = None


def _item_fields(item: BehaviorEvidence) -> dict[str, str]:
    fields = behavior_evidence_fields(item)
    assert item.observed_step is not None
    return {
        "id": str(fields["id"]), "scene": item.target.scene, "facet": item.target.axis,
        "observed": _STEPS[item.target.axis][item.observed_step],
        "valuation": _DIRECTION[item.target.axis][item.direction]
        + ("（弱い手がかり）" if item.strength == "tentative" else ""),
    }


class BehaviorReflection:
    def __init__(self, store: PersistentMemoryStore) -> None:
        self._store = store
        self._sessions: OrderedDict[str, _Session] = OrderedDict()

    def _session(self, session_id: str) -> _Session | None:
        state = self._sessions.get(session_id)
        if state and state.deadline <= monotonic():
            self.discard(session_id)
            return None
        return state

    def enabled(self, session_id: str) -> bool:
        state = self._session(session_id)
        return bool(state and state.manual)

    def automatic(self, session_id: str) -> bool:
        state = self._session(session_id)
        return bool(state and state.automatic)

    def _start(self, session_id: str) -> _Session:
        state = _Session(self._store.behavior.pseudonym(session_id), monotonic() + 15 * 60)
        self._sessions[session_id] = state
        while len(self._sessions) > 16:
            self._sessions.popitem(last=False)
        return state

    def set_automatic(self, session_id: str, enabled: bool) -> None:
        # Only committed dialogue with this browser's consent can start or
        # renew automatic learning; a toggle may also stop an existing lane.
        state = self._session(session_id)
        if enabled:
            state = state if state is not None else self._start(session_id)
            if not state.automatic:
                self.interrupt(session_id)
            state.automatic = True
            state.deadline = monotonic() + 15 * 60
        elif state is not None:
            if state.automatic:
                self.interrupt(session_id)
            state.automatic = False
            state.automatic_notice = None
            if not state.manual:
                self.discard(session_id)

    def discard(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def clear(self) -> None:
        self._sessions.clear()

    def interrupt(self, session_id: str) -> None:
        state = self._session(session_id)
        if state:
            state.previous_turn = state.previous_opening = None
            state.previous_epochs.clear()
        self.invalidate_semantic(session_id)

    def invalidate_semantic(self, session_id: str) -> None:
        state = self._session(session_id)
        if state:
            # External withdrawal must not erase the separately consented local learner.
            state.semantic_token = uuid4().hex
            state.semantic_capture = None

    def invalidate_semantic_all(self) -> None:
        for session_id in tuple(self._sessions):
            self.invalidate_semantic(session_id)

    def observe(
        self, session_id: str, turn_id: str, body: str, reply: str | None,
        previous: tuple[Scene, ExperiencePresentation] | None,
        *, scene: Scene, semantic_capture: bool = False, semantic_preferences: bool = False,
        previous_policies: tuple[MemoryDependency, ...] = (),
    ) -> None:
        state = self._session(session_id)
        if state is None or turn_id == state.previous_turn:
            return
        if state.automatic:
            try:
                self._retire_explicit(body, direct_control_only=semantic_preferences)
            except ValueError:
                state.automatic_notice = "接し方の学習を更新できませんでした。"
            signals = behavior_feedback_clauses(body)
        else:
            signal = explicit_behavior_feedback(body)
            signals = (signal,) if signal is not None else ()
        capture = (
            self._capture(session_id, state, turn_id, previous, previous_policies, signals)
            if semantic_capture and state.automatic else None
        )
        # For an externally eligible experience, the independently reviewed
        # interpretation is the only writer. A rejected draft is not a local vote.
        if signals and previous is not None and not semantic_capture:
            prior_scene, report = previous
            if report.turn_id == state.previous_turn and prior_scene != "general":
                for signal in signals:
                    value = delivered_step(
                        prior_scene, signal, report, state.previous_opening, require_confirmed_delivery=state.automatic,
                    )
                    if value is None or signal.direction == "unclear":
                        continue
                    receipt = self._receipt(state, prior_scene, report.turn_id, signal, value)
                    target, key = receipt.target, receipt.ref.id
                    epoch = state.previous_epochs.get(target)
                    if epoch is None or epoch != self._store.behavior.epoch(target):
                        continue
                    if state.automatic:
                        try:
                            if not self._direct_policy(target):
                                self._learn(target, receipt, epoch)
                        except ValueError:
                            # An exhausted or invalidated local learning write
                            # must never convert a completed chat into an error.
                            state.automatic_notice = "接し方の学習を保存できませんでした。"
                        continue
                    # A repeated evaluation of the same action is the same receipt, never another vote.
                    state.observations.setdefault(
                        key, _Observation(receipt, signal.quote, epoch),
                    )
                    while len(state.observations) > 12:
                        state.observations.pop(next(iter(state.observations)))
        state.semantic_capture = capture
        # A reply to praise is not a new exposition to which repeated feedback can attach.
        state.previous_turn = turn_id
        state.previous_opening = explanation_opening(reply) if reply and not signals else None
        state.previous_epochs = self._store.behavior.epochs(
            tuple(BehaviorTarget(scene=scene, axis=facet) for facet in _FACETS) if scene != "general" else (),
        )

    @staticmethod
    def _receipt(
        state: _Session, scene: Scene, prior_id: str, signal: FeedbackSignal, value: int,
    ) -> BehaviorEvidence:
        key = sha256(f"{state.pseudonym}:{prior_id}:{signal.facet}".encode()).hexdigest()[:32]
        delivery_key = sha256(f"delivery:{state.pseudonym}:{prior_id}".encode()).hexdigest()[:32] if (
            state.automatic
        ) else None
        target = BehaviorTarget(scene=scene, axis=signal.facet)
        strength = "tentative" if signal.tentative else "clear"
        digest = canonical_behavior_hash({
            "id": key, "scene": scene, "facet": signal.facet, "value": value, "direction": signal.direction,
            "automatic": int(state.automatic), "strength": strength, "delivery": delivery_key,
        })
        return BehaviorEvidence(
            ref=MemorySourceRef(id=key, revision=1, content_hash=digest), session_key=state.pseudonym,
            target=target, direction=signal.direction, observed_step=value,
            automatic=state.automatic, strength=strength, delivery_key=delivery_key,
        )

    def _capture(
        self, session_id: str, state: _Session, turn_id: str, previous: tuple[Scene, ExperiencePresentation] | None,
        versions: tuple[MemoryDependency, ...], local_signals: tuple[FeedbackSignal, ...],
    ) -> BehaviorCapture | None:
        if previous is None:
            return None
        scene, report = previous
        if scene == "general" or report.turn_id != state.previous_turn:
            return None
        steps: list[DeliveredStep] = []
        current_epochs = self._store.behavior.epochs(
            tuple(BehaviorTarget(scene=scene, axis=facet) for facet in _FACETS),
        )
        fresh_epochs: list[tuple[BehaviorFacet, tuple[int, int]]] = []
        for target, epoch in current_epochs.items():
            # Feedback received after an owner edit cannot reclassify an
            # earlier presentation as one observed under the new policy.
            if state.previous_epochs.get(target) != epoch:
                continue
            facet = target.axis
            observed = delivered_step(
                scene, FeedbackSignal(facet, "keep", "", state.previous_opening), report, state.previous_opening,
                require_confirmed_delivery=True,
            )
            if observed is not None:
                steps.append(DeliveredStep(facet=facet, step=observed))
                fresh_epochs.append((facet, epoch))
        if not steps:
            return None
        known = {policy.id: policy for policy in self._store.behavior.policies() if policy.enabled and policy.automatic}
        rollbacks = []
        for step in steps:
            target = BehaviorTarget(scene=scene, axis=step.facet)
            eligible = tuple(ref for ref in versions if (policy := known.get(ref[0])) is not None
                             and policy.target == target and policy.step == step.step)
            if len(eligible) == 1 and not self._direct_policy(target):
                rollbacks.append((step.facet, eligible[0]))
        return BehaviorCapture(
            session_id, turn_id, state.semantic_token,
            DeliveredBehavior(turn_id=report.turn_id, scene=scene, steps=tuple(steps),
                              rollback_facets=tuple(facet for facet, _ in rollbacks)),
            tuple(fresh_epochs),
            tuple(rollbacks),
            feedback_hint=any(
                step.facet == signal.facet and signal.direction != "unclear"
                and (step.facet != "explanation" or step.step == signal.explanation_step)
                for step in steps for signal in local_signals
            ),
        )

    def take_semantic_capture(self, session_id: str, turn_id: str) -> BehaviorCapture | None:
        state = self._session(session_id)
        if not state or not state.automatic:
            return None
        captured = state.semantic_capture
        state.semantic_capture = None
        return captured if captured is not None and captured.feedback_turn == turn_id else None

    def current_semantic_capture(self, capture: BehaviorCapture) -> BehaviorCapture | None:
        """Keep only delivered facets that still belong to the owner's current policy epoch."""
        state = self._session(capture.session_id)
        if not state or not state.automatic or state.semantic_token != capture.token:
            return None
        targets = tuple(BehaviorTarget(scene=capture.previous.scene, axis=facet) for facet, _ in capture.epochs)
        current = self._store.behavior.epochs(targets)
        fresh = tuple(
            (facet, epoch) for (facet, epoch), target in zip(capture.epochs, targets, strict=True)
            if current[target] == epoch
        )
        if not fresh:
            return None
        if fresh == capture.epochs:
            return capture
        facets = {facet for facet, _ in fresh}
        return replace(
            capture,
            previous=capture.previous.model_copy(update={
                "steps": tuple(step for step in capture.previous.steps if step.facet in facets),
                "rollback_facets": tuple(facet for facet in capture.previous.rollback_facets if facet in facets),
            }),
            epochs=fresh,
            rollbacks=tuple((facet, ref) for facet, ref in capture.rollbacks if facet in facets),
        )

    def apply_semantic(
        self, capture: BehaviorCapture, feedback: tuple[FeedbackSignal, ...], rollback: tuple[BehaviorFacet, ...],
    ) -> int:
        """Record typed evidence or undo an actually used automatic policy. No raw quotes enter the ledger."""
        state = self._session(capture.session_id)
        if not state or not state.automatic or state.semantic_token != capture.token:
            return 0
        scene = capture.previous.scene
        steps = {item.facet: item.step for item in capture.previous.steps}
        epochs, reversible = dict(capture.epochs), dict(capture.rollbacks)
        changed = 0
        for facet in rollback:
            target = BehaviorTarget(scene=scene, axis=facet)
            ref = reversible.get(facet)
            if ref is None or self._direct_policy(target):
                continue
            try:
                self._store.behavior.rollback_observed(ref, target, epochs[facet])
                changed += 1
            except ValueError:
                continue
        for signal in feedback:
            value = steps.get(signal.facet)
            target = BehaviorTarget(scene=scene, axis=signal.facet)
            if value is None or signal.direction == "unclear" or self._direct_policy(target):
                continue
            if signal.facet == "explanation" and signal.explanation_step != value:
                continue
            try:
                receipt = self._receipt(state, scene, capture.previous.turn_id, signal, value)
                changed += int(self._learn(target, receipt, epochs[signal.facet]))
            except ValueError:
                continue
        return changed

    def _direct_policy(self, target: BehaviorTarget) -> bool:
        for row in self._store.active():
            if row.adaptation and row.adaptation.origin == "behavior_hypothesis":
                continue
            if target.axis == "motion":
                if any(rule.axis == "motion" and rule.scene in {"general", target.scene} for rule in stored_rules(row)):
                    return True
            elif any(
                guidance.facet == target.axis and guidance.scene in {"general", target.scene}
                for guidance in stored_guidance(row)
            ):
                return True
        return False

    def _retire_explicit(self, text: str, *, direct_control_only: bool = False) -> None:
        if not may_reflect(text) or transient_feedback(text):
            return
        for clause in re.split(r"[。！!；;\n]+", text):
            if match := _RETRACT_LEARNED.fullmatch(clause.strip()):
                target = BehaviorTarget(scene=infer_scene(match["scene"]), axis=_LEARNED_AXIS[match["axis"]])
                self._store.behavior.retire(target, include_manual=True)
        if direct_control_only or not _CONTINUING.search(text):
            return
        scopes = {
            (rule.scene, rule.axis) for span in extract_rule_spans(text)
            if _CONTINUING.search(text[span.start:span.end]) for rule in span.rules
        }
        scopes.update(
            (item.scene, item.facet) for span in extract_guidance_spans(text)
            if _CONTINUING.search(text[span.start:span.end]) for item in span.items
        )
        if not scopes:
            return
        for target in {
            row.target for row in self._store.behavior.policies() if row.automatic and row.eligible
        } | {row.target for row in self._store.behavior.evidence() if row.automatic}:
            if (target.scene, target.axis) in scopes or ("general", target.axis) in scopes:
                self._store.behavior.retire(target)

    def _learn(self, target: BehaviorTarget, receipt: BehaviorEvidence, epoch: tuple[int, int]) -> bool:
        if not self._store.behavior.save(receipt, epoch=epoch):
            return False
        with self._store.behavior.transaction():
            if epoch != self._store.behavior.epoch(target) or self._direct_policy(target):
                return True
            result = next((review for review in self._reviews(automatic=True) if review[1] == target), None)
            if result is None:
                return True
            key, _, current, assessed, _ = result
            if assessed.status != "candidate" or key in self._store.behavior.dismissed():
                return True
            # A one-step inference ranks below any direct preference. A manual
            # approval can be changed only by the owner, not by the learner.
            if current and not current.automatic:
                return True
            self._apply(key, target, current, assessed, automatic=True)
        return True

    def _apply(
        self, key: str, target: BehaviorTarget, current: SavedBehaviorPolicy | None, assessed: BehaviorAssessment,
        *, automatic: bool,
    ) -> None:
        assert assessed.after_step is not None and assessed.projection is not None
        label = "経験に基づく仮説" if automatic else "承認した接し方"
        memory_note = (
            f"{label}：{_SCENE_LABEL[target.scene]}の{_FACET_LABEL[target.axis]}を"
            f"「{_STEPS[target.axis][assessed.after_step]}」にする（経験 {key}）。"
        )
        approval = ApprovedAdaptation(
            content_hash=sha256(memory_note.encode()).hexdigest(), evidence=memory_note,
            origin="behavior_hypothesis", rules=assessed.projection.rules,
            guidance=assessed.projection.guidance,
        )
        row = self._store.insert_behavior_memory(memory_note, approval)
        self._store.behavior.add_policy(
            row.id, target, assessed.after_step, current.id if current else None,
            tuple(ref.id for ref in (*assessed.support, *assessed.opposition)), automatic=automatic,
        )

    def _reviews(self, *, automatic: bool = False):
        evidence = self._store.behavior.evidence()
        latest = {row.target: row for row in reversed(self._store.behavior.policies()) if row.enabled}
        for target in dict.fromkeys(item.target for item in evidence):
            current = latest.get(target)
            rows = self._store.behavior.evidence(after=target, recent=automatic)
            assessed = (
                assess_automatic_behavior(target, current.step if current else None, rows) if automatic else
                assess_behavior(target, current.step if current else None, tuple(
                    row for row in rows if row.strength == "clear"
                ))
            )
            evidence_ids = [ref.id for ref in (*assessed.support, *assessed.opposition)]
            signature = ":".join((
                target.scene, target.axis, str(assessed.after_step), current.id if current else "",
                *sorted(evidence_ids),
            ))
            key = sha256(signature.encode()).hexdigest()[:32]
            yield key, target, current, assessed, self._direct_policy(target)

    def _snapshot(self, session_id: str) -> dict:
        state = self._session(session_id)
        evidence = self._store.behavior.evidence()
        saved = {item.ref.id: item for item in evidence}
        # Superseded history may be longer than the panel cap. Make every
        # currently active policy reachable for the owner's correction.
        by_id = {row.id: row for row in self._store.behavior.policies()}
        policies = sorted(by_id.values(), key=lambda item: not item.enabled)[:24]
        policy_support = self._store.behavior.policy_evidence_ids() if policies else {}

        def policy_fields(row: SavedBehaviorPolicy) -> dict:
            support = tuple(saved[ref] for ref in policy_support.get(row.id, ()) if ref in saved)
            previous = row.restore_target(by_id)
            return {
                "id": row.id, "scene": row.target.scene, "facet": row.target.axis,
                "value": _STEPS[row.target.axis][row.step], "enabled": row.enabled,
                "revisable": row.enabled, "has_previous": bool(row.previous_id), "automatic": row.automatic,
                "previous_value": _STEPS[row.target.axis][previous.step] if previous else None,
                "support_count": len(support), "tentative_support_count": sum(
                    item.strength == "tentative" for item in support
                ),
            }

        hypotheses = []
        if state is not None:
            for key, target, current, assessed, direct in self._reviews():
                if key not in state.review:
                    continue
                def labels(references: tuple[MemorySourceRef, ...], axis=target.axis) -> list[str]:
                    return [
                        f"{_STEPS[axis][saved[ref.id].observed_step]}："
                        f"{_DIRECTION[axis][saved[ref.id].direction]}"
                        for ref in references if ref.id in saved and saved[ref.id].observed_step is not None
                    ]
                hypotheses.append({
                    "id": key, "scene": target.scene, "facet": target.axis, "status": state.review[key],
                    "current": _STEPS[target.axis][assessed.before_step],
                    "proposed": _STEPS[target.axis][assessed.after_step] if assessed.after_step is not None else None,
                    "support": labels(assessed.support), "opposition": labels(assessed.opposition),
                    "uncertainty": (
                        "以前に明示登録した接し方を優先します。"
                        if direct else "本人が示した評価の比較です。行動が結果を引き起こしたかは分かりません。"
                    ),
                    "base_policy_id": current.id if current else None,
                })
        return {
            "enabled": bool(state and state.manual),
            "automatic": bool(state and state.automatic),
            "automatic_notice": state.automatic_notice if state else None,
            "observations": [
                {**_item_fields(item.evidence), "quote": item.quote}
                for item in (state.observations.values() if state else ()) if item.evidence.ref.id not in saved
            ],
            "evidence": [_item_fields(item) for item in reversed(evidence)],
            "hypotheses": hypotheses,
            "policies": [policy_fields(row) for row in policies],
        }

    def act(self, session_id: str, command: BehaviorAction) -> dict:
        action, target_id = command.action, command.target_id
        state = self._session(session_id)
        if action == "enable":
            state = state if state is not None else self._start(session_id)
            state.manual = True
        elif action == "disable":
            state = self._session(session_id)
            if state and state.automatic:
                state.manual = False
                state.observations.clear()
                state.review.clear()
            else:
                self.discard(session_id)
        elif action == "pause_automatic":
            self.set_automatic(session_id, False)
        elif action == "delete_evidence" and target_id:
            self._store.behavior.delete(target_id)
            for session in self._sessions.values():
                session.observations.pop(target_id, None)
        elif action == "rollback" and target_id:
            self._store.behavior.rollback(target_id)
        elif state is None or not state.manual:
            raise ValueError("behavior_consent_required")
        elif action == "save_evidence":
            item = state.observations.get(target_id or "")
            if item is None:
                raise ValueError("behavior_observation_stale")
            self._store.behavior.save(item.evidence, epoch=item.epoch)
        elif action == "reflect":
            dismissed = self._store.behavior.dismissed()
            for key, _, _, assessed, direct in self._reviews():
                if key in dismissed:
                    continue
                status = ("blocked" if direct else "pending") if assessed.status == "candidate" else assessed.status
                state.review.setdefault(key, status)
            while len(state.review) > 64:
                state.review.pop(next(iter(state.review)))
        elif action in {"hold", "reject"} and target_id:
            if state.review.get(target_id) not in {"pending", "held"}:
                raise ValueError("behavior_review_stale")
            state.review[target_id] = "held" if action == "hold" else "rejected"
            if action == "reject":
                self._store.behavior.dismiss(target_id)
        elif action == "approve" and target_id:
            if state.review.get(target_id) not in {"pending", "held"}:
                raise ValueError("behavior_review_stale")
            with self._store.behavior.transaction():
                if target_id in self._store.behavior.dismissed():
                    raise ValueError("behavior_review_stale")
                result = next((review for review in self._reviews() if review[0] == target_id), None)
                if result is None:
                    raise ValueError("behavior_review_stale")
                _, target, current, assessed, direct = result
                if (
                    direct or assessed.status != "candidate" or assessed.after_step is None
                    or assessed.projection is None
                ):
                    raise ValueError("behavior_policy_conflict")
                self._apply(target_id, target, current, assessed, automatic=False)
            state.review[target_id] = "approved"
        if state is not None and action != "disable":
            state.deadline = monotonic() + 15 * 60
        return self._snapshot(session_id)

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/api/dialogue/sessions/{session_id}/behavior-reflection")

        @router.get("")
        async def snapshot(session_id: SessionId, response: Response) -> dict:
            response.headers["Cache-Control"] = "no-store"
            return self._snapshot(session_id)

        @router.post("")
        async def command(session_id: SessionId, body: BehaviorAction, response: Response) -> dict:
            response.headers["Cache-Control"] = "no-store"
            try:
                return self.act(session_id, body)
            except ValueError as error:
                raise HTTPException(409, detail=str(error)) from error

        return router
