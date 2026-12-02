from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from time import monotonic
from typing import Literal
from unicodedata import normalize
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.adaptive_contract import Scene
from app.conversation import ConversationMessage, MemoryDependency
from app.model_usage import ModelRun
from app.persistent_memory import PersistentMemory, PersistentMemoryStore
from app.proactive_planner import (
    InitiativeInput,
    InitiativeIntent,
    InitiativePlanner,
    InitiativeReservoir,
    InitiativeResult,
    InitiativeSource,
    grounded_preview,
    grounded_spoken_line,
    safe_initiative_text,
)
from app.shared_decision_recall import prior_decision_request
from app.turn_brief import unquoted_text

_SMALL_TALK = re.compile(
    r"^(?:おはよう|こんにちは|こんばんは|おやすみ|ありがと(?:う)?|了解|はい|うん|またね)[。！!\s]*$"
)
_REFERENT = re.compile(
    r"^(?:(?:うん|はい|なるほど|あ)[、,。！!\s]+){0,2}(?:で[、, ]*|じゃあ[、, ]*|そういえば[、, ]*)?"
    r"(?:それ|その|そっち|あれ|あの|さっきの|前の|続きを|続きは|"
    r"(?:この前|前に|前回|以前).{0,16}(?:話し|言っ|相談し|決め))"
)
_TOPIC_CHANGE = re.compile(r"^(?:別の話|別件|話題を変え|ところで|全然違う話)")
_QUIET = re.compile(
    r"今は.{0,12}(?:静か|話さ|待っ)|話しかけないで|その話はやめ|その話はいい|何も言わないで|一人にして"
    r"|(?:提案|声かけ)(?:は|を)?(?:いらない|しないで|しなくていい)"
)
_FOCUS_NOW = re.compile(
    r"^(?:今は|いまは)?[、,\s]*作業に集中(?:したい|する|させて)(?:んだけど|ので|から)?(?=$|[。!、,\n])",
)
_CHECKPOINT = re.compile(r"続き|一区切り|また後で|またあとで|今日はここまで|あとは|次に何")
_OPEN_TO_SPEECH = re.compile(r"一区切り|次に何|続きを話|続きは")
_VOICE_INVITATION = re.compile(r"(?:短く|声で|ひとこと|一言)(?:.{0,5})(?:提案して|話して|聞かせて)|声をかけて")
_NO_VOICE = re.compile(
    r"(?:話して|声をかけて|提案して|聞かせて)(?:ほしくな|欲しくな)|"
    r"(?:声|音声)(?:は|で|を)(?:いらない|不要|出さない|話さない)|"
    r"(?:話して|声をかけて|提案して|聞かせて)もらわなくて|文字だけ"
)
_QUOTED = re.compile(r"「[^」]*」|『[^』]*』|\"[^\"\n]*\"")
_PLAN_TTL_SECONDS = 40
_VOICE_TTL_SECONDS = 35
_DEFER_SECONDS = 12
_GENERIC_LABEL = "前の話の続きを話す"
_SPEECH_LINES: dict[InitiativeIntent, str] = {
    "continue_topic": "よかったら、前に話したことの続きを一緒に考えようか。",
    "check_in": "この前話していたこと、その後どうかな。よければ聞かせてね。",
    "plan_next_step": "よかったら、次の一歩だけ一緒に考えてみない？",
}
_PAST = re.compile(r"以前|前回|先週|先月|当時|前に|この前|(?:その|あの)(?:時|とき|頃)|いちばん前|最初の|昨日")
_CURRENT = re.compile(r"進捗|現在|最近|今[のは]|いま[のは]|現行|次に|継続|最新版|今時点")
_TURN_NOW = re.compile(r"現在|今[のは]|いま[のは]|現行|最新版|今時点")
_CONTRAST_TIMES = re.compile(r"違い|どう違|比較|比べ|それぞれ|対比|変わった|変化|両方")
_STANDALONE_NOW = re.compile(r"(?:今|いま)(?=(?:を|と|では?)?(?:比較|比べ|対比|違い|どう違)|[、。!?！？\s]|$)")
_PAST_AS_EVIDENCE = re.compile(
    r"(?:以前|前回|前に|当時)[^。!！?？\n]{0,80}(?:踏まえ|参考に|活か|生か)"
)
_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_JAPANESE_DATE = re.compile(r"(?<!\d)(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日(?!\d)")


def _voice_invited(unquoted: str) -> bool:
    return bool(_VOICE_INVITATION.search(unquoted) and not _NO_VOICE.search(unquoted))


def _voice_checkpoint(unquoted: str) -> bool:
    return not _NO_VOICE.search(unquoted) and bool(_OPEN_TO_SPEECH.search(unquoted) or _voice_invited(unquoted))


@dataclass(frozen=True, slots=True)
class MemoryQuery:
    text: str
    mode: Literal["literal", "recent_referent", "semantic_referent", "no_retrieval"]
    scene: Scene
    temporal: Literal["past", "current", "comparison"] | None = None
    on_date: date | None = None
    required_topics: tuple[str, ...] = ()


def asks_for_time_comparison(message: str) -> bool:
    text = _PAST_AS_EVIDENCE.sub("", _QUOTED.sub("", message))
    return bool(
        _PAST.search(text) and (_TURN_NOW.search(text) or _STANDALONE_NOW.search(text))
        and _CONTRAST_TIMES.search(text)
    )


def is_memory_reference(message: str) -> bool:
    value = message.strip()
    return bool(_REFERENT.match(value) and not _TOPIC_CHANGE.match(value) and not _SMALL_TALK.fullmatch(value))


def plan_memory_query(
    message: str, history: tuple[ConversationMessage, ...], scene: Scene, *, shared_visual: bool = False,
) -> MemoryQuery:
    value = message.strip()
    if _SMALL_TALK.fullmatch(value) or (
        _REFERENT.match(value) and shared_visual and not prior_decision_request(value)
    ):
        return MemoryQuery(value, "no_retrieval", scene)
    requested_time = _PAST_AS_EVIDENCE.sub("", value)
    temporal: Literal["past", "current", "comparison"] | None = None
    if asks_for_time_comparison(value):
        temporal = "comparison"
    elif _TURN_NOW.search(requested_time):
        temporal = "current"
    elif _PAST.search(requested_time):
        temporal = "past"
    elif _CURRENT.search(requested_time):
        temporal = "current"
    on_date = None
    try:
        if date_match := _DATE.search(value):
            on_date = date.fromisoformat(date_match[1])
        elif japanese_date := _JAPANESE_DATE.search(value):
            on_date = date(*map(int, japanese_date.groups()))
    except ValueError:
        pass
    if _REFERENT.match(value) and not _TOPIC_CHANGE.match(value) and on_date is None:
        latest = next((row.content for row in reversed(history) if row.role == "user"), "").strip()
        if 7 <= len(latest) <= 260 and not (
            _REFERENT.match(latest) or _SMALL_TALK.fullmatch(latest) or _TOPIC_CHANGE.match(latest)
        ):
            return MemoryQuery(f"{value}\n直前の話題: {latest}", "recent_referent", scene, temporal)
        # An unresolved reference must not use a broad match against arbitrary old records.
        if len(value) < 24 and not temporal:
            return MemoryQuery(value, "no_retrieval", scene)
    return MemoryQuery(value, "literal", scene, temporal, on_date)


class ProactiveOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    display: StrictBool = True  # Legacy Web opt-in already means display.
    local_minute: int = Field(default=0, ge=0, le=1439)
    quiet_start: int = Field(default=22 * 60, ge=0, le=1439)
    quiet_end: int = Field(default=8 * 60, ge=0, le=1439)
    paused: bool = False
    speak: bool = False
    model_planning: bool = False

    @property
    def quiet(self) -> bool:
        if self.quiet_start == self.quiet_end:
            return True
        if self.quiet_start < self.quiet_end:
            return self.quiet_start <= self.local_minute < self.quiet_end
        return self.local_minute >= self.quiet_start or self.local_minute < self.quiet_end


class ProactiveDecision(BaseModel):
    action: Literal["wait", "pending", "suggest"]
    reason: Literal[
        "off", "quiet", "not_a_checkpoint", "cooldown", "no_related_goal", "related_goal",
        "model_pending", "model_wait", "model_later", "model_unavailable", "stale",
    ]
    memory_id: str | None = None
    revision: int | None = None
    label: str | None = None
    display_offer: str | None = None
    speech_offer: str | None = None
    plan_offer: str | None = None
    intent: InitiativeIntent | None = None
    preview: str | None = None
    presentation: Literal["prepared", "visible", "deferred"] | None = None
    retry_after_ms: int | None = None
    model_run: ModelRun | None = None

    def for_desktop(self) -> ProactiveDecision:
        # A renderable label/preview is issued only by the one-use presentation check.
        return ProactiveDecision(action=self.action, reason=self.reason, display_offer=self.display_offer,
                                 speech_offer=self.speech_offer, plan_offer=self.plan_offer,
                                 retry_after_ms=self.retry_after_ms)


class ProactiveCancel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offer: str = Field(pattern=r"^[a-f0-9]{32}$")
    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{16,64}$")


class ProactiveClaim(ProactiveCancel):
    options: ProactiveOptions


class ProactiveOfferRequest(ProactiveClaim):
    pass


class ProactivePresentation(BaseModel):
    label: str = Field(min_length=1, max_length=64)
    preview: str | None = None
    intent: InitiativeIntent | None = None
    presentation: Literal["prepared", "visible", "deferred"] | None = None


@dataclass(slots=True)
class _InitiativeJob:
    token: str
    session_id: str
    expires: float
    data: InitiativeInput | None
    versions: tuple[PersistentMemory, ...]
    transcript_dependencies: tuple[MemoryDependency, ...]
    open_to_voice: bool
    task: asyncio.Task[InitiativeResult] | None = None
    deferred: _DeferredOffer | None = None
    expiry: asyncio.TimerHandle | None = None


@dataclass(frozen=True, slots=True)
class _DeferredOffer:
    ready_at: float
    item_index: int
    intent: InitiativeIntent
    preview: str | None


@dataclass(frozen=True, slots=True)
class _SpeechOffer:
    token: str
    session_id: str
    memory_id: str
    revision: int
    expires: float
    intent: InitiativeIntent
    plan_versions: tuple[PersistentMemory, ...]
    transcript_dependencies: tuple[MemoryDependency, ...]
    spoken_line: str | None


@dataclass(frozen=True, slots=True)
class _DisplayOffer:
    token: str
    session_id: str
    memory_id: str
    revision: int
    expires: float
    plan_versions: tuple[PersistentMemory, ...]
    transcript_dependencies: tuple[MemoryDependency, ...]
    value: ProactivePresentation


class ProactivePolicy:
    """The model may plan; only this policy can make an owner-bound, one-use offer."""

    def __init__(
        self, *, cooldown_seconds: float = 45 * 60, planner: InitiativePlanner | None = None,
        budget: InitiativeReservoir | None = None,
    ) -> None:
        self._cooldown = cooldown_seconds
        self._last_offer: float | None = None
        self._speech: _SpeechOffer | None = None
        self._delivery: _SpeechOffer | None = None
        self._voice_expiry: asyncio.TimerHandle | None = None
        self._display: _DisplayOffer | None = None
        self._display_expiry: asyncio.TimerHandle | None = None
        self._job: _InitiativeJob | None = None
        self._retiring: set[asyncio.Task[InitiativeResult]] = set()
        self._planner = planner
        self._budget = budget

    @property
    def model_configured(self) -> bool:
        return self._planner is not None and self._budget is not None

    def decide(
        self, options: ProactiveOptions, message: str, scene: Scene, selected: tuple[PersistentMemory, ...],
        *, has_image: bool, turns: int, now: float | None = None, session_id: str = "",
        reply: str = "", recent: tuple[ConversationMessage, ...] = (),
        transcript_dependencies: tuple[MemoryDependency, ...] = (),
    ) -> ProactiveDecision:
        if not options.enabled:
            return ProactiveDecision(action="wait", reason="off")
        desktop = _desktop_session(session_id)
        if desktop and not (options.display or options.speak):
            return ProactiveDecision(action="wait", reason="off")
        unquoted = unquoted_text(normalize("NFKC", message)).strip()
        invited = _voice_invited(unquoted)
        if options.paused or options.quiet or _QUIET.search(unquoted) or _FOCUS_NOW.match(unquoted) or has_image:
            return ProactiveDecision(action="wait", reason="quiet")
        if scene == "consultation" and not invited:
            return ProactiveDecision(action="wait", reason="quiet")
        if turns < 2:
            return ProactiveDecision(action="wait", reason="not_a_checkpoint")
        at = monotonic() if now is None else now
        if self._last_offer is not None and at - self._last_offer < self._cooldown:
            return ProactiveDecision(action="wait", reason="cooldown")

        if options.model_planning and self.model_configured and session_id and reply:
            return self._prepare(
                session_id, options, message, reply, recent, scene, selected, at, transcript_dependencies,
            )
        if not _CHECKPOINT.search(unquoted) and not invited:
            return ProactiveDecision(action="wait", reason="not_a_checkpoint")
        for item in selected:
            if _initiative_goal(item) or (desktop and can_follow_initiative(item, "continue_topic")):
                return self._offer(
                    item, "continue_topic", session_id, at,
                    voice=bool(options.speak and session_id and _voice_checkpoint(unquoted)),
                    display=desktop and options.display,
                    transcript_dependencies=transcript_dependencies if desktop else (),
                )
        return ProactiveDecision(action="wait", reason="no_related_goal")

    def _prepare(
        self, session_id: str, options: ProactiveOptions, message: str, reply: str,
        recent: tuple[ConversationMessage, ...], scene: Scene, selected: tuple[PersistentMemory, ...], at: float,
        transcript_dependencies: tuple[MemoryDependency, ...],
    ) -> ProactiveDecision:
        if self._job is not None and self._job.expires > at:
            return ProactiveDecision(action="wait", reason="cooldown")
        previous = next((row for row in reversed(recent) if row.role == "user"), None)
        if not all(safe_initiative_text(text) for text in (message, reply, previous.content if previous else None)):
            return ProactiveDecision(action="wait", reason="model_unavailable")
        versions = tuple(
            item for item in selected
            if can_follow_initiative(item, "continue_topic")
            and all(safe_initiative_text(text) for text in (item.content, item.timeline.topic, item.timeline.scope))
        )[:4]
        if not versions:
            return ProactiveDecision(action="wait", reason="no_related_goal")
        self._discard_pending()
        token = uuid4().hex
        unquoted = _QUOTED.sub("", message)
        open_to_voice = options.speak and _voice_checkpoint(unquoted)
        dependencies = tuple(dict.fromkeys(transcript_dependencies + (previous.dependencies if previous else ())))
        job = _InitiativeJob(token, session_id, at + _PLAN_TTL_SECONDS, InitiativeInput(
            scene, previous.content[:280] if previous else None, message[:480], reply[:360],
            tuple(InitiativeSource(item.facet, item.timeline.topic, item.content[:300]) for item in versions),
        ), versions, dependencies, open_to_voice)
        self._job = job
        job.expiry = _timer(_PLAN_TTL_SECONDS, lambda: self._expire_job(token))
        # No remote call yet. The originating client must confirm consent *after* the turn.
        return ProactiveDecision(action="pending", reason="model_pending", plan_offer=token)

    def poll(
        self, request: ProactiveOfferRequest, store: PersistentMemoryStore,
        *, busy: bool = False, now: float | None = None,
    ) -> ProactiveDecision:
        job = self._job
        if job is None or (request.offer, request.session_id) != (job.token, job.session_id):
            return ProactiveDecision(action="wait", reason="stale")
        at = monotonic() if now is None else now
        options = request.options
        if (at >= job.expires or busy or not (options.enabled and options.model_planning)
                or options.paused or options.quiet or (_desktop_session(job.session_id)
                                                         and not (options.display or options.speak))):
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="quiet")
        # A withdrawn source invalidates the whole plan, not just the winning source: it may have influenced the model.
        if not _all_versions_active(store, job.versions, job.transcript_dependencies):
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="stale")
        if deferred := job.deferred:
            if at < deferred.ready_at:
                return _deferred_pending(job.token, deferred.ready_at, at)
            self._discard_pending()
            return self._offer(
                job.versions[deferred.item_index], deferred.intent, job.session_id, at,
                voice=False, plan_versions=job.versions, preview=deferred.preview, presentation="deferred",
                display=_desktop_session(job.session_id) and options.display,
                transcript_dependencies=job.transcript_dependencies if _desktop_session(job.session_id) else (),
            )
        if job.task is None:
            data = job.data
            if (data is None or self._planner is None or self._budget is None or self._retiring
                    or not self._budget.reserve(self._planner.model, len(data.to_wire().encode("utf-8")))):
                self._discard_pending()
                return ProactiveDecision(action="wait", reason="model_unavailable")
            job.task = asyncio.create_task(self._choose(self._planner, data, job.token))
            job.data = None
        if not job.task.done():
            return ProactiveDecision(action="pending", reason="model_pending", plan_offer=job.token)
        if job.task.cancelled():
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="model_unavailable")
        result = job.task.result()
        choice = result.choice
        if choice is None:
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="model_unavailable", model_run=result.usage)
        if choice.action in {"wait", "later"} and choice.intent is None and choice.index is None:
            self._discard_pending()
            return ProactiveDecision(
                action="wait", reason="model_later" if choice.action == "later" else "model_wait",
                model_run=result.usage,
            )
        if (choice.action not in {"later", "prepare", "show", "speak"} or choice.intent is None
                or choice.index is None or not 0 <= choice.index < len(job.versions)):
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="model_unavailable", model_run=result.usage)
        item = job.versions[choice.index]
        if choice.intent in {"check_in", "plan_next_step"} and not _initiative_goal(item):
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="model_unavailable", model_run=result.usage)
        preview = grounded_preview(choice.preview, item.timeline.topic)
        if choice.action == "later":
            ready_at = at + _DEFER_SECONDS
            if ready_at >= job.expires:
                self._discard_pending()
                return ProactiveDecision(action="wait", reason="model_later", model_run=result.usage)
            job.deferred = _DeferredOffer(ready_at, choice.index, choice.intent, preview)
            job.task = None  # Retain only the validated display choice, never the raw model result.
            return _deferred_pending(job.token, ready_at, at, result.usage)
        self._discard_pending()
        spoken_line = (
            grounded_spoken_line(choice.spoken_line, item.timeline.topic, choice.intent)
            if choice.action == "speak" and job.open_to_voice and options.speak else None
        )
        return self._offer(
            item, choice.intent, job.session_id, at, usage=result.usage,
            voice=spoken_line is not None, spoken_line=spoken_line,
            plan_versions=job.versions, transcript_dependencies=job.transcript_dependencies,
            preview=None if choice.action == "prepare" else spoken_line or preview,
            presentation="prepared" if choice.action == "prepare" else "visible",
            display=_desktop_session(job.session_id) and options.display,
        )

    async def _choose(self, planner: InitiativePlanner, context: InitiativeInput, token: str) -> InitiativeResult:
        try:
            async with asyncio.timeout(10):
                return await planner.choose(context, token)
        except Exception:
            # No silent fallback or retry after a remote failure/decline; the normal conversation is already complete.
            return InitiativeResult(None)

    def _offer(
        self, item: PersistentMemory, intent: InitiativeIntent, session_id: str, at: float,
        *, voice: bool, display: bool = False, plan_versions: tuple[PersistentMemory, ...] = (),
        usage: ModelRun | None = None,
        transcript_dependencies: tuple[MemoryDependency, ...] = (),
        preview: str | None = None,
        spoken_line: str | None = None,
        presentation: Literal["prepared", "visible", "deferred"] | None = None,
    ) -> ProactiveDecision:
        if _desktop_session(session_id) and not (voice or display):
            return ProactiveDecision(action="wait", reason="not_a_checkpoint", model_run=usage)
        self._last_offer = at
        token = None
        if voice:
            self._clear_voice()
            token = uuid4().hex
            self._speech = _SpeechOffer(
                token, session_id, item.id, item.revision, at + _VOICE_TTL_SECONDS, intent,
                plan_versions, transcript_dependencies, spoken_line,
            )
            self._voice_expiry = _timer(_VOICE_TTL_SECONDS, lambda: self._expire_voice(token))
        label = item.timeline.topic or _GENERIC_LABEL
        display_token = None
        if display:
            self._clear_display()
            display_token = uuid4().hex
            self._display = _DisplayOffer(
                display_token, session_id, item.id, item.revision, at + _VOICE_TTL_SECONDS, plan_versions,
                transcript_dependencies, ProactivePresentation(label=label, preview=preview,
                    intent=intent if plan_versions else None, presentation=presentation),
            )
            self._display_expiry = _timer(_VOICE_TTL_SECONDS, lambda: self._expire_display(display_token))
        return ProactiveDecision(
            action="suggest", reason="related_goal", memory_id=item.id, revision=item.revision,
            label=label, speech_offer=token, display_offer=display_token,
            intent=intent if plan_versions else None, preview=preview, presentation=presentation, model_run=usage,
        )

    def _discard_pending(self) -> None:
        job, self._job = self._job, None
        if job is not None and job.expiry is not None:
            job.expiry.cancel()
        if job is not None and job.task is not None and not job.task.done():
            self._retiring.add(job.task)
            job.task.add_done_callback(self._retiring.discard)
            job.task.cancel()

    def _expire_job(self, token: str) -> None:
        if self._job and self._job.token == token:
            self._discard_pending()

    def _expire_voice(self, token: str) -> None:
        if any(lease and lease.token == token for lease in (self._speech, self._delivery)):
            self._clear_voice()

    def _clear_voice(self) -> None:
        self._speech = self._delivery = None
        if self._voice_expiry is not None:
            self._voice_expiry.cancel()
            self._voice_expiry = None

    def _expire_display(self, token: str) -> None:
        if self._display is not None and self._display.token == token:
            self._clear_display()

    def _clear_display(self) -> None:
        self._display = None
        if self._display_expiry is not None:
            self._display_expiry.cancel()
            self._display_expiry = None

    def interfere(self) -> None:
        """A new conversation (including another client) obsoletes all pending offers."""
        self._clear_voice()
        self._clear_display()
        self._discard_pending()

    def interfere_other_client(self, client: Literal["web", "desktop"]) -> None:
        # No await or I/O: called by the authenticated activity route after releasing the speech lock.
        def other(session: str) -> bool:
            return _desktop_session(session) != (client == "desktop")

        if any(offer and other(offer.session_id) for offer in (self._speech, self._delivery)):
            self._clear_voice()
        if self._display and other(self._display.session_id):
            self._clear_display()
        if self._job and other(self._job.session_id):
            self._discard_pending()

    def invalidate(self, session_id: str) -> None:
        if any(lease and lease.session_id == session_id for lease in (self._speech, self._delivery)):
            self._clear_voice()
        if self._display and self._display.session_id == session_id:
            self._clear_display()
        if self._job and self._job.session_id == session_id:
            self._discard_pending()

    def cancel(self, request: ProactiveCancel) -> None:
        if any(offer and (offer.session_id, offer.token) == (request.session_id, request.offer)
               for offer in (self._job, self._display, self._speech, self._delivery)):
            self.invalidate(request.session_id)

    def present(
        self, request: ProactiveClaim, store: PersistentMemoryStore, *, busy: bool = False, now: float | None = None,
    ) -> ProactivePresentation | None:
        offer = self._display
        if offer is None or (request.offer, request.session_id) != (offer.token, offer.session_id):
            return None
        self._clear_display()
        at = monotonic() if now is None else now
        options = request.options
        if (at >= offer.expires or busy or not (options.enabled and options.display) or options.paused or options.quiet
                or (offer.plan_versions and not options.model_planning)):
            return None
        if (not _all_versions_active(store, offer.plan_versions, offer.transcript_dependencies)
                or not any(row.id == offer.memory_id and row.revision == offer.revision for row in store.active())):
            return None
        return offer.value

    def claim(
        self, request: ProactiveClaim, store: PersistentMemoryStore, *, busy: bool = False, now: float | None = None,
    ) -> str | None:
        lease = self._speech
        if lease is None or (request.offer, request.session_id) != (lease.token, lease.session_id):
            return None
        self._speech = None
        at = monotonic() if now is None else now
        if not self._may_speak(request.options, lease, store, busy=busy, at=at):
            self._clear_voice()
            return None
        self._delivery = lease
        return lease.spoken_line if lease.plan_versions else _SPEECH_LINES[lease.intent]

    def delivery_pending(self, token: str) -> bool:
        return self._delivery is not None and self._delivery.token == token

    def deliver(
        self, request: ProactiveClaim, store: PersistentMemoryStore, *, busy: bool = False, now: float | None = None,
    ) -> bool:
        lease = self._delivery
        if lease is None or (request.offer, request.session_id) != (lease.token, lease.session_id):
            return False
        self._clear_voice()
        return self._may_speak(request.options, lease, store, busy=busy, at=monotonic() if now is None else now)

    def _may_speak(
        self, options: ProactiveOptions, lease: _SpeechOffer, store: PersistentMemoryStore, *, busy: bool, at: float,
    ) -> bool:
        if at >= lease.expires or busy or not options.enabled or not options.speak or options.paused or options.quiet:
            return False
        if lease.plan_versions:
            return options.model_planning and _all_versions_active(
                store, lease.plan_versions, lease.transcript_dependencies,
            )
        return _all_versions_active(store, (), lease.transcript_dependencies) and any(
            item.id == lease.memory_id and item.revision == lease.revision for item in store.active()
        )

    async def aclose(self) -> None:
        self.interfere()
        if self._retiring:
            await asyncio.gather(*self._retiring, return_exceptions=True)
        if self._planner is not None:
            await self._planner.aclose()
        if self._budget is not None:
            self._budget.close()


def _deferred_pending(token: str, ready_at: float, at: float, usage: ModelRun | None = None) -> ProactiveDecision:
    return ProactiveDecision(
        action="pending", reason="model_later", plan_offer=token,
        retry_after_ms=max(1, round((ready_at - at) * 1000)), model_run=usage,
    )


def _desktop_session(session_id: str) -> bool:
    return session_id.startswith("desk-")


def _timer(seconds: int, callback: Callable[[], None]) -> asyncio.TimerHandle | None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None  # Synchronous offline evaluation still enforces expiry at claim/poll.
    return loop.call_later(seconds, callback)


def _initiative_goal(memory: PersistentMemory) -> bool:
    return memory.enabled and memory.facet in {"project", "goal"} and memory.timeline.horizon in {"ongoing", "stable"}


def _all_versions_active(
    store: PersistentMemoryStore, items: tuple[PersistentMemory, ...], dependencies: tuple[MemoryDependency, ...],
) -> bool:
    revisions = {item.id: (item.revision, item.content) for item in items}
    if store.current_versions(revisions) != revisions.keys():
        return False
    if not dependencies:
        return True
    current = {(row.id, row.revision, row.content_hash) for row in store.active()}
    return current.issuperset(dependencies)


def can_follow_initiative(memory: PersistentMemory, intent: InitiativeIntent) -> bool:
    return _initiative_goal(memory) or (
        intent == "continue_topic" and memory.enabled and memory.kind == "episodic"
        and memory.timeline.horizon == "episode"
    )


def initiative_draft(memory: PersistentMemory, intent: InitiativeIntent) -> str:
    subject = memory.timeline.topic or memory.content[:48]
    if intent == "check_in":
        return f"前に話した「{subject}」のその後について話したい。"
    if intent == "plan_next_step":
        return f"「{subject}」について、次の一歩を一緒に考えたい。"
    return f"前に話した「{subject}」の続きを一緒に考えたい。"


def temporal_score(memory: PersistentMemory, query: MemoryQuery) -> float | None:
    timeline = getattr(memory, "timeline", None)
    if query.on_date is not None:
        instant = timeline.occurred_at if timeline else None
        if instant is None or instant.astimezone(UTC).date() != query.on_date:
            return None
    if not timeline:
        return 0.0
    if query.temporal == "past" and timeline.horizon == "episode":
        return .18
    if query.temporal == "current" and timeline.horizon == "ongoing":
        # A small bias only: freshness can't make an unrelated record match.
        try:
            age = (datetime.now(UTC) - datetime.fromisoformat(memory.updated_at)).days
        except (TypeError, ValueError):
            age = 30
        return .28 if age <= 30 else .15
    return .13 if timeline.scope == query.scene else 0.0
