from __future__ import annotations

import asyncio
import re
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from time import monotonic
from typing import Annotated, Literal, Protocol, runtime_checkable
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.adaptive_contract import Scene
from app.adaptive_policy import may_contain_sensitive_text, may_forget
from app.behavior_reflection import BehaviorReflection
from app.conversation import DialoguePurpose, MemoryDependency
from app.experience_evidence import (
    MAX_ASSISTANT_DEPENDENCIES,
    MAX_ASSISTANT_TURN_CHARS,
    MAX_ASSISTANT_WINDOW_CHARS,
    MAX_DRAFTS,
    MAX_REFLECTION_LOOKUPS,
    MAX_TURNS,
    MAX_WINDOW_CHARS,
    ExperienceDraft,
    ExperienceExtraction,
    ExperienceModelOutput,
    ExperiencePresentation,
    ExperienceProposal,
    ExperienceTurn,
    ExperienceVerification,
    ExperienceWindow,
    LookupOutcome,
    PresentationReport,
    ReflectionModelFailure,
    SessionId,
    TurnId,
    VerificationChanges,
    observe_owner_feedback,
    safe_selected_policy,
    safe_selection,
    safe_state_changes,
    safe_tags,
    safe_user_text,
)
from app.experience_proposals import (
    ApprovedMemorySnapshot,
    VerificationDecision,
    adjudicate_verification,
    apply_proposal,
    compare_verification,
    discover_approved_for_review,
    grounded_review_drafts,
    local_proposals,
    merge_model_proposals,
    relevant_approved,
    review_model_scope_matches,
)
from app.memory_retrieval import MemoryRetriever
from app.model_usage import ModelRun
from app.persistent_memory import MemoryRevisionError, PersistentMemoryStore
from app.personal_openai import OpenAIFailure
from app.reflection_budget import ReflectionBudget, ReflectionReservation
from app.semantic_memory import safe_semantic_turn
from app.shared_decision_recall import is_local_visual_decision

JobStatus = Literal["queued", "running", "ready", "cancelled", "failed"]
JobCode = Literal[
    "local_only", "no_candidates", "insufficient_turns", "extractor_unavailable", "extractor_busy",
    "extractor_failed", "extractor_timeout", "extractor_already_called", "cancelled", "internal_error",
    "daily_budget", "rate_limited", "budget_unavailable", "request_too_large", "session_budget",
    "approved_context_changed", "turn_window_changed", "verification_incomplete",
]
JobSource = Literal["rules", "model", "mixed"]
JobTrigger = Literal["manual", "turn_threshold", "explicit_correction", "explicit_feedback", "shared_experience"]
_CORRECTION = re.compile(r"訂正|言い直|先ほどの.{0,18}(?:間違|違う)|さっきの.{0,18}(?:間違|違う)")
_SHARED = frozenset({"shared-image", "shared-object", "shared-image-selected", "shared-image-observed"})
_MAX_AUTOMATIC_EXTERNAL_PER_SESSION = 2
_DELIVERY_GRACE_SECONDS = 3
_CLOSED_PRESENTATION_IDS = 16
PresentationResult = Literal["recorded", "session_inactive", "turn_not_found", "turn_superseded", "tracking_stopped"]
ReviewOutcome = Literal["not_requested", "no_new_approved", "completed", "budget", "timeout", "failed"]
ExtractionOutput = ExperienceExtraction | ExperienceModelOutput | tuple[ExperienceDraft, ...]


class ExperienceExtractor(Protocol):
    async def extract(self, window: ExperienceWindow) -> ExtractionOutput: ...


@runtime_checkable
class AgenticExperienceExtractor(ExperienceExtractor, Protocol):
    model: str

    async def verify(self, review: ExperienceVerification) -> ExperienceExtraction: ...


class ExperienceReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: TurnId
    allow_external: bool = False
    use_memory: bool = False
    include_assistant: bool = False
    performed: tuple[Annotated[str, StringConstraints(max_length=32)], ...] = Field(default=(), max_length=16)


class ExperienceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    automatic: bool = False
    automatic_external: bool = False
    use_memory: bool = False
    include_assistant: bool = False

    @model_validator(mode="after")
    def requires_automatic(self) -> ExperienceSettings:
        if self.automatic_external and not self.automatic:
            raise ValueError("Automatic external use requires automatic reflection.")
        return self


class ExperienceApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: TurnId
    edited_content: str | None = Field(default=None, max_length=500)
    replace_id: TurnId | None = None


class ExperienceRejection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: TurnId


class ExperienceJob(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: TurnId
    request_id: TurnId
    status: JobStatus = "queued"
    code: JobCode | None = None
    source: JobSource = "rules"
    trigger: JobTrigger = "manual"
    turn_count: int = Field(ge=0, le=MAX_TURNS)
    proposals: tuple[ExperienceProposal, ...] = ()
    model_run: ModelRun | None = None
    verification_run: ModelRun | None = None
    verification: ReviewOutcome = "not_requested"
    model_failure: OpenAIFailure | None = None
    external_attempts: int = Field(default=0, ge=0, le=2)
    lookup_count: int = Field(default=0, ge=0, le=2)
    lookup_outcomes: tuple[LookupOutcome, ...] = Field(default=(), max_length=MAX_REFLECTION_LOOKUPS)
    verification_changes: VerificationChanges | None = None
    verification_decisions: tuple[VerificationDecision, ...] = Field(default=(), max_length=2 * MAX_DRAFTS)
    reserved_usd: float | None = None
    reviewed_approved_count: int = 0
    locally_matched_count: int = 0
    presentation: tuple[ExperiencePresentation, ...] = Field(default=(), max_length=MAX_TURNS)


@dataclass
class _Job:
    request: ExperienceReviewRequest
    view: ExperienceJob
    task: asyncio.Task[None] | None = None
    model_context_versions: dict[str, tuple[int, str]] = field(default_factory=dict)
    assistant_context_versions: frozenset[MemoryDependency] = frozenset()
    discovery_versions: dict[str, tuple[int, str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _ReviewResult:
    window: ExperienceWindow
    approved: ApprovedMemorySnapshot
    output: ExtractionOutput | None = None
    code: JobCode | None = None


@dataclass
class _Session:
    generation: str
    expiry: float
    turns: deque[ExperienceTurn] = field(default_factory=lambda: deque(maxlen=MAX_TURNS))
    latest_request: str | None = None
    job: _Job | None = None
    timer: asyncio.TimerHandle | None = None
    decisions: deque[tuple[str, str]] = field(default_factory=lambda: deque(maxlen=64))
    reviewed_signature: tuple[str, bool, bool, bool, bool] | None = None
    external_attempts: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_TURNS))
    settings: ExperienceSettings = field(default_factory=ExperienceSettings)
    turn_sequence: int = 0
    reviewed_sequence: int = 0
    automatic_consent_sequence: int = 0
    automatic_external_consent_sequence: int = 0
    automatic_external_attempts: int = 0
    automatic_timer: asyncio.TimerHandle | None = None
    automatic_cue: JobTrigger | None = None
    automatic_since: float | None = None
    latest_delivery_deadline: float = 0
    interrupted: bool = False
    behavior_receipt: tuple[Scene, ExperiencePresentation] | None = None
    behavior_external_proof: bool = False
    behavior_policy_versions: tuple[MemoryDependency, ...] = ()
    # Diagnostic only, in RAM: no old presentation or content remains usable.
    closed_presentations: deque[str] = field(default_factory=lambda: deque(maxlen=_CLOSED_PRESENTATION_IDS))


class ExperienceReflection:
    """RAM-only consent/jobs; only approved memories and aggregate reservations reach disk."""

    def __init__(
        self, store: PersistentMemoryStore, extractor: ExperienceExtractor | None = None,
        inference_lane: asyncio.Lock | None = None, *, ttl_seconds: float = 15 * 60,
        timeout_seconds: float = 35, max_sessions: int = 16,
        automatic_debounce_seconds: float = 1.5, automatic_cooldown_seconds: float = 8,
        automatic_min_turns: int = 3,
        automatic_budget: ReflectionBudget | None = None,
        retriever: MemoryRetriever | None = None,
    ) -> None:
        if (
            ttl_seconds <= 0 or timeout_seconds <= 0 or max_sessions < 1 or automatic_debounce_seconds <= 0
            or automatic_cooldown_seconds < 0 or not 2 <= automatic_min_turns <= MAX_TURNS
        ):
            raise ValueError("Experience reflection bounds must be positive.")
        self._store = store
        self.behavior = BehaviorReflection(store)
        self._extractor = extractor
        self._lane = inference_lane if inference_lane is not None else asyncio.Lock()
        self._ttl = ttl_seconds
        self._timeout = timeout_seconds
        self._max_sessions = max_sessions
        self._automatic_budget = automatic_budget
        self._retriever = retriever
        self._automatic_debounce = automatic_debounce_seconds
        self._automatic_cooldown = automatic_cooldown_seconds
        self._automatic_min_turns = automatic_min_turns
        self._sessions: OrderedDict[str, _Session] = OrderedDict()

    def _live(self, session_id: str) -> _Session | None:
        session = self._sessions.get(session_id)
        if session is not None and monotonic() >= session.expiry:
            self.discard(session_id)
            return None
        return session

    def _touch(self, session_id: str, session: _Session) -> None:
        if session.timer is not None:
            session.timer.cancel()
        session.expiry = monotonic() + self._ttl
        self._sessions.move_to_end(session_id)
        try:
            session.timer = asyncio.get_running_loop().call_later(self._ttl, self._expire, session_id, session)
        except RuntimeError:
            session.timer = None

    def _expire(self, session_id: str, session: _Session) -> None:
        if self._sessions.get(session_id) is not session:
            return
        remaining = session.expiry - monotonic()
        if remaining > 0:
            session.timer = asyncio.get_running_loop().call_later(remaining, self._expire, session_id, session)
        else:
            self.discard(session_id)

    def capture_generation(self, session_id: str) -> str:
        session = self._live(session_id)
        if session is None:
            session = _Session(uuid4().hex, monotonic() + self._ttl)
            self._sessions[session_id] = session
            while len(self._sessions) > self._max_sessions:
                self.discard(next(iter(self._sessions)))
        self._touch(session_id, session)
        return session.generation

    def pause_review(self, session_id: str) -> None:
        """Stop the wider review window, without discarding the local behavior receipt."""
        session = self._live(session_id)
        if session is None:
            return
        self._clear_automatic_timer(session)
        self._cancel(session.job)
        session.job = None
        session.closed_presentations.extend(turn.turn_id for turn in session.turns)
        session.turns.clear()
        session.latest_request = None
        session.reviewed_signature = None
        session.reviewed_sequence = session.turn_sequence
        session.automatic_cue = None

    def pause_semantic_behavior(self, session_id: str) -> None:
        """Invalidate prior external eligibility without stopping automatic local learning."""
        session = self._live(session_id)
        if session is not None:
            session.behavior_external_proof = False
            session.behavior_policy_versions = ()
        self.behavior.invalidate_semantic(session_id)

    def pause_semantic_behavior_all(self) -> None:
        """A standing consent change cannot inherit prior outbound evidence authority."""
        for session in self._sessions.values():
            session.behavior_external_proof = False
            session.behavior_policy_versions = ()
        self.behavior.invalidate_semantic_all()

    def record(
        self, session_id: str, request_id: str, message: str, scene: Scene, performed: tuple[str, ...] = (), *,
        generation: str, observed: tuple[str, ...] = (),
        assistant_reply: str | None = None, selected: tuple[str, ...] = (), state_changes: tuple[str, ...] = (),
        assistant_dependencies: tuple[MemoryDependency, ...] = (),
        purpose: DialoguePurpose | None = None, selected_speed_percent: int | None = None,
        selected_gap_ms: int | None = None, selected_policy: tuple[str, ...] = (),
        allow_review: bool = True, allow_semantic_behavior: bool = False, allow_semantic_preferences: bool = False,
        applied_policy_versions: tuple[MemoryDependency, ...] = (),
    ) -> bool:
        session = self._live(session_id)
        if session is None or generation != session.generation:
            return False
        safe = 2 <= len(message.strip()) <= 1000 and len(message) <= 1000 and safe_user_text(message)
        presentation = ExperiencePresentation(
            turn_id=request_id, generated_reply=bool(assistant_reply), selected=safe_selection(selected),
            selected_speed_percent=selected_speed_percent, selected_gap_ms=selected_gap_ms,
            selected_policy=safe_selected_policy(selected_policy),
        )
        auto = self.behavior.automatic(session_id)
        external_behavior = allow_semantic_behavior and safe_semantic_turn(message)
        # An opted-in local learner gets exactly one typed preceding receipt.
        # No user or assistant text from a B-only turn enters a review window.
        if auto and (session.behavior_receipt is None or session.behavior_receipt[1].turn_id != request_id):
            self.behavior.observe(
                session_id, request_id, message, assistant_reply if safe else None, session.behavior_receipt,
                scene=scene, semantic_capture=external_behavior and session.behavior_external_proof,
                semantic_preferences=allow_semantic_preferences and safe_semantic_turn(message),
                previous_policies=session.behavior_policy_versions,
            )
            if session.behavior_receipt is not None:
                session.closed_presentations.append(session.behavior_receipt[1].turn_id)
            session.behavior_receipt = scene, presentation
            session.behavior_external_proof = external_behavior
            session.behavior_policy_versions = applied_policy_versions[:16] if external_behavior else ()
        elif not auto:
            if session.behavior_receipt is not None:
                session.closed_presentations.append(session.behavior_receipt[1].turn_id)
            session.behavior_receipt = None
            session.behavior_external_proof = False
            session.behavior_policy_versions = ()
        if not allow_review:
            self.pause_review(session_id)
            self._touch(session_id, session)
            return False
        if request_id != session.latest_request and all(turn.turn_id != request_id for turn in session.turns):
            # Keep the latest committed ticket even for excluded turns, without retaining their text.
            preceding = (
                session.latest_request
                if session.turns and session.turns[-1].turn_id == session.latest_request else None
            )
            session.latest_request = request_id
            last = session.turns[-1] if preceding else None
            if not auto:
                self.behavior.observe(
                    session_id, request_id, message if safe else "", assistant_reply if safe else None,
                    (last.scene, last.presentation) if last and last.presentation else None, scene=scene,
                )
            if safe:
                observed = safe_tags(observed)
                prior_observed = session.turns[-1].observed if session.turns else ()
                if session.interrupted:
                    state_changes += ("generation-interrupted",)
                    session.interrupted = False
                changes = safe_state_changes(state_changes)
                feedback = observe_owner_feedback(message, preceding)
                context = None
                share_delivery = bool(
                    session.settings.include_assistant
                    and (not assistant_reply or not may_contain_sensitive_text(assistant_reply))
                    and len(assistant_dependencies) <= MAX_ASSISTANT_DEPENDENCIES
                )
                if share_delivery and assistant_reply:
                    context = assistant_reply[:MAX_ASSISTANT_TURN_CHARS]
                if len(session.turns) == MAX_TURNS:
                    session.closed_presentations.append(session.turns[0].turn_id)
                session.turns.append(ExperienceTurn(
                    turn_id=request_id, message=message, scene=scene,
                    performed=safe_tags(performed), observed=observed, assistant_reply=context,
                    assistant_dependencies=assistant_dependencies if share_delivery else (),
                    purpose=purpose, feedback=feedback, delivery_shareable=share_delivery,
                    presentation=presentation.model_copy(update={"observed": observed, "state_changes": changes}),
                ))
                self._bound_turns(session)
                session.turn_sequence += 1
                session.latest_delivery_deadline = monotonic() + _DELIVERY_GRACE_SECONDS
                correction = {"correction", "explicit-correction"}.intersection(changes)
                if may_forget(message) or _CORRECTION.search(message) or correction:
                    session.automatic_cue = "explicit_correction"
                elif session.automatic_cue != "explicit_correction" and any(
                    item.target_turn_id and item.scope == "ongoing" and item.kind == "change_request"
                    for item in feedback
                ):
                    session.automatic_cue = "explicit_feedback"
                elif session.automatic_cue not in {"explicit_correction", "explicit_feedback"} and (
                    (_SHARED & set(observed)) - set(prior_observed) or "shared-focus-changed" in changes
                ):
                    session.automatic_cue = "shared_experience"
                self._queue_automatic(session_id, session)
        self._touch(session_id, session)
        return len(session.turns) >= 2

    @staticmethod
    def _bound_turns(session: _Session) -> None:
        while sum(len(turn.message) for turn in session.turns) > MAX_WINDOW_CHARS:
            session.closed_presentations.append(session.turns.popleft().turn_id)
        assistant_chars = sum(len(turn.assistant_reply or "") for turn in session.turns)
        for index, turn in enumerate(session.turns):
            if assistant_chars <= MAX_ASSISTANT_WINDOW_CHARS:
                break
            if turn.assistant_reply is not None:
                assistant_chars -= len(turn.assistant_reply)
                session.turns[index] = turn.without_assistant()

    def note_interruption(self, session_id: str, generation: str) -> None:
        """Remember only a boundary marker, never an aborted prompt or partial reply."""
        session = self._live(session_id)
        if session is not None and session.generation == generation:
            session.interrupted = True
            self.behavior.interrupt(session_id)

    def report_presentation(self, session_id: str, request_id: str, report: PresentationReport) -> bool:
        return self._receive_presentation(session_id, request_id, report) == "recorded"

    def _receive_presentation(
        self, session_id: str, request_id: str, report: PresentationReport,
    ) -> PresentationResult:
        session = self._live(session_id)
        if session is None:
            return "session_inactive"
        behavior_receipt = session.behavior_receipt
        accepted_for_behavior = bool(
            self.behavior.automatic(session_id) and behavior_receipt and behavior_receipt[1].turn_id == request_id
        )
        if accepted_for_behavior and behavior_receipt:
            scene, observed = behavior_receipt
            session.behavior_receipt = scene, observed.acknowledge(report)
        for index, turn in enumerate(session.turns):
            if turn.turn_id == request_id and turn.presentation is not None:
                presentation = turn.presentation.acknowledge(report)
                if presentation != turn.presentation:
                    session.turns[index] = turn.model_copy(update={"presentation": presentation})
                    if request_id == session.latest_request:
                        self._queue_automatic(session_id, session)
                return "recorded"
        if accepted_for_behavior:
            return "recorded"
        if behavior_receipt and behavior_receipt[1].turn_id == request_id:
            return "tracking_stopped"
        if request_id in session.closed_presentations:
            return "turn_superseded"
        return "turn_not_found"

    def enrich_events(self, session_id: str, request_id: str, tags: tuple[str, ...]) -> None:
        session = self._live(session_id)
        if session is None:
            return
        for index, turn in enumerate(session.turns):
            if turn.turn_id == request_id:
                session.turns[index] = turn.model_copy(update={"performed": safe_tags((*turn.performed, *tags))})
                break

    def settings(self, session_id: str) -> ExperienceSettings:
        session = self._live(session_id)
        return session.settings if session is not None else ExperienceSettings()

    @staticmethod
    def _clear_automatic_timer(session: _Session) -> None:
        if session.automatic_timer is not None:
            session.automatic_timer.cancel()
            session.automatic_timer = None

    def configure(self, session_id: str, settings: ExperienceSettings) -> ExperienceSettings:
        session = self._live(session_id)
        if session is None:
            if settings == ExperienceSettings():
                return settings
            self.capture_generation(session_id)
            session = self._sessions[session_id]
        prior = session.settings
        if settings == prior:
            self._touch(session_id, session)
            return settings
        self._clear_automatic_timer(session)
        if (
            prior.include_assistant != settings.include_assistant
            or prior.automatic_external != settings.automatic_external
            or prior.automatic != settings.automatic
        ):
            # Older in-flight turns cannot enter a newly opened consent window.
            session.generation = uuid4().hex
        if prior.include_assistant and not settings.include_assistant:
            for index, turn in enumerate(session.turns):
                session.turns[index] = turn.without_assistant()
        job = session.job
        if job is not None and (
            (job.view.trigger != "manual" and not settings.automatic)
            or (job.view.trigger != "manual" and job.request.allow_external and not settings.automatic_external)
            or (job.request.use_memory and prior.use_memory and not settings.use_memory)
            or (job.request.include_assistant and prior.include_assistant and not settings.include_assistant)
        ):
            self._cancel(job)
            session.reviewed_signature = None
        session.settings = settings
        # Automatic consent applies prospectively; don't schedule work based on earlier activity.
        if prior.automatic != settings.automatic:
            session.automatic_consent_sequence = session.turn_sequence
        if prior.automatic_external != settings.automatic_external:
            session.automatic_external_consent_sequence = session.turn_sequence
        session.reviewed_sequence = session.turn_sequence
        session.automatic_cue = None
        self._touch(session_id, session)
        return settings

    def latest(self, session_id: str) -> ExperienceJob | None:
        session = self._live(session_id)
        return session.job.view if session is not None and session.job is not None else None

    def _automatic_trigger(self, session: _Session) -> JobTrigger | None:
        unseen = session.turn_sequence - session.reviewed_sequence
        if not session.settings.automatic or len(self._automatic_turns(session)) < 2 or unseen < 1:
            return None
        if session.job is not None and (
            session.job.view.status in {"queued", "running"}
            or any(proposal.decision == "pending" for proposal in session.job.view.proposals)
        ):
            return None
        if session.automatic_cue is not None:
            return session.automatic_cue
        return "turn_threshold" if unseen >= self._automatic_min_turns else None

    @staticmethod
    def _automatic_turns(session: _Session, *, external: bool = False) -> tuple[ExperienceTurn, ...]:
        since = session.automatic_consent_sequence
        if external:
            since = max(since, session.automatic_external_consent_sequence)
        eligible = session.turn_sequence - since
        return tuple(session.turns)[-eligible:] if eligible > 0 else ()

    def _queue_automatic(self, session_id: str, session: _Session) -> None:
        self._clear_automatic_timer(session)
        if self._automatic_trigger(session) is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        cooldown = (session.automatic_since + self._automatic_cooldown - monotonic()
                    if session.automatic_since is not None else 0)
        session.automatic_timer = loop.call_later(
            max(self._automatic_debounce, cooldown), self._start_automatic, session_id, session,
        )

    def _start_automatic(self, session_id: str, session: _Session) -> None:
        if self._live(session_id) is not session:
            return
        session.automatic_timer = None
        trigger = self._automatic_trigger(session)
        if trigger is None or session.latest_request is None:
            return
        now = monotonic()
        remaining = session.latest_delivery_deadline - now
        if remaining > 0 and any(
            turn.presentation and turn.presentation.speech_delivery.pending
            for turn in self._automatic_turns(session)
        ):
            # The global reply stays responsive. Only background review can settle unfinished audio,
            # and even a missing/long playback acknowledgment cannot extend the latest turn's bound.
            loop = asyncio.get_running_loop()
            session.automatic_timer = loop.call_later(
                remaining, self._start_automatic, session_id, session,
            )
            return
        session.automatic_since = now
        opted_in = session.settings.automatic_external and len(self._automatic_turns(session, external=True)) >= 2
        self.start(session_id, ExperienceReviewRequest(
            request_id=session.latest_request, allow_external=opted_in, use_memory=session.settings.use_memory,
            include_assistant=session.settings.include_assistant,
        ), trigger=trigger)

    @staticmethod
    def _cancel(job: _Job | None) -> None:
        if job is None:
            return
        if job.task is not None and not job.task.done():
            job.task.cancel()
        job.view = job.view.model_copy(update={
            "status": "cancelled", "code": "cancelled", "proposals": (), "lookup_outcomes": (),
            "verification_changes": None, "verification_decisions": (),
        })

    def discard(self, session_id: str) -> None:
        self.behavior.discard(session_id)
        session = self._sessions.pop(session_id, None)
        if session is not None:
            if session.timer is not None:
                session.timer.cancel()
            self._clear_automatic_timer(session)
            self._cancel(session.job)

    def close(self) -> None:
        for session_id in tuple(self._sessions):
            self.discard(session_id)
        if self._automatic_budget is not None:
            self._automatic_budget.close()
            self._automatic_budget = None

    def start(
        self, session_id: str, request: ExperienceReviewRequest, *, trigger: JobTrigger = "manual",
    ) -> ExperienceJob:
        session = self._live(session_id)
        if session is None or session.latest_request != request.request_id:
            raise HTTPException(status_code=409, detail="experience_turn_stale")
        if trigger != "manual" and (
            not session.settings.automatic_external or len(self._automatic_turns(session, external=True)) < 2
        ):
            request = request.model_copy(update={"allow_external": False})
        if request.include_assistant and not session.settings.include_assistant:
            request = request.model_copy(update={"include_assistant": False})
        signature = (
            request.request_id, request.allow_external, request.use_memory, request.include_assistant,
            trigger == "manual",
        )
        if session.job is not None and session.reviewed_signature == signature:
            return session.job.view
        self._clear_automatic_timer(session)
        session.reviewed_sequence = session.turn_sequence
        session.automatic_cue = None
        self.enrich_events(session_id, request.request_id, request.performed)
        self._cancel(session.job)
        eligible_turns = (
            tuple(session.turns) if trigger == "manual"
            else self._automatic_turns(session, external=request.allow_external)
        )
        job = _Job(request, ExperienceJob(
            job_id=uuid4().hex, request_id=request.request_id, turn_count=len(eligible_turns),
            trigger=trigger, presentation=tuple(turn.presentation for turn in eligible_turns if turn.presentation),
        ))
        session.job = job
        session.reviewed_signature = signature
        if len(eligible_turns) < 2:
            job.view = job.view.model_copy(update={"status": "ready", "code": "insufficient_turns"})
        else:
            by_id = {turn.turn_id for turn in eligible_turns}
            turns = []
            for turn in eligible_turns:
                row = turn.for_review(include_assistant=request.include_assistant, use_memory=request.use_memory)
                feedback = tuple(
                    item if item.target_turn_id in by_id else item.model_copy(update={"target_turn_id": None})
                    for item in row.feedback
                )
                turns.append(row.model_copy(update={"feedback": feedback}))
            try:
                rows = self._store.active() if request.use_memory else ()
                if request.allow_external:
                    rows = tuple(row for row in rows if not is_local_visual_decision(row))
                if request.allow_external and self._retriever is not None:
                    job.discovery_versions = {
                        row.id: (row.revision, row.content_hash) for row in rows if safe_user_text(row.content)
                    }
                approved = relevant_approved(tuple(turns), rows)
                window = ExperienceWindow(turns=tuple(turns), approved=approved.references())
                job.task = asyncio.create_task(self._run(session_id, session, job, window, approved))
            except Exception:
                job.view = job.view.model_copy(update={"status": "failed", "code": "internal_error"})
        self._touch(session_id, session)
        return job.view

    async def _run(
        self, session_id: str, session: _Session, job: _Job, window: ExperienceWindow, approved: ApprovedMemorySnapshot,
    ) -> None:
        run = None
        locally_matched = 0
        try:
            job.view = job.view.model_copy(update={"status": "running"})
            window, approved = self._check_approved(window, approved)
            window = self._without_stale_assistant(window)
            proposals = await local_proposals(window, approved)
            code: JobCode | None = "local_only"
            if job.request.allow_external:
                result = await self._extract(session, job, window, approved)
                if not self._job_active(session, job):
                    return
                window, approved, output, code = result.window, result.approved, result.output, result.code
                if output is not None and session.latest_request != job.request.request_id:
                    # Keep the local immutable snapshot for review/rejection, never present a late
                    # model result as the latest learning advice after the owner has continued.
                    output = None
                    code = "turn_window_changed"
                run = job.view.model_run
                validated, narrowed = self._check_approved(window, approved)
                if len(validated.approved) != len(window.approved):
                    # Synthesis may have used a row even when it did not explicitly target it.
                    if isinstance(output, ExperienceExtraction):
                        run = output.run
                    proposals = await local_proposals(validated, narrowed)
                    window = validated
                    code = "approved_context_changed"
                elif output is not None and not self._assistant_sources_current(self._assistant_versions(window)):
                    # Data cannot be recalled from an already dispatched request. Decline every
                    # candidate from that request rather than learning from a removed source.
                    code = "approved_context_changed"
                elif output is not None:
                    if isinstance(output, ExperienceExtraction):
                        run = output.run
                    drafts = (
                        output.drafts if isinstance(output, (ExperienceExtraction, ExperienceModelOutput)) else output
                    )
                    proposals = merge_model_proposals(proposals, drafts, window)
                    if job.request.use_memory:
                        proposals, locally_matched = review_model_scope_matches(proposals, self._store)
                    job.model_context_versions = self._versions(window)
                    job.assistant_context_versions = self._assistant_versions(window)
            if session.job is not job or job.view.status == "cancelled":
                return
            proposals = tuple(
                proposal for proposal in proposals
                if (proposal.id, proposal.evidence[-1].turn_id) not in session.decisions
            )
            origin = {proposal.source for proposal in proposals}
            source: JobSource = "mixed" if origin == {"rules", "model"} else ("model" if "model" in origin else "rules")
            job.view = job.view.model_copy(update={
                "status": "ready", "proposals": proposals, "source": source, "model_run": run,
                "reviewed_approved_count": len(window.approved),
                "locally_matched_count": locally_matched,
                "code": code or (None if proposals else "no_candidates"),
            })
        except asyncio.CancelledError:
            raise
        except Exception:
            if session.job is job and job.view.status != "cancelled":
                job.view = job.view.model_copy(update={"status": "failed", "code": "internal_error"})
        finally:
            if self._sessions.get(session_id) is session and session.job is job:
                self._queue_automatic(session_id, session)

    @staticmethod
    def _versions(window: ExperienceWindow) -> dict[str, tuple[int, str]]:
        return {item.id: (item.revision, item.content) for item in window.approved}

    @staticmethod
    def _assistant_versions(window: ExperienceWindow) -> frozenset[MemoryDependency]:
        return frozenset(
            ref for turn in window.turns
            if turn.assistant_reply or (turn.presentation and turn.presentation.has_delivery_details)
            for ref in turn.assistant_dependencies
        )

    def _active_memory_versions(self) -> set[MemoryDependency]:
        return {(row.id, row.revision, row.content_hash) for row in self._store.active(include_behavior=True)}

    def _assistant_sources_current(self, versions: frozenset[MemoryDependency]) -> bool:
        return not versions or self._active_memory_versions().issuperset(versions)

    def _without_stale_assistant(self, window: ExperienceWindow) -> ExperienceWindow:
        if not self._assistant_versions(window):
            return window
        active = self._active_memory_versions()
        return window.model_copy(update={"turns": tuple(
            turn if active.issuperset(turn.assistant_dependencies) else turn.without_assistant()
            for turn in window.turns
        )})

    def _check_approved(
        self, window: ExperienceWindow, approved: ApprovedMemorySnapshot,
    ) -> tuple[ExperienceWindow, ApprovedMemorySnapshot]:
        versions = self._versions(window)
        valid = self._store.current_versions(versions)
        if valid == versions.keys():
            return window, approved
        # Don't replace old reviewed entries with unseen versions while a job is in progress.
        remaining = ApprovedMemorySnapshot(tuple(item for item in approved.rows if item.id in valid))
        return window.model_copy(update={"approved": remaining.references()}), remaining

    @staticmethod
    def _job_active(session: _Session, job: _Job) -> bool:
        if session.job is not job or job.view.status == "cancelled":
            return False
        return job.view.trigger == "manual" or (session.settings.automatic and session.settings.automatic_external)

    @staticmethod
    def _compact_external_window(window: ExperienceWindow) -> ExperienceWindow:
        turns = []
        for turn in window.turns:
            evidence = turn.presentation
            if evidence is not None and (len(evidence.speech) > 8 or len(evidence.voice) > 6):
                # Keep authoritative aggregate counts from the full receipt set. The last few
                # individual events are context only and may not include the matching start.
                evidence = evidence.model_copy(update={"speech": evidence.speech[-8:], "voice": evidence.voice[-6:]})
                turn = turn.model_copy(update={"presentation": evidence})
            turns.append(turn)
        return window.model_copy(update={"turns": tuple(turns)})

    async def _extract(
        self, session: _Session, job: _Job, window: ExperienceWindow, approved: ApprovedMemorySnapshot,
    ) -> _ReviewResult:
        base = _ReviewResult(window, approved)
        extractor = self._extractor
        if extractor is None:
            return replace(base, code="extractor_unavailable")
        if job.request.request_id in session.external_attempts:
            return replace(base, code="extractor_already_called")
        if self._lane.locked():
            return replace(base, code="extractor_busy")
        automatic = job.view.trigger != "manual"
        if automatic and session.automatic_external_attempts >= _MAX_AUTOMATIC_EXTERNAL_PER_SESSION:
            return replace(base, code="session_budget")
        budget = self._automatic_budget
        model = getattr(extractor, "model", None)
        agentic = (
            job.request.use_memory and self._retriever is not None and budget is not None
            and isinstance(extractor, AgenticExperienceExtractor) and model == budget.model
            and (not automatic or session.automatic_external_attempts + 1 < _MAX_AUTOMATIC_EXTERNAL_PER_SESSION)
            and bool(job.discovery_versions.keys() - {row.id for row in window.approved})
        )
        deadline = asyncio.get_running_loop().time() + self._timeout
        try:
            async with self._lane:
                if not self._job_active(session, job):
                    return replace(base, code="cancelled")
                outgoing = self._compact_external_window(window)
                outgoing = outgoing.model_copy(update={"allow_related_lookup": agentic})
                initial: ReflectionReservation | None = None
                if automatic or agentic:
                    if budget is None or not isinstance(model, str):
                        return replace(base, code="budget_unavailable")
                    initial = await asyncio.to_thread(
                        budget.reserve, model, len(outgoing.model_dump_json().encode("utf-8")),
                        allow_followup=agentic,
                    )
                    if initial.code != "reserved":
                        return replace(base, code=initial.code)
                    job.view = job.view.model_copy(update={"reserved_usd": initial.reserved_usd})
                if not self._job_active(session, job):
                    return replace(base, code="cancelled")
                if not self._still_current(outgoing):
                    return replace(base, code="approved_context_changed")
                if automatic:
                    session.automatic_external_attempts += 1
                session.external_attempts.append(job.request.request_id)
                job.view = job.view.model_copy(update={"external_attempts": 1})
                async with asyncio.timeout_at(deadline) as scope:
                    output = await extractor.extract(outgoing)
                    if scope.expired():
                        raise TimeoutError
                if isinstance(output, ExperienceExtraction):
                    job.view = job.view.model_copy(update={"model_run": output.run})
                primary = replace(base, output=output)
                if not agentic or budget is None or initial is None or not isinstance(
                    extractor, AgenticExperienceExtractor,
                ) or not isinstance(output, ExperienceExtraction) or not output.lookups:
                    return primary
                return await self._verify(session, job, primary, outgoing, extractor, output, budget, initial, deadline)
        except TimeoutError:
            return replace(base, code="extractor_timeout")
        except ReflectionModelFailure as error:
            job.view = job.view.model_copy(update={"model_failure": error.failure})
            return replace(base, code="extractor_failed")
        except Exception:
            return replace(base, code="extractor_failed")

    def _still_current(self, window: ExperienceWindow) -> bool:
        versions = self._versions(window)
        return (
            self._store.current_versions(versions) == versions.keys()
            and self._assistant_sources_current(self._assistant_versions(window))
        )

    def _before_next_stage(self, session: _Session, job: _Job, window: ExperienceWindow) -> JobCode | None:
        if not self._job_active(session, job):
            return "cancelled"
        if session.latest_request != job.request.request_id:
            return "turn_window_changed"
        return None if self._still_current(window) else "approved_context_changed"

    async def _verify(
        self, session: _Session, job: _Job, primary: _ReviewResult, outgoing: ExperienceWindow,
        extractor: AgenticExperienceExtractor, output: ExperienceExtraction, budget: ReflectionBudget,
        initial: ReflectionReservation, deadline: float,
    ) -> _ReviewResult:
        retriever = self._retriever
        if retriever is None:
            return primary
        try:
            async with asyncio.timeout_at(deadline) as scope:
                if code := self._before_next_stage(session, job, outgoing):
                    return replace(primary, output=None, code=code)
                outcomes: list[LookupOutcome] = []
                expanded, searches = await discover_approved_for_review(
                    outgoing, primary.approved, output.lookups, job.discovery_versions, self._store, retriever,
                    outcomes=outcomes,
                )
                job.view = job.view.model_copy(update={"lookup_count": searches, "lookup_outcomes": tuple(outcomes)})
                if code := self._before_next_stage(session, job, outgoing):
                    return replace(primary, output=None, code=code)
                if len(expanded.rows) == len(primary.approved.rows):
                    job.view = job.view.model_copy(update={"verification": "no_new_approved"})
                    return primary
                expanded_window = outgoing.model_copy(update={
                    "approved": expanded.references(), "allow_related_lookup": False,
                })
                if code := self._before_next_stage(session, job, expanded_window):
                    return replace(primary, output=None, code=code)
                review = ExperienceVerification(
                    window=expanded_window,
                    initial_drafts=grounded_review_drafts(output.drafts, outgoing)[:3],
                    lookup_outcomes=tuple(item for item in outcomes if item.status == "added"),
                )
                next_slot = await asyncio.to_thread(
                    budget.reserve_followup, extractor.model, len(review.model_dump_json().encode("utf-8")), initial,
                )
                if next_slot.code != "reserved":
                    job.view = job.view.model_copy(update={"verification": "budget"})
                    return replace(primary, output=None, code="verification_incomplete")
                job.view = job.view.model_copy(update={
                    "reserved_usd": round((initial.reserved_usd or 0) + (next_slot.reserved_usd or 0), 6),
                })
                if code := self._before_next_stage(session, job, expanded_window):
                    return replace(primary, output=None, code=code)
                if job.view.trigger != "manual":
                    session.automatic_external_attempts += 1
                job.view = job.view.model_copy(update={"external_attempts": 2})
                verified = await extractor.verify(review)
                if scope.expired():
                    raise TimeoutError
                job.view = job.view.model_copy(update={"verification_run": verified.run})
                if code := self._before_next_stage(session, job, expanded_window):
                    return replace(primary, output=None, code=code)
                resolution = adjudicate_verification(output.drafts, outgoing, verified.drafts, expanded_window)
                job.view = job.view.model_copy(update={
                    "verification": "completed",
                    "verification_changes": compare_verification(
                        output.drafts, outgoing, resolution.drafts, expanded_window,
                    ),
                    "verification_decisions": resolution.decisions,
                })
                return _ReviewResult(
                    expanded_window, expanded, ExperienceExtraction(drafts=resolution.drafts, run=output.run),
                )
        except TimeoutError:
            job.view = job.view.model_copy(update={"verification": "timeout"})
        except ReflectionModelFailure as error:
            job.view = job.view.model_copy(update={"verification": "failed", "model_failure": error.failure})
        except Exception:
            job.view = job.view.model_copy(update={"verification": "failed"})
        if code := self._before_next_stage(session, job, outgoing):
            return replace(primary, output=None, code=code)
        return replace(primary, output=None, code="verification_incomplete")

    def _find(self, session_id: str, job_id: str) -> tuple[_Session, _Job]:
        session = self._live(session_id)
        job = session.job if session is not None else None
        if session is None or job is None or job.view.job_id != job_id:
            raise HTTPException(status_code=404, detail="experience_job_not_found")
        return session, job

    def _pending(self, session_id: str, job_id: str, proposal_id: str) -> tuple[_Session, _Job, ExperienceProposal]:
        session, job = self._find(session_id, job_id)
        if job.view.status != "ready":
            raise HTTPException(status_code=409, detail="experience_job_not_ready")
        proposal = next((item for item in job.view.proposals if item.id == proposal_id), None)
        if proposal is None or proposal.decision != "pending":
            raise HTTPException(status_code=409, detail="experience_proposal_stale")
        return session, job, proposal

    @staticmethod
    def _decide(session: _Session, job: _Job, proposal: ExperienceProposal) -> None:
        session.decisions.append((proposal.id, proposal.evidence[-1].turn_id))
        job.view = job.view.model_copy(update={
            "proposals": tuple(proposal if item.id == proposal.id else item for item in job.view.proposals),
        })

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/api/dialogue/sessions/{session_id}/experience-reflection")

        @router.post("", status_code=202)
        async def begin(session_id: SessionId, body: ExperienceReviewRequest) -> ExperienceJob:
            return self.start(session_id, body)

        @router.get("/settings")
        async def settings(session_id: SessionId) -> ExperienceSettings:
            return self.settings(session_id)

        @router.put("/settings")
        async def configure(session_id: SessionId, body: ExperienceSettings) -> ExperienceSettings:
            return self.configure(session_id, body)

        @router.get("/latest")
        async def latest(session_id: SessionId) -> ExperienceJob | None:
            return self.latest(session_id)

        @router.get("/capabilities")
        async def capabilities(session_id: SessionId) -> dict[str, bool | int]:
            return {
                "automatic_external_available": (
                    self._automatic_budget is not None
                    and self._automatic_budget.model == getattr(self._extractor, "model", None)
                ),
                "automatic_external_max_per_session": _MAX_AUTOMATIC_EXTERNAL_PER_SESSION,
            }

        @router.post("/{request_id}/presentation", status_code=204)
        async def record_presentation(session_id: SessionId, request_id: TurnId, body: PresentationReport) -> Response:
            result = self._receive_presentation(session_id, request_id, body)
            if result != "recorded":
                raise HTTPException(status_code=404, detail=f"experience_presentation_{result}")
            return Response(status_code=204)

        @router.get("/{job_id}")
        async def review(session_id: SessionId, job_id: TurnId) -> ExperienceJob:
            return self._find(session_id, job_id)[1].view

        @router.delete("/{job_id}", status_code=204)
        async def cancel(session_id: SessionId, job_id: TurnId) -> Response:
            session, job = self._find(session_id, job_id)
            self._cancel(job)
            self._queue_automatic(session_id, session)
            return Response(status_code=204)

        @router.delete("", status_code=204)
        async def discard(session_id: SessionId) -> Response:
            self.discard(session_id)
            return Response(status_code=204)

        @router.post("/{job_id}/approve")
        async def approve(session_id: SessionId, job_id: TurnId, body: ExperienceApproval) -> dict[str, str]:
            session, job, proposal = self._pending(session_id, job_id, body.proposal_id)
            if session.latest_request != job.request.request_id:
                raise HTTPException(status_code=409, detail="experience_turn_stale")
            try:
                if proposal.source == "model" and (
                    self._store.current_versions(job.model_context_versions) != job.model_context_versions.keys()
                    or not self._assistant_sources_current(job.assistant_context_versions)
                ):
                    raise MemoryRevisionError("The reviewed model context has changed.")
                item = apply_proposal(
                    self._store, proposal, edited_content=body.edited_content, replace_id=body.replace_id,
                )
            except MemoryRevisionError as error:
                raise HTTPException(status_code=409, detail="experience_memory_changed") from error
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            self._decide(session, job, proposal.model_copy(update={"decision": "approved", "memory_id": item.id}))
            self._queue_automatic(session_id, session)
            return {"memory_id": item.id}

        @router.post("/{job_id}/reject")
        async def reject(session_id: SessionId, job_id: TurnId, body: ExperienceRejection) -> dict[str, str]:
            session, job, proposal = self._pending(session_id, job_id, body.proposal_id)
            self._decide(session, job, proposal.model_copy(update={"decision": "rejected"}))
            self._queue_automatic(session_id, session)
            return {"status": "rejected"}

        return router
