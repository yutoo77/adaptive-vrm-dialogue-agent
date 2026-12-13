"""A bounded, consented post-commit lane for semantic personalization."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Protocol

from app.automatic_preferences import save_explicit_preferences, unchanged_preferences
from app.behavior_reflection import BehaviorCapture, BehaviorReflection
from app.behavior_store import PreferenceAdmission
from app.openai_semantic_adaptation import SemanticAdaptationModelError
from app.persistent_memory import PersistentMemoryStore
from app.reflection_budget import ReflectionBudget
from app.semantic_adaptation import (
    AdaptationDraft,
    AdaptationInference,
    AdaptationVerification,
    AdaptationWindow,
    adaptation_verification_needed,
    validate_adaptation,
)
from app.semantic_memory import safe_semantic_turn

_SESSION_LIMIT = 16
_BACKLOG = 4


class AdaptationExtractor(Protocol):
    model: str

    async def infer(self, window: AdaptationWindow) -> AdaptationInference: ...

    async def verify(
        self, window: AdaptationWindow, drafts: tuple[AdaptationDraft, ...],
    ) -> AdaptationVerification: ...


@dataclass(slots=True)
class _Job:
    explicit: bool
    experience: bool
    turn_id: str
    expiry: asyncio.TimerHandle | None = None
    task: asyncio.Task[None] | None = None
    status: str = "queued"
    saved: int = 0
    queued: deque[_Pending] = field(default_factory=lambda: deque(maxlen=_BACKLOG))


@dataclass(frozen=True, slots=True)
class _Pending:
    window: AdaptationWindow
    capture: BehaviorCapture | None
    preference_admission: PreferenceAdmission | None
    enqueued_at: float
    authorized: Callable[[], bool] | None

    def current(self) -> bool:
        return self.authorized is None or self.authorized()


class SemanticAdaptationLearning:
    def __init__(
        self, store: PersistentMemoryStore, behavior: BehaviorReflection, extractor: AdaptationExtractor | None,
        budget: ReflectionBudget | None, lock: asyncio.Lock, inference_lane: asyncio.Lock,
        *, debounce: float = 1.2, timeout: float = 75, ttl: float = 115,
    ) -> None:
        self._store = store
        self._behavior = behavior
        self._extractor = extractor
        self._budget = budget
        self._lock = lock
        self._lane = inference_lane
        self._debounce = debounce
        self._timeout = timeout
        self._ttl = ttl
        self._jobs: OrderedDict[str, _Job] = OrderedDict()
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def available(self) -> bool:
        return bool(self._extractor and self._budget and self._budget.supports(self._extractor.model))

    def status(self, session_id: str) -> dict[str, str | int | bool]:
        job = self._jobs.get(session_id)
        return {"available": self.available, "status": job.status if job else "idle", "saved": job.saved if job else 0}

    def revoke(self, session_id: str) -> None:
        job = self._jobs.pop(session_id, None)
        if job is not None:
            if job.expiry:
                job.expiry.cancel()
            if job.task and not job.task.done():
                job.task.cancel()

    def revoke_all(self) -> None:
        for session_id in tuple(self._jobs):
            self.revoke(session_id)

    async def aclose(self) -> None:
        tasks = tuple(self._tasks)
        self.revoke_all()
        await asyncio.gather(*tasks, return_exceptions=True)

    def record(
        self, session_id: str, request_id: str, message: str, *, explicit: bool, experience: bool,
        capture: BehaviorCapture | None = None, quarantine: bool = False,
        authorized: Callable[[], bool] | None = None,
        preference_admission: PreferenceAdmission | None = None,
    ) -> None:
        if (
            not self.available or not (explicit or experience) or quarantine or not 2 <= len(message) <= 1000
            or not safe_semantic_turn(message) or (authorized is not None and not authorized())
        ):
            self.revoke(session_id)
            return
        pending = self._jobs.get(session_id)
        if pending and ((pending.explicit and not explicit) or (pending.experience and not experience)):
            self.revoke(session_id)
            pending = None
        captured = capture if experience and capture and (
            capture.feedback_turn, capture.session_id
        ) == (request_id, session_id) else None
        if not (explicit or captured):
            # Evaluation cannot authorize a write without a confirmed prior
            # presentation. An explicit preference need not mention a keyword.
            return
        window = AdaptationWindow(
            turn_id=request_id, message=message, previous=captured.previous if captured else None,
            explicit=explicit, experience=bool(captured),
        )
        # The foreground supplies its earlier snapshot, before generating the
        # response. Other callers entering this lane directly start here.
        admission = (preference_admission or self._store.behavior.admit_preference()) if explicit else None
        entry = _Pending(window, captured, admission, asyncio.get_running_loop().time(), authorized)
        if pending and pending.task and not pending.task.done():
            # No newly arrived chatter cancels an active, unrelated interpretation.
            # A bounded FIFO retains the newest backlog during bursts.
            if pending.turn_id != request_id and all(item.window.turn_id != request_id for item in pending.queued):
                pending.queued.append(entry)
            return
        self._dispatch(session_id, entry, explicit, experience)

    def _dispatch(
        self, session_id: str, pending: _Pending, explicit: bool, experience: bool,
        queued: deque[_Pending] | None = None,
    ) -> None:
        self.revoke(session_id)
        job = _Job(explicit=explicit, experience=experience, turn_id=pending.window.turn_id)
        if queued is not None:
            job.queued = queued
        self._jobs[session_id] = job
        while len(self._jobs) > _SESSION_LIMIT:
            self.revoke(next(iter(self._jobs)))
        task = asyncio.create_task(self._run(session_id, job, pending))
        job.task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(
        self, session_id: str, job: _Job, pending: _Pending,
    ) -> None:
        extractor, budget = self._extractor, self._budget
        if extractor is None or budget is None:
            return
        window, capture = pending.window, pending.capture

        def current() -> bool:
            if self._jobs.get(session_id) is not job:
                return False
            if not pending.current():
                job.status = "stale"
                return False
            return True

        def refresh_delivery() -> bool:
            nonlocal window, capture
            if capture is not None:
                latest = self._behavior.current_semantic_capture(capture)
                if latest is not capture:
                    capture = latest
                    window = window.model_copy(update={
                        "previous": capture.previous if capture else None,
                        "experience": capture is not None,
                    })
            if capture is None and not window.explicit:
                job.status = "stale"
                return False
            return True

        try:
            async with asyncio.timeout_at(pending.enqueued_at + self._ttl):
                await asyncio.sleep(self._debounce)
                # No network retry. On a local shared rate limit we can wait once without
                # holding an inference/autoplay/state lock or spending a request.
                for attempt in range(2):
                    async with self._lane, AsyncExitStack() as cleanup:
                        if not current() or not refresh_delivery():
                            return
                        review_model = getattr(extractor, "verification_model", extractor.model)
                        reservation = await budget.hold_chain(
                            extractor.model, len(window.model_dump_json().encode()), (("verify", review_model),),
                        )
                        cleanup.push_async_callback(asyncio.to_thread, budget.release_chain, reservation)
                        if not current() or not refresh_delivery():
                            return
                        if reservation.code == "reserved":
                            async with asyncio.timeout(self._timeout):
                                job.status = "reading"
                                initial = await extractor.infer(window)
                                if not current() or not refresh_delivery():
                                    return
                                verified = AdaptationVerification(accepted=())
                                if adaptation_verification_needed(window, initial.drafts, semantic_scope=True):
                                    size = len(window.model_dump_json().encode()) + sum(
                                        len(item.model_dump_json().encode()) for item in initial.drafts
                                    ) + 128
                                    followup = budget.take_stage(reservation, "verify", review_model, size)
                                    if not current() or not refresh_delivery():
                                        return
                                    if followup.code == "reserved":
                                        job.status = "verifying"
                                        verified = await extractor.verify(window, initial.drafts)
                                    else:
                                        job.status = followup.code
                            async with self._lock:
                                if not current() or not refresh_delivery():
                                    return
                                validated = validate_adaptation(
                                    window, initial.drafts, verified=verified.accepted, tentative=verified.tentative,
                                    semantic_scope=True,
                                )
                                if pending.preference_admission is not None and validated.preferences:
                                    fresh = unchanged_preferences(
                                        self._store, validated.preferences, pending.preference_admission,
                                    )
                                    if not fresh:
                                        job.status = "stale"
                                    notice = save_explicit_preferences(
                                        self._store, fresh, window.turn_id, preserve_manual=True,
                                        expected=pending.preference_admission,
                                    )
                                    job.saved += int(bool(notice and (
                                        "更新しました" in notice or "利用停止にしました" in notice
                                    )))
                                if capture is not None:
                                    job.saved += self._behavior.apply_semantic(
                                        capture, validated.feedback, validated.rollback,
                                    )
                                if job.saved:
                                    job.status = "saved"
                                elif job.status in {"reading", "verifying"}:
                                    job.status = "no_candidates"
                            return
                    job.status = reservation.code
                    if attempt or reservation.code != "rate_limited" or not reservation.retry_after_seconds:
                        return
                    await asyncio.sleep(max(.01, reservation.retry_after_seconds + .03))
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            job.status = "timeout"
        except SemanticAdaptationModelError as error:
            job.status = error.code
        except Exception:
            job.status = "failed"
        finally:
            job.task = None
            while self._jobs.get(session_id) is job and job.queued:
                entry = job.queued.popleft()
                if asyncio.get_running_loop().time() - entry.enqueued_at < self._ttl and entry.current():
                    self._dispatch(session_id, entry, job.explicit, job.experience, job.queued)
                    break
            if self._jobs.get(session_id) is job:
                job.expiry = asyncio.get_running_loop().call_later(self._ttl, self.revoke, session_id)
