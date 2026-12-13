"""Opted-in post-commit memory reflection. Raw windows live only in RAM."""

from __future__ import annotations

import asyncio
import re
from collections import OrderedDict, deque
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Protocol

from app.experience_evidence import ExperienceTurn
from app.experience_proposals import relevant_approved
from app.longitudinal_memory import MemorySourceRef
from app.memory_hypothesis import is_hypothesis
from app.memory_relevance import sparse_scores
from app.memory_retrieval import MemoryRetriever
from app.openai_semantic_memory import (
    SemanticLookup,
    SemanticMemoryExtraction,
    SemanticMemoryModelError,
    SemanticMemoryRef,
    SemanticMemoryReview,
    SemanticMemoryVerification,
    SemanticMemoryWindow,
)
from app.persistent_memory import PersistentMemory, PersistentMemoryStore, RetiredWish, normalize_for_retrieval
from app.reflection_budget import ReflectionBudget
from app.semantic_memory import (
    MAX_SEMANTIC_TURNS,
    MAX_SEMANTIC_WINDOW_CHARS,
    AdoptedDecisionAnchor,
    SemanticMemoryDraft,
    SemanticMemoryWriter,
    SemanticTurn,
    decision_changed_after,
    is_adopted_reason,
    is_reason_correctable_decision,
    safe_semantic_turn,
    semantic_decision_source,
    shared_decision_parts,
)
from app.shared_decision_recall import is_local_visual_decision

_MAX_SESSIONS = 16
_TURN_WINDOW = 5
_RECORDS = 8
_TTL = 600.0
_MAX_RETIRED_SCOPES = 256
_MAX_MUTATIONS = 128
_COOLDOWN = 12.0
_WITHHELD = re.compile(
    r"残さないで|覚え(?:ないで|なくて)|記憶しない|保存しない|内緒|オフレコ|忘れて|記憶を消|記憶を削除",
)
_SMALL_TALK = re.compile(r"(?:うん|そうだね|そうなんだ|ありがとう|こんにちは|こんばんは|おやすみ)[。!！\s]*")
_LATE_RETRACTION = re.compile(
    r"違|ちゃう|撤回|訂正|(?:じゃ|では)なく|(?:じゃ|では)な(?:い|かった)|"
    r"冗談|取り消|なしに|やめ|やっぱ|さっきの|今のは|先ほどの|そういう意味|(?:で|して)ない"
)


class SemanticExtractor(Protocol):
    model: str

    async def extract(self, window: SemanticMemoryWindow) -> SemanticMemoryExtraction: ...
    async def verify(self, review: SemanticMemoryReview) -> SemanticMemoryVerification: ...


def select_comparisons(
    store: PersistentMemoryStore, turns: tuple[SemanticTurn, ...],
) -> tuple[dict[str, PersistentMemory], dict[str, PersistentMemory]]:
    recent = tuple(normalize_for_retrieval(turn.message) for turn in reversed(turns))
    hypotheses = tuple(row for row in store.list(limit=500) if is_hypothesis(row) and row.enabled)
    eligible = {
        row.id: row for row in (*store.active(limit=500, include_historical=True), *hypotheses)
        if row.adaptation is None and not row.lineage and not is_local_visual_decision(row) and (
            row.timeline.attribute != "shared_decision" or semantic_decision_source(row)
        )
        and all(safe_semantic_turn(part) and not _WITHHELD.search(part) for part in (
            row.content, row.timeline.topic, row.timeline.attribute, row.timeline.scope,
        ) if part)
    }
    exact = [
        row for row in eligible.values()
        if any(
            len(label) >= 3 and any(label in text for text in recent)
            for label in (
                normalize_for_retrieval(row.timeline.topic or ""),
                *(normalize_for_retrieval(field.removeprefix("本人が確認した理由："))
                  for field in row.content.split("。 ")
                  if row.timeline.attribute == "shared_decision" and field.startswith("本人が確認した理由：")),
            )
        )
    ]
    reflected = tuple(ExperienceTurn(turn_id=row.turn_id, message=row.message, scene="general") for row in turns)
    ranked = relevant_approved(reflected, tuple(eligible.values())).rows
    guesses = sorted(
        (row for row in hypotheses if row.id in eligible),
        key=lambda row: max(
            (sparse_scores(turn.message, (row,)).get(row.id, 0) for turn in turns), default=0.0,
        ),
        reverse=True,
    )
    ordinary = tuple(dict.fromkeys(row.id for row in (*exact, *ranked) if not is_hypothesis(row)))
    initial = {key: eligible[key] for key in ordinary[:4]}
    # Small recent hypothesis index even when words differ; additional search
    # remains bounded. Never reduce the ordinary comparison quota.
    initial.update({row.id: row for row in guesses[:2]})
    return eligible, initial


def comparison_refs(
    store: PersistentMemoryStore, offered: dict[str, PersistentMemory], drafts: tuple[SemanticMemoryDraft, ...] = (),
) -> tuple[SemanticMemoryRef, ...]:
    hypothesis_targets = {row.target_id for row in drafts if row.claim == "inference"}
    now = store.clock_now()
    refs = []
    for row in offered.values():
        expired = bool(is_hypothesis(row) and row.timeline.expires_at and row.timeline.expires_at <= now)
        evidence = row.automatic_evidence
        witnesses = tuple(signal.quote for signal in evidence.signals) if (
            row.id in hypothesis_targets and is_hypothesis(row) and not expired and evidence
        ) else ()
        refs.append(SemanticMemoryRef.from_record(row, hypothesis_witnesses=witnesses, expired_hypothesis=expired))
    return tuple(refs)


async def expand_comparisons(
    retriever: MemoryRetriever, turns: tuple[SemanticTurn, ...], lookups: tuple[SemanticLookup, ...],
    eligible: dict[str, PersistentMemory], offered: dict[str, PersistentMemory],
) -> tuple[str, ...]:
    """Search only for a uniquely grounded owner quote; the model cannot pick unchecked records."""
    texts = {turn.turn_id: turn.message for turn in turns}
    added: list[str] = []
    seen_queries: set[str] = set()
    for lookup in lookups[:2]:
        quote = lookup.anchor.quote
        if not 8 <= len(quote) <= 180 or texts.get(lookup.anchor.turn_id, "").count(quote) != 1:
            continue
        query_key = normalize_for_retrieval(quote)
        if not query_key or query_key in seen_queries:
            continue
        seen_queries.add(query_key)
        retrieved = await retriever.retrieve(quote, limit=4)
        # Dialogue recall can suppress searches phrased as ordinary remarks. For
        # comparison only, try a bounded sparse fallback, including old states.
        outstanding = tuple(row for key, row in eligible.items() if key not in offered)
        sparse = sparse_scores(quote, outstanding)
        hypothesis_rows = tuple(row for row in outstanding if is_hypothesis(row))[:12]
        dense = await retriever.bounded_semantic_scores(quote, hypothesis_rows)
        ranked = (
            *(hit.id for hit in retrieved.hits if hit.id in eligible and hit.revision == eligible[hit.id].revision),
            *(key for (key, _), score in sorted(dense.items(), key=lambda pair: -pair[1])
              if score >= max(.55, retriever.dense_threshold)),
            *(key for key, score in sorted(sparse.items(), key=lambda pair: -pair[1]) if score >= .32),
        )
        fresh = tuple(key for key in dict.fromkeys(ranked) if key not in offered)
        for key in fresh[:2]:
            if len(offered) < _RECORDS:
                offered[key] = eligible[key]
                added.append(key)
    return tuple(added)


def _late_allows(draft: SemanticMemoryDraft, turns: tuple[SemanticTurn, ...]) -> bool:
    """A verified addition needn't expire for unrelated chat. Revisions require a current review."""
    substantial = tuple(turn.message for turn in turns if not _SMALL_TALK.fullmatch(turn.message))
    if not substantial:
        return True
    if draft.operation != "create":
        return False
    if draft.shared_decision is not None and decision_changed_after(draft, substantial):
        return False
    material = tuple(
        term for value in (draft.topic, draft.value, draft.context or "", *shared_decision_parts(draft))
        if len(term := normalize_for_retrieval(value)) >= 2
    )
    return not any(
        _LATE_RETRACTION.search(message)
        or any(term in normalize_for_retrieval(message) for term in material)
        for message in substantial
    )


def _related_change(draft: SemanticMemoryDraft, rows: tuple[PersistentMemory, ...]) -> bool:
    """Compare relevant topics and evidence, never use a changed row as model evidence."""
    topic = normalize_for_retrieval(draft.topic)
    anchors = (draft.topic, *(ref.quote for ref in draft.evidence))
    for row in rows:
        if row.id == draft.target_id:
            return True
        known = normalize_for_retrieval(row.timeline.topic or "")
        if topic and known and (topic == known or min(len(topic), len(known)) >= 3 and (
            topic in known or known in topic
        )):
            return True
        # Manual/legacy entries can have no structured topic. This is a
        # conservative conflict veto, not a substitute for semantic retrieval.
        if len(topic) >= 3 and topic in normalize_for_retrieval(row.content):
            return True
        if any(sparse_scores(anchor, (row,)).get(row.id, 0) >= .78 for anchor in anchors):
            return True
    return False


def _conflict_axis(draft: SemanticMemoryDraft, row: PersistentMemory) -> bool:
    """Cheap structural shortlist, not a test for topic identity."""
    if draft.claim == "inference":
        return is_hypothesis(row) and row.timeline.scope in (None, draft.attribute)
    if is_hypothesis(row):
        return False
    return row.facet == draft.facet or (
        row.timeline.attribute is not None
        and normalize_for_retrieval(row.timeline.attribute) == normalize_for_retrieval(draft.attribute)
    )


def _row_revision(row: PersistentMemory) -> tuple[str, int, str]:
    return row.id, row.revision, row.content_hash


@dataclass(slots=True)
class _Lane:
    shared_scope: str | None = None  # Local revocation/generation identity; never serialized.
    turns: list[SemanticTurn] = field(default_factory=list)
    unprocessed: int = 0
    opened_at: float = 0
    last_dispatch: float | None = None
    task: asyncio.Task[None] | None = None
    expiry: asyncio.TimerHandle | None = None
    status: str = "collecting"
    authorized: Callable[[], bool] | None = None
    turn_epochs: dict[str, int] = field(default_factory=dict)
    adopted_decisions: dict[str, MemorySourceRef] = field(default_factory=dict)
    late_epochs: dict[str, int] = field(default_factory=dict)
    saved: int = 0
    wait_until: float = 0
    deferred: bool = False
    late: list[SemanticTurn] = field(default_factory=list)
    tracking_late: bool = False
    overflowed: bool = False
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    batches: int = 0
    drafts_count: int = 0
    decision_candidates: int = 0
    verified_count: int = 0
    verify_called: bool = False
    disposition: str = "pending"


class SemanticMemoryLearning:
    def __init__(
        self, store: PersistentMemoryStore, retriever: MemoryRetriever, extractor: SemanticExtractor | None,
        budget: ReflectionBudget | None, lock: asyncio.Lock, inference_lane: asyncio.Lock,
        *, debounce: float = 1.8, cooldown: float = _COOLDOWN, timeout: float = 75, single_turn_delay: float = 6,
    ) -> None:
        self._store = store
        self._retriever = retriever
        self._extractor = extractor
        self._budget = budget
        self._lock = lock
        self._inference_lane = inference_lane
        self._debounce = debounce
        self._cooldown = cooldown
        self._timeout = timeout
        self._single_turn_delay = single_turn_delay
        self._sessions: OrderedDict[str, _Lane] = OrderedDict()
        self._retired_scopes: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._writer = SemanticMemoryWriter(store)
        self._tasks: set[asyncio.Task[None]] = set()
        self._mutation_epoch = 0
        self._mutations: deque[tuple[int, tuple[PersistentMemory, ...], frozenset[RetiredWish]]] = deque(
            maxlen=_MAX_MUTATIONS,
        )

    @property
    def available(self) -> bool:
        return self._extractor is not None and self._budget is not None

    @property
    def mutation_epoch(self) -> int:
        return self._mutation_epoch

    def memory_changed(self, *rows: PersistentMemory | None) -> None:
        affected = tuple(row for row in rows if row is not None and row.adaptation is None)
        # A parallel writer might still be evaluating the very same wish
        # after its typed policy has been removed. Keep only a local veto,
        # never pass the deleted policy or quote back to semantic matching.
        wishes = frozenset(
            RetiredWish.from_quote(signal.request_id, signal.quote)
            for row in rows if row and row.adaptation and row.automatic_evidence
            and row.automatic_evidence.origin == "owner_adaptation"
            for signal in row.automatic_evidence.signals
        )
        if affected or wishes:
            self._mutation_epoch += 1
            self._mutations.append((self._mutation_epoch, affected, wishes))

    def _changes_allow(
        self, draft: SemanticMemoryDraft, evidence_epochs: dict[str, int], turns: list[SemanticTurn],
    ) -> bool:
        issued = min((evidence_epochs.get(ref.turn_id, -1) for ref in draft.evidence), default=-1)
        if issued < 0 or self._mutations and issued < self._mutations[0][0] - 1:
            return False
        messages = {turn.turn_id: turn.message for turn in turns}
        for epoch, rows, wishes in self._mutations:
            if epoch <= issued:
                continue
            if _related_change(draft, rows) or any(
                ref.turn_id == wish.turn_id and (
                    RetiredWish.from_quote(ref.turn_id, ref.quote) == wish
                    or wish.covers(messages.get(ref.turn_id, ""), ref.quote, draft.value)
                )
                for wish in wishes for ref in draft.evidence
            ):
                return False
        return True

    def _candidate_changes(
        self, draft: SemanticMemoryDraft, evidence_epochs: dict[str, int],
        after_dispatch: tuple[PersistentMemory, ...],
    ) -> dict[tuple[str, int, str], PersistentMemory]:
        issued = min((evidence_epochs.get(ref.turn_id, -1) for ref in draft.evidence), default=-1)
        rows = (
            *after_dispatch,
            *(row for epoch, affected, _ in self._mutations if epoch > issued for row in affected),
        )
        return {_row_revision(row): row for row in rows if _conflict_axis(draft, row)}

    def status(self, session_id: str) -> dict[str, str | int | bool]:
        state = self._sessions.get(session_id)
        return {
            "available": self.available, "status": state.status if state else "idle",
            "saved": state.saved if state else 0,
            **({
                "diagnostic_batch": state.batches,
                "diagnostic_extracted": state.drafts_count,
                "diagnostic_decision_candidates": state.decision_candidates,
                "diagnostic_verified": state.verified_count,
                "diagnostic_verify_called": state.verify_called,
                "diagnostic_disposition": state.disposition,
            } if state is not None and state.shared_scope is not None else {}),
        }

    def revoke(self, session_id: str) -> None:
        lane = self._sessions.pop(session_id, None)
        if lane:
            if lane.expiry:
                lane.expiry.cancel()
            if lane.task and not lane.task.done():
                lane.task.cancel()

    def _prune_retired_scopes(self, now: float) -> None:
        while self._retired_scopes:
            expiry = next(iter(self._retired_scopes.values()))
            if expiry > now and len(self._retired_scopes) <= _MAX_RETIRED_SCOPES:
                break
            self._retired_scopes.popitem(last=False)

    def shared_scope_allowed(self, session_id: str, scope: str) -> bool:
        self._prune_retired_scopes(asyncio.get_running_loop().time())
        return (session_id, scope) not in self._retired_scopes

    def revoke_scope(self, session_id: str, scope: str) -> None:
        """Retire the old share even if its dialogue HTTP request arrives after DELETE."""
        now = asyncio.get_running_loop().time()
        key = (session_id, scope)
        self._retired_scopes[key] = now + _TTL
        self._retired_scopes.move_to_end(key)
        self._prune_retired_scopes(now)
        lane = self._sessions.get(session_id)
        if lane is not None and lane.shared_scope == scope:
            self.revoke(session_id)

    def stop(self, session_id: str) -> None:
        lane = self._sessions.get(session_id)
        if lane is not None and lane.shared_scope is not None:
            self.revoke_scope(session_id, lane.shared_scope)
        self.revoke(session_id)

    def align_scope(self, session_id: str, shared_scope: str | None, *, authorized: bool) -> None:
        # Clear the old window at admission, not after the next reply. A stale
        # retry for an already-retired target may not cancel a newer window.
        if shared_scope is not None and not self.shared_scope_allowed(session_id, shared_scope):
            return
        lane = self._sessions.get(session_id)
        if lane is not None and lane.shared_scope != shared_scope and lane.shared_scope is not None:
            self.revoke_scope(session_id, lane.shared_scope)
        elif lane is not None and (lane.shared_scope != shared_scope or not authorized):
            self.revoke(session_id)

    def revoke_all(self) -> None:
        for name in tuple(self._sessions):
            self.revoke(name)

    async def aclose(self) -> None:
        tasks = tuple(self._tasks)
        self.revoke_all()
        await asyncio.gather(*tasks, return_exceptions=True)

    def record(
        self, session_id: str, request_id: str, message: str, *, enabled: bool, quarantine: bool = False,
        shared_scope: str | None = None, authorized: Callable[[], bool] | None = None,
        admitted_epoch: int | None = None,
        adopted_decision: MemorySourceRef | None = None,
    ) -> None:
        if shared_scope is not None and not self.shared_scope_allowed(session_id, shared_scope):
            return
        self.align_scope(session_id, shared_scope, authorized=enabled and not quarantine)
        if not enabled or not self.available or quarantine or (authorized is not None and not authorized()) or (
            not 1 <= len(message) <= 1000
        ) or (
            not safe_semantic_turn(message) or _WITHHELD.search(message)
        ):
            self.revoke(session_id)
            return
        now = asyncio.get_running_loop().time()
        for name, previous in tuple(self._sessions.items()):
            if now - previous.opened_at >= _TTL:
                self.revoke(name)
        previous = self._sessions.get(session_id)
        if previous is not None and previous.authorized is not None and not previous.authorized():
            self.revoke(session_id)
        state = self._sessions.setdefault(
            session_id, _Lane(shared_scope=shared_scope, opened_at=now, authorized=authorized),
        )
        self._sessions.move_to_end(session_id)
        while len(self._sessions) > _MAX_SESSIONS:
            self.revoke(next(iter(self._sessions)))
        # Even a short later statement can negate older evidence. Keep it as
        # context, but never start a model request on acknowledgements alone.
        signal = (len(message) >= 8 or _LATE_RETRACTION.search(message) is not None) and (
            _SMALL_TALK.fullmatch(message) is None
        )
        if state.expiry is None:
            state.expiry = asyncio.get_running_loop().call_at(state.opened_at + _TTL, self.revoke, session_id)
        turn = SemanticTurn(turn_id=request_id, message=message, recorded_at=self._store.clock_now())
        epoch = self._mutation_epoch if admitted_epoch is None else admitted_epoch
        state.turns.append(turn)
        state.turn_epochs[request_id] = epoch
        if adopted_decision is not None and shared_scope is None:
            state.adopted_decisions[request_id] = adopted_decision
        if state.tracking_late:
            if len(state.late) >= MAX_SEMANTIC_TURNS:
                state.overflowed = True
            else:
                state.late.append(turn)
                state.late_epochs[request_id] = epoch
        while len(state.turns) > _TURN_WINDOW or (
            sum(len(turn.message) for turn in state.turns) > MAX_SEMANTIC_WINDOW_CHARS
        ):
            old = state.turns.pop(0).turn_id
            state.turn_epochs.pop(old)
            state.adopted_decisions.pop(old, None)
        state.unprocessed += int(signal)
        if state.unprocessed >= 2 or signal and (len(message) >= 80 or adopted_decision is not None):
            state.wake.set()
            if state.status == "collecting":
                state.status = "queued"
        if state.task is None and signal:
            self._schedule(session_id, state)

    def _schedule(self, session_id: str, state: _Lane) -> None:
        if not state.turns or not state.unprocessed:
            return
        task = asyncio.create_task(self._run(session_id, state))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        state.task = task

    def _current(self, session_id: str, state: _Lane) -> bool:
        return self._sessions.get(session_id) is state and (
            asyncio.get_running_loop().time() - state.opened_at < _TTL
        ) and (state.authorized is None or state.authorized())

    def _provided_is_current(self, offered: dict[str, PersistentMemory]) -> bool:
        versions = {key: (row.revision, row.content) for key, row in offered.items() if not is_hypothesis(row)}
        if self._store.current_versions(versions, include_historical=True) != versions.keys():
            return False
        return all(
            (current := self._store.get(row.id)) is not None and current.enabled
            and (current.revision, current.content_hash) == (row.revision, row.content_hash)
            for row in offered.values() if is_hypothesis(row)
        )

    def _changed_rows(self, before: dict[str, PersistentMemory]) -> tuple[PersistentMemory, ...]:
        after = {row.id: row for row in self._store.list(limit=500)}
        return tuple(row for key in before.keys() | after.keys()
                     if key not in before or key not in after or before[key].revision != after[key].revision
                     for row in (before.get(key), after.get(key)) if row is not None and row.adaptation is None)

    async def _run(self, session_id: str, state: _Lane) -> None:
        admitted = False
        try:
            if not state.wake.is_set() and not state.deferred:
                try:
                    await asyncio.wait_for(state.wake.wait(), timeout=self._single_turn_delay)
                except TimeoutError:
                    pass
            now = asyncio.get_running_loop().time()
            resume = max(state.wait_until, (state.last_dispatch + self._cooldown) if state.last_dispatch else 0)
            await asyncio.sleep(max(self._debounce, resume - now))
            extractor = self._extractor
            budget = self._budget
            if extractor is None or budget is None or not self._current(session_id, state):
                return
            state.status = "queued"
            async with asyncio.timeout(self._timeout), self._inference_lane, AsyncExitStack() as cleanup:
                admitted = True
                state.batches += 1
                state.drafts_count = state.decision_candidates = state.verified_count = 0
                state.verify_called = False
                state.disposition = "pending"
                count = state.unprocessed
                state.unprocessed = 0
                state.wake.clear()
                turns = tuple(state.turns)
                if not turns or not self._current(session_id, state):
                    return
                baseline = {row.id: row for row in self._store.list(limit=500)}
                evidence_epochs = state.turn_epochs.copy()
                state.tracking_late = True
                shared_owner_text = state.shared_scope is not None
                # The share opt-in covers only these owner utterances. Don't
                # attach even already-stored records or run external lookups.
                candidates, offered = ({}, {}) if shared_owner_text else select_comparisons(self._store, turns)
                source = state.adopted_decisions.get(turns[-1].turn_id) if not shared_owner_text else None
                target = self._store.get(source.id) if source else None
                anchor = None
                if (source is not None and target is not None and target.enabled
                        and (target.revision, target.content_hash) == (source.revision, source.content_hash)
                        and is_reason_correctable_decision(target)
                        and source.id in self._store.current_versions({source.id: (source.revision, target.content)},
                                                                       include_historical=True)):
                    anchor = AdoptedDecisionAnchor(id=source.id, revision=source.revision, turn_id=turns[-1].turn_id)
                    # Even ordinary owner-text records are not copied into the
                    # external request for a contextual reason correction.
                    candidates.pop(source.id, None)
                    offered.pop(source.id, None)
                if anchor is None:
                    source = None
                window = SemanticMemoryWindow(
                    turns=turns, memories=comparison_refs(self._store, offered),
                    allow_lookup=bool(candidates.keys() - offered.keys()),
                    shared_owner_text=shared_owner_text,
                    adopted_decision=anchor, adopted_decision_source=source,
                )
                rebuild = getattr(extractor, "rebuild", None)
                model_for = getattr(extractor, "model_for", lambda _stage: extractor.model)
                plan = (
                    (("rebuild", model_for("rebuild")), ("verify", model_for("verify")))
                    if rebuild and window.allow_lookup else (("verify", model_for("verify")),)
                )
                state.status = "reading"
                reservation = await budget.hold_chain(
                    model_for("extract"), len(window.model_dump_json().encode()), plan,
                )
                if reservation.code != "reserved":
                    state.status = reservation.code
                    if reservation.code == "rate_limited" and reservation.retry_after_seconds and not state.deferred:
                        # No provider call was made; keep the batch for one local deferral.
                        state.deferred = True
                        state.wait_until = asyncio.get_running_loop().time() + reservation.retry_after_seconds + .05
                        state.unprocessed += count
                    return
                cleanup.push_async_callback(asyncio.to_thread, budget.release_chain, reservation)
                state.deferred = False
                state.wait_until = 0
                state.last_dispatch = asyncio.get_running_loop().time()
                if not self._current(session_id, state) or not self._provided_is_current(offered):
                    state.status = "stale"
                    return
                initial_output = await extractor.extract(window)
                state.drafts_count = len(initial_output.drafts)
                if not self._current(session_id, state) or not self._provided_is_current(offered):
                    state.status = "stale"
                    return
                added = await expand_comparisons(
                    self._retriever, turns, initial_output.lookups, candidates, offered,
                ) if window.allow_lookup and initial_output.lookups else ()
                if not self._current(session_id, state) or not self._provided_is_current(offered):
                    state.status = "stale"
                    return
                comparison = SemanticMemoryWindow(
                    turns=turns, memories=comparison_refs(self._store, offered),
                    allow_lookup=False,
                    shared_owner_text=shared_owner_text,
                    adopted_decision=anchor, adopted_decision_source=source,
                )
                drafts = tuple(
                    draft for draft in initial_output.drafts
                    if not shared_owner_text or draft.claim == "owner_decision" and draft.operation == "create"
                )
                state.decision_candidates = len(drafts)
                if added and rebuild:
                    state.status = "rebuilding"
                    search_reservation = budget.take_stage(
                        reservation, "rebuild", model_for("rebuild"),
                        len(comparison.model_dump_json().encode())
                        + sum(len(draft.model_dump_json().encode()) for draft in drafts) + 1024,
                    )
                    if search_reservation.code != "reserved":
                        state.status = search_reservation.code
                        return
                    if not self._current(session_id, state) or not self._provided_is_current(offered):
                        state.status = "stale"
                        return
                    drafts = (await rebuild(comparison, drafts, matched_ids=added)).drafts
                if not drafts:
                    state.status = "no_candidates"
                    state.disposition = "no_decision_candidates" if initial_output.drafts else "no_proposals"
                    return
                # Permit the verifier to see later context without changing the
                # extractor's evidence. Any tail that cannot fit is gated below.
                review_turns = list(turns)
                reviewed = 0
                used_chars = sum(len(turn.message) for turn in turns)
                for tail in state.late:
                    if (
                        len(review_turns) >= MAX_SEMANTIC_TURNS
                        or used_chars + len(tail.message) > MAX_SEMANTIC_WINDOW_CHARS
                    ):
                        break
                    review_turns.append(tail)
                    evidence_epochs[tail.turn_id] = state.late_epochs[tail.turn_id]
                    used_chars += len(tail.message)
                    reviewed += 1
                review_anchor = anchor if not state.late else None
                review = SemanticMemoryReview(
                    window=comparison.model_copy(update={
                        "turns": tuple(review_turns), "memories": comparison_refs(self._store, offered, drafts),
                        "adopted_decision": review_anchor,
                        "adopted_decision_source": source if review_anchor else None,
                    }),
                    drafts=drafts,
                )
                state.status = "verifying"
                followup = budget.take_stage(
                    reservation, "verify", model_for("verify"), len(review.model_dump_json().encode()),
                )
                if followup.code != "reserved":
                    state.status = followup.code
                    return
                if not self._current(session_id, state) or not self._provided_is_current(offered):
                    state.status = "stale"
                    return
                verified = await extractor.verify(review)
                state.verified_count = len(verified.accepted)
                # Presence of a provider run distinguishes model rejection
                # from all proposals being removed before an external call.
                state.verify_called = verified.run is not None
                # Changed/deleted candidates are not sent back to the external
                # model. Check aliases on-device, then close the await/write
                # race under the same lock as memory mutations.
                reviewed_changes: dict[int, set[tuple[str, int, str]]] = {}
                alias_conflicts: set[int] = set()
                for index in verified.accepted:
                    if not 0 <= index < len(drafts) or not self._current(session_id, state):
                        continue
                    draft = drafts[index]
                    changed = self._candidate_changes(draft, evidence_epochs, self._changed_rows(baseline))
                    reviewed_changes[index] = set(changed)
                    if len(changed) > 16:
                        alias_conflicts.add(index)
                        continue
                    if changed and not _related_change(draft, tuple(changed.values())):
                        scores = await self._retriever.bounded_semantic_scores(
                            "。".join((draft.topic, draft.attribute, draft.value, *(
                                quote.quote for quote in draft.evidence
                            ))),
                            tuple(changed.values()),
                        )
                        local_model = self._retriever.provider
                        floor = self._retriever.dense_threshold if (
                            local_model is not None and local_model.model.partition(":")[0] == "embeddinggemma"
                        ) else max(.60, self._retriever.dense_threshold)
                        if any(score >= floor for score in scores.values()):
                            alias_conflicts.add(index)
                        elif not scores and any(
                            row.timeline.attribute and normalize_for_retrieval(row.timeline.attribute)
                            == normalize_for_retrieval(draft.attribute)
                            for row in changed.values()
                        ):
                            # Without a usable semantic comparator, fail closed on
                            # the touched typed axis only, not on unrelated changes.
                            alias_conflicts.add(index)
                async with self._lock:
                    if (not self._current(session_id, state) or state.overflowed
                            or not self._provided_is_current(offered)):
                        state.status = "stale"
                        state.disposition = "superseded_evidence"
                        return
                    changed = self._changed_rows(baseline)
                    accepted = tuple(
                        index for index in verified.accepted
                        if 0 <= index < len(drafts) and _late_allows(drafts[index], tuple(state.late[reviewed:]))
                        and (not is_adopted_reason(drafts[index]) or (review_anchor is not None and not state.late))
                        and index not in alias_conflicts
                        and self._candidate_changes(drafts[index], evidence_epochs, changed).keys()
                        <= reviewed_changes.get(index, set())
                        and self._changes_allow(drafts[index], evidence_epochs, review_turns)
                        and not _related_change(drafts[index], changed)
                    )
                    if verified.accepted and not accepted:
                        state.status = "stale"
                        state.disposition = "superseded_evidence"
                        return
                    result = self._writer.apply(
                        tuple(review_turns), tuple(offered.values()), drafts, accepted,
                        revision_checks=getattr(verified, "revision_checks", ()),
                        shared_owner_text=shared_owner_text,
                        adopted_decision=(review_anchor.turn_id, source) if review_anchor and source else None,
                    )
                    state.saved = len(result.saved)
                    state.status = "saved" if result.saved else "no_candidates"
                    state.disposition = "committed" if result.saved else next(
                        (item.reason for item in result.decisions if item.reason != "not_verified"),
                        "model_rejected" if state.verify_called else "verification_no_run",
                    )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            state.status = "timeout"
            if not admitted:
                # Do not repeatedly contend for the lane without new evidence.
                state.unprocessed = 0
                state.wake.clear()
        except SemanticMemoryModelError as error:
            state.status = error.code
        except Exception:
            state.status = "failed"
        finally:
            state.task = None
            state.late.clear()
            state.late_epochs.clear()
            state.tracking_late = state.overflowed = False
            if self._sessions.get(session_id) is state:
                self._schedule(session_id, state)
