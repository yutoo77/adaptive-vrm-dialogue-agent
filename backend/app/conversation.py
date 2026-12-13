from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal

from app.continuity import EmotionalContinuity
from app.interaction import ResponseStyle
from app.longitudinal_memory import MemorySourceRef
from app.vision import TurnVisualContext, VisualReference

ConversationRole = Literal["user", "assistant"]
DialoguePurpose = Literal["general", "learning", "consultation", "casual", "development"]
TurnIntent = Literal["listen", "critique", "compare", "closing"]
SessionRevision = Literal["correction", "state_change"]
MemoryDependency = tuple[str, int, str]
MAX_SESSION_EXCERPTS = 24
MAX_SESSION_USER_SOURCE_CHARS = 1000
MAX_SESSION_USER_PROMPT_CHARS = 300
MAX_RECENT_INITIATIVES = 4
ADOPTED_DECISION_SECONDS = 300


@dataclass(frozen=True, slots=True)
class ConversationMessage:
    role: ConversationRole
    content: str
    dependencies: tuple[MemoryDependency, ...] = ()
    visual_scope: str | None = None
    source: Literal["dialogue", "initiative"] = "dialogue"
    initiative_shareable: bool = False


def dialogue_groups(messages: tuple[ConversationMessage, ...]) -> list[tuple[ConversationMessage, ...]]:
    """Pair the ordinary utterances; attach delivered initiative after its originating turn."""
    groups: list[list[ConversationMessage]] = []
    for message in messages:
        if message.role == "user":
            groups.append([message])
        elif groups:
            groups[-1].append(message)
    return [tuple(group) for group in groups if len(group) >= 2]


@dataclass(frozen=True, slots=True)
class MemoryProvenance:
    kind: str
    horizon: str
    topic: str | None
    scope: str | None
    occurred_at: str | None
    reviewed_summary: bool
    recorded_at: str | None = None
    attribute: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    revision: int | None = None
    edited_at: str | None = None
    temporal_status: Literal["undated", "current_state", "former_state", "event"] | None = None
    learning_origin: str | None = None

    def descriptor(self) -> str:
        source = "owner_evidence_auto" if self.learning_origin else "approved_record"
        if self.reviewed_summary:
            source = "reviewed_summary"
        data = [f"source={source}", f"kind={self.kind}", f"horizon={self.horizon}"]
        if self.revision is not None:
            data.extend(("edition=currently_approved", f"revision={self.revision}"))
        if self.learning_origin:
            data.append(f"learning_origin={self.learning_origin}")
        for key, value in (
            ("temporal_status", self.temporal_status), ("occurred_at", self.occurred_at),
            ("recorded_at", self.recorded_at), ("edited_at", self.edited_at),
            ("topic", self.topic), ("scope", self.scope),
            ("attribute", self.attribute), ("valid_from", self.valid_from), ("valid_until", self.valid_until),
        ):
            if value:
                data.append(f"{key}={value}")
        return " | ".join(data)


@dataclass(frozen=True, slots=True)
class MemorySnippet:
    id: str
    content: str
    provenance: MemoryProvenance | None = None

    def prompt_text(self) -> str:
        return f"[{self.provenance.descriptor()}] {self.content}" if self.provenance else self.content


@dataclass(frozen=True, slots=True)
class SessionExcerpt:
    turn: int
    user: str
    assistant: str
    dependencies: tuple[MemoryDependency, ...] = ()
    revises_turn: int | None = None
    revision_kind: SessionRevision | None = None
    visual_scope: str | None = None

    def prompt_text(self) -> str:
        relation = ""
        if self.revises_turn is not None:
            label = "時点の異なる変更候補" if self.revision_kind == "state_change" else "訂正候補"
            relation = f"（{self.revises_turn}往復目への{label}）"
        return (
            f"[{self.turn}往復目の抜粋] 利用者{relation}: {compact_text(self.user, MAX_SESSION_USER_PROMPT_CHARS)}"
            f"\n当時の応答（事実の根拠ではない）: {self.assistant}"
        )


@dataclass(frozen=True, slots=True)
class DialogueContext:
    recent_messages: tuple[ConversationMessage, ...]
    session_summary: str | None = None
    relevant_memories: tuple[MemorySnippet, ...] = ()
    emotional_continuity: EmotionalContinuity | None = None
    purpose: DialoguePurpose = "general"
    tool_data: str | None = None
    tool_lookup_unavailable: bool = False
    visual_description: str | None = None
    visual_context: TurnVisualContext | None = None
    visual_reference: VisualReference | None = None
    adaptation_enabled: bool = False
    declared_state: Literal["tired", "pleased"] | None = None
    effective_style: ResponseStyle = "balanced"
    input_chars: int = 0
    semantic_direction: bool = False
    timed_stage_cues: bool = False
    speech_gap_ms: int = 0
    speech_speed_percent: int = 100
    speech_speed_source: Literal["approved", "current"] | None = None
    acting_preferences: str | None = None
    approved_opening: Literal["example_first", "concept_first"] | None = None
    history_dependencies: tuple[MemoryDependency, ...] = ()
    guidance_dependencies: tuple[MemoryDependency, ...] = ()
    session_excerpts: tuple[SessionExcerpt, ...] = ()
    explicit_style: ResponseStyle | None = None
    turn_intent: TurnIntent | None = None
    shared_decision_turn: bool = False
    recall_status: Literal["ambiguous", "unavailable"] | None = None
    short_social_exchange: bool = False
    single_sentence: bool = False
    session_recent_excerpts: tuple[SessionExcerpt, ...] = ()
    corrected_thread: tuple[str, ...] = ()
    tentative_hint: str | None = None
    revision_bound_memory: bool = False

    @property
    def immediate_initiative(self) -> str | None:
        latest = self.recent_messages[-1] if self.recent_messages else None
        return latest.content if latest and latest.source == "initiative" else None


@dataclass(frozen=True, slots=True)
class _DeliveredInitiative:
    delivery_id: str
    after_turn: int
    message: ConversationMessage


@dataclass(slots=True)
class _SessionState:
    messages: deque[ConversationMessage]
    summary_fragments: deque[SessionExcerpt] = field(default_factory=lambda: deque(maxlen=MAX_SESSION_EXCERPTS))
    summarized_turns: int = 0
    initiatives: deque[_DeliveredInitiative] = field(default_factory=lambda: deque(maxlen=MAX_RECENT_INITIATIVES))
    adopted_decision: tuple[float, MemorySourceRef] | None = None


class ConversationMemoryStore:
    """Bounded session memory with deterministic local compaction and no disk persistence."""

    def __init__(self, max_turns: int = 10, max_sessions: int = 32) -> None:
        if max_turns < 1 or max_sessions < 1:
            raise ValueError("Conversation memory limits must be positive.")
        self.max_turns = max_turns
        self.max_sessions = max_sessions
        self._sessions: OrderedDict[str, _SessionState] = OrderedDict()

    def history(self, session_id: str) -> tuple[ConversationMessage, ...]:
        state = self._sessions.get(session_id)
        if state is None:
            return ()
        self._sessions.move_to_end(session_id)
        return tuple(state.messages)

    def summary(self, session_id: str) -> str | None:
        state = self._sessions.get(session_id)
        if state is None or not state.summary_fragments:
            return None
        self._sessions.move_to_end(session_id)
        return "\n".join(fragment.prompt_text() for fragment in state.summary_fragments)

    def context(
        self,
        session_id: str,
        relevant_memories: tuple[MemorySnippet, ...] = (),
        emotional_continuity: EmotionalContinuity | None = None,
        *,
        memory_versions: dict[str, tuple[int, str]] | None = None,
        visual_scope: str | None = None,
        preserve_corrected_thread: bool = False,
    ) -> DialogueContext:
        messages = self.history(session_id)
        state = self._sessions.get(session_id)
        fragments = tuple(state.summary_fragments) if state is not None else ()

        def valid(row: ConversationMessage | SessionExcerpt) -> bool:
            if row.visual_scope is not None and row.visual_scope != visual_scope:
                return False
            return memory_versions is None or all(
                memory_versions.get(record_id) == (revision, digest)
                for record_id, revision, digest in row.dependencies
            )

        shifts = tuple(row for row in fragments if valid(row))
        valid_pairs = tuple(
            (turn, user, assistant)
            for turn, (user, assistant) in enumerate(
                zip(messages[::2], messages[1::2], strict=True), start=1 + (state.summarized_turns if state else 0),
            )
            if valid(assistant)
        )
        arrived = tuple(
            event for event in state.initiatives if valid(event.message)
        ) if state is not None else ()
        timeline = tuple(
            message for turn, user, assistant in valid_pairs
            for message in (user, assistant, *(event.message for event in arrived if event.after_turn == turn))
        )
        # Carry only the owner's work-in-progress on revision. Do not revive an
        # unavailable image, a deleted/disabled memory, or the stale answer.
        corrected = []
        if preserve_corrected_thread and memory_versions is not None:
            old_turns = (
                *((row.user, row) for row in fragments),
                *((user.content, assistant) for user, assistant in zip(messages[::2], messages[1::2], strict=True)),
            )
            for owner_text, dependent in old_turns:
                if (
                    dependent.visual_scope is None and dependent.dependencies and not valid(dependent)
                    and all(record in memory_versions for record, _, _ in dependent.dependencies)
                ):
                    corrected.append(compact_text(owner_text, 240))
        return DialogueContext(
            recent_messages=timeline,
            session_summary="\n".join(row.prompt_text() for row in shifts) or None,
            relevant_memories=relevant_memories,
            emotional_continuity=emotional_continuity,
            history_dependencies=tuple(dict.fromkeys(
                dependency for row in (*shifts, *timeline) for dependency in row.dependencies
            )),
            session_excerpts=shifts,
            session_recent_excerpts=tuple(
                _make_excerpt(turn, user, assistant) for turn, user, assistant in valid_pairs
            ),
            corrected_thread=tuple(corrected[-2:]),
        )

    def append_turn(
        self, session_id: str, user_message: str, assistant_message: str,
        dependencies: tuple[MemoryDependency, ...] = (),
        *, visual_scope: str | None = None, initiative_shareable: bool = False,
        initiative_reply_shareable: bool | None = None,
        adopted_decision: MemorySourceRef | None = None,
    ) -> int:
        state = self._sessions.get(session_id)
        if state is None:
            if len(self._sessions) >= self.max_sessions:
                self._sessions.popitem(last=False)
            state = _SessionState(messages=deque())
            self._sessions[session_id] = state
        else:
            self._sessions.move_to_end(session_id)
        state.adopted_decision = None
        if adopted_decision is not None and visual_scope is None and (
            adopted_decision.id, adopted_decision.revision, adopted_decision.content_hash
        ) in dependencies:
            state.adopted_decision = (monotonic(), adopted_decision)

        if len(state.messages) >= self.max_turns * 2:
            oldest_user = state.messages.popleft()
            oldest_assistant = state.messages.popleft()
            state.summarized_turns += 1
            state.summary_fragments.append(_make_excerpt(state.summarized_turns, oldest_user, oldest_assistant))
            while state.initiatives and state.initiatives[0].after_turn <= state.summarized_turns:
                state.initiatives.popleft()

        reply_shareable = initiative_shareable if initiative_reply_shareable is None else initiative_reply_shareable
        state.messages.extend(
            (
                ConversationMessage(
                    role="user", content=user_message, visual_scope=visual_scope,
                    initiative_shareable=initiative_shareable and visual_scope is None,
                ),
                ConversationMessage(
                    role="assistant", content=assistant_message, dependencies=dependencies, visual_scope=visual_scope,
                    initiative_shareable=initiative_shareable and reply_shareable and visual_scope is None,
                ),
            )
        )
        return len(state.messages) // 2

    def recent_adopted_decision(self, session_id: str, *, now: float | None = None) -> MemorySourceRef | None:
        state = self._sessions.get(session_id)
        if state is None or state.adopted_decision is None:
            return None
        adopted_at, source = state.adopted_decision
        if not 0 <= (monotonic() if now is None else now) - adopted_at <= ADOPTED_DECISION_SECONDS:
            return None
        return source

    def clear_adopted_decisions(
        self, session_id: str | None = None, *, record_ids: set[str] | None = None,
    ) -> None:
        states = self._sessions.values() if session_id is None else (self._sessions.get(session_id),)
        for state in states:
            if state and state.adopted_decision and (
                record_ids is None or state.adopted_decision[1].id in record_ids
            ):
                state.adopted_decision = None

    def append_initiative(
        self, session_id: str, delivery_id: str, text: str, dependencies: tuple[MemoryDependency, ...],
    ) -> bool:
        """Only called after a verified, ordered Web display/playback receipt."""
        state = self._sessions.get(session_id)
        if not state or not state.messages or any(row.delivery_id == delivery_id for row in state.initiatives):
            return False
        state.initiatives.append(_DeliveredInitiative(
            delivery_id, state.summarized_turns + len(state.messages) // 2,
            ConversationMessage(role="assistant", content=text, dependencies=dependencies, source="initiative"),
        ))
        state.adopted_decision = None
        return True

    def reset(self, session_id: str) -> int:
        state = self._sessions.pop(session_id, None)
        if state is None:
            return 0
        return state.summarized_turns + len(state.messages) // 2


def _make_excerpt(turn: int, user: ConversationMessage, assistant: ConversationMessage) -> SessionExcerpt:
    return SessionExcerpt(
        turn, compact_text(user.content, MAX_SESSION_USER_SOURCE_CHARS),
        compact_text(assistant.content, 180), assistant.dependencies, visual_scope=assistant.visual_scope,
    )


def compact_text(message: str, limit: int) -> str:
    text = " ".join(message.split())
    if len(text) <= limit:
        return text
    marker = " …（中略）… "
    head = (limit - len(marker)) * 2 // 3
    tail = limit - len(marker) - head
    return f"{text[:head]}{marker}{text[-tail:]}"
