"""Local owner-controlled projection from observed experiences to reversible policies."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from hashlib import sha256
from time import monotonic
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, model_validator

from app.adaptive_contract import ApprovedAdaptation, Scene
from app.adaptive_policy import stored_rules
from app.behavior_learning import BehaviorEvidence, BehaviorTarget, assess_behavior
from app.behavior_observation import delivered_step, explanation_opening, explicit_behavior_feedback
from app.behavior_store import behavior_evidence_fields, canonical_behavior_hash
from app.experience_evidence import ExperiencePresentation, SessionId, TurnId
from app.interaction_guidance import stored_guidance
from app.longitudinal_memory import MemorySourceRef
from app.persistent_memory import PersistentMemoryStore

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


class BehaviorAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "enable", "disable", "save_evidence", "delete_evidence", "reflect", "approve", "hold", "reject", "rollback",
    ]
    target_id: TurnId | None = None

    @model_validator(mode="after")
    def require_target(self) -> BehaviorAction:
        if (self.action not in {"enable", "disable", "reflect"}) != (self.target_id is not None):
            raise ValueError("An explicit target is required for this change.")
        return self


@dataclass(frozen=True, slots=True)
class _Observation:
    evidence: BehaviorEvidence
    quote: str
    epoch: tuple[int, int]


@dataclass
class _Session:
    pseudonym: str
    deadline: float
    previous_turn: str | None = None
    previous_opening: int | None = None
    observations: dict[str, _Observation] = field(default_factory=dict)
    review: dict[str, str] = field(default_factory=dict)


def _item_fields(item: BehaviorEvidence) -> dict[str, str]:
    fields = behavior_evidence_fields(item)
    assert item.observed_step is not None
    return {
        "id": str(fields["id"]), "scene": item.target.scene, "facet": item.target.axis,
        "observed": _STEPS[item.target.axis][item.observed_step],
        "valuation": _DIRECTION[item.target.axis][item.direction],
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
        return self._session(session_id) is not None

    def discard(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def clear(self) -> None:
        self._sessions.clear()

    def interrupt(self, session_id: str) -> None:
        state = self._session(session_id)
        if state:
            state.previous_turn = state.previous_opening = None

    def observe(
        self, session_id: str, turn_id: str, body: str, reply: str | None,
        previous: tuple[Scene, ExperiencePresentation] | None,
    ) -> None:
        state = self._session(session_id)
        if state is None or turn_id == state.previous_turn:
            return
        signal = explicit_behavior_feedback(body)
        if signal is not None and previous is not None:
            scene, report = previous
            if report.turn_id == state.previous_turn and scene != "general":
                value = delivered_step(scene, signal, report, state.previous_opening)
                if value is not None and signal.direction != "unclear":
                    key = sha256(f"{state.pseudonym}:{report.turn_id}:{signal.facet}".encode()).hexdigest()[:32]
                    target = BehaviorTarget(scene=scene, axis=signal.facet)
                    digest = canonical_behavior_hash({
                        "id": key, "scene": scene, "facet": signal.facet, "value": value, "direction": signal.direction,
                    })
                    receipt = BehaviorEvidence(
                        ref=MemorySourceRef(id=key, revision=1, content_hash=digest), session_key=state.pseudonym,
                        target=target, direction=signal.direction, observed_step=value,
                    )
                    # A repeated evaluation of the same action is the same receipt, never another vote.
                    state.observations.setdefault(
                        key, _Observation(receipt, signal.quote, self._store.behavior.epoch(target)),
                    )
                    while len(state.observations) > 12:
                        state.observations.pop(next(iter(state.observations)))
        # A reply to praise is not a new exposition to which repeated feedback can attach.
        state.previous_turn = turn_id
        state.previous_opening = explanation_opening(reply) if reply and signal is None else None

    def _direct_policy(self, target: BehaviorTarget) -> bool:
        for row in self._store.active():
            if row.adaptation and row.adaptation.origin == "behavior_hypothesis":
                continue
            if target.axis == "motion":
                if any(rule.axis == "motion" and rule.scene == target.scene for rule in stored_rules(row)):
                    return True
            elif any(
                guidance.facet == target.axis and guidance.scene == target.scene for guidance in stored_guidance(row)
            ):
                return True
        return False

    def _reviews(self):
        evidence = self._store.behavior.evidence()
        latest = {row.target: row for row in reversed(self._store.behavior.policies()) if row.enabled}
        for target in dict.fromkeys(item.target for item in evidence):
            current = latest.get(target)
            assessed = assess_behavior(
                target, current.step if current else None, self._store.behavior.evidence(after=target),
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
            "enabled": state is not None,
            "observations": [
                {**_item_fields(item.evidence), "quote": item.quote}
                for item in (state.observations.values() if state else ()) if item.evidence.ref.id not in saved
            ],
            "evidence": [_item_fields(item) for item in reversed(evidence)],
            "hypotheses": hypotheses,
            "policies": [
                {
                    "id": row.id, "scene": row.target.scene, "facet": row.target.axis,
                    "value": _STEPS[row.target.axis][row.step], "enabled": row.enabled,
                    "revisable": row.enabled, "has_previous": bool(row.previous_id),
                }
                for row in self._store.behavior.policies()[:24]
            ],
        }

    def act(self, session_id: str, command: BehaviorAction) -> dict:
        action, target_id = command.action, command.target_id
        state = self._session(session_id)
        if action == "enable" and state is None:
            self._sessions[session_id] = _Session(self._store.behavior.pseudonym(session_id), monotonic() + 15 * 60)
            while len(self._sessions) > 16:
                self._sessions.popitem(last=False)
        elif action == "disable":
            self.discard(session_id)
        elif action == "delete_evidence" and target_id:
            self._store.behavior.delete(target_id)
            for session in self._sessions.values():
                session.observations.pop(target_id, None)
        elif action == "rollback" and target_id:
            self._store.behavior.rollback(target_id)
        elif state is None:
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
                memory_note = (
                    f"承認した接し方：{_SCENE_LABEL[target.scene]}の{_FACET_LABEL[target.axis]}を"
                    f"「{_STEPS[target.axis][assessed.after_step]}」にする（経験 {target_id}）。"
                )
                approved = ApprovedAdaptation(
                    content_hash=sha256(memory_note.encode()).hexdigest(), evidence=memory_note,
                    origin="behavior_hypothesis", rules=assessed.projection.rules,
                    guidance=assessed.projection.guidance,
                )
                row = self._store.insert_behavior_memory(memory_note, approved)
                self._store.behavior.add_policy(
                    row.id, target, assessed.after_step, current.id if current else None,
                    tuple(ref.id for ref in (*assessed.support, *assessed.opposition)),
                )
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
