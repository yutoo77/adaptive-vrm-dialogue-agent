from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import blake2s
from time import monotonic
from typing import Literal
from unicodedata import normalize
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.adaptive_contract import Scene
from app.conversation import ConversationMessage, MemoryDependency, dialogue_groups
from app.interaction import ResponseStyle
from app.model_usage import ModelRun
from app.persistent_memory import PersistentMemory, PersistentMemoryStore
from app.proactive_planner import (
    InitiativeExchange,
    InitiativeInput,
    InitiativeIntent,
    InitiativePlanner,
    InitiativeReservoir,
    InitiativeResult,
    InitiativeSource,
    everyday_line,
    grounded_preview,
    grounded_spoken_line,
    initiative_preview,
    safe_initiative_text,
)
from app.shared_decision_recall import (
    is_local_visual_decision,
    is_owner_text_decision,
    is_shared_decision,
    prior_decision_request,
)
from app.speech import SpeechRateAdjustment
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
_NEXT_STEP = re.compile(
    r"次の(?:一歩|段取り|案)|(?:へ|に)進(?:む|み|め)|続きを(?:考え|話)"
    r"|(?:進め方|次は|次の)[^。?!？！\n]{0,20}(?:考え|決め|提案)"
)
_OPEN_TO_SPEECH = re.compile(r"一区切り|次に何|続きを話|続きは")
_VOICE_INVITATION = re.compile(r"(?:短く|声で|ひとこと|一言)(?:.{0,5})(?:提案して|話して|聞かせて)|声をかけて")
_NO_VOICE = re.compile(
    r"(?:話して|声をかけて|提案して|聞かせて)(?:ほしくな|欲しくな)|"
    r"(?:声|音声)(?:は|で|を)(?:いらない|不要|出さない|話さない)|"
    r"(?:話して|声をかけて|提案して|聞かせて)もらわなくて|文字だけ"
)
_QUOTED = re.compile(r"「[^」]*」|『[^』]*』|\"[^\"\n]*\"")
_PLAN_TTL_SECONDS = 40
_QUIET_PLAN_TTL_SECONDS = 75
_QUIET_GAP_SECONDS = 30
_MODEL_TIMEOUT_SECONDS = 10
_EVERYDAY_MODEL_TIMEOUT_SECONDS = 14
_VOICE_TTL_SECONDS = 35
_MIN_OFFER_RETRY_SECONDS = 8
_DEFER_SECONDS = 12
_GENERIC_LABEL = "前の話の続きを話す"
_SOCIAL_INVITE = re.compile(
    r"^(?:(?:うん|じゃあ)[、,\s]+)?(?:もう少し|少し|ちょっと|のんびり)?[、,\s]*"
    r"(?:(?:雑談|おしゃべり)(?:しよう|したい|しない[?？])|話そう|話さない[?？]|ひと息つこう|一息つこう)"
    r"(?:かな|ね|か)?[。!！?？\s]*$"
)
_SOCIAL_REST = re.compile(
    r"^(?:(?:今日は|今は|ようやく|やっと)[、,\s]*)?"
    r"(?:(?:少し|ちょっと)[、,\s]*)?(?:のんびりしてる|ゆっくりしてる|ひと息つけた|一息つけた)"
    r"(?:よ|ね|かな)?[。!！\s]*$"
)
_EVERYDAY_LINE = "よかったら、今日ちょっと心に残ったこと、ひとつ聞かせてくれる？"
_EVERYDAY_REST_LINE = "ひと息つける時間、いいね。今はゆっくり話そうか？"
_SPEECH_LINES: dict[InitiativeIntent, str] = {
    "continue_topic": "よかったら、前に話したことの続きを一緒に考えようか。",
    "check_in": "この前話していたこと、その後どうかな。よければ聞かせてね。",
    "plan_next_step": "よかったら、次の一歩だけ一緒に考えてみない？",
}
_PAST = re.compile(r"以前|前回|先週|先月|当時|前に|この前|(?:その|あの)(?:時|とき|頃)|いちばん前|最初の|昨日")
_CURRENT = re.compile(r"進捗|現在|最近|今[のは]|いま[のは]|現行|次に|継続|最新版|今時点")
_TURN_NOW = re.compile(r"現在|今[のは]|いま[のは]|現行|最新版|今時点")
_CONTRAST_TIMES = re.compile(r"違い|どう違|比較|比べ|それぞれ|対比|変わった|変化|両方")
# Recognize the time operand before a comparison, not the prefix of 今週/今回.
_STANDALONE_NOW = re.compile(
    rf"(?:今|いま)(?=(?:を|と|で[はの]?)?(?:どう)?(?:{_CONTRAST_TIMES.pattern})|[、。!?！？\s]|$)"
)
_PAST_AS_EVIDENCE = re.compile(
    r"(?:以前|前回|前に|当時)[^。!！?？\n]{0,80}(?:踏まえ|参考に|活か|生か)"
    r"|(?:以前|前回|前に|この前|先日)(?:の会話で)?(?:私が)?(?:話した|伝えた|教えた)"
    r"(?!時|とき|頃|ころ)"
)
_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_JAPANESE_DATE = re.compile(r"(?<!\d)(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日(?!\d)")
_QUOTED_AS_OF_DAY = re.compile(
    r'[「『“"`]\s*(?P<date>\d{4}(?:-\d{2}-\d{2}|年\s*\d{1,2}月\s*\d{1,2}日))\s*[」』”"`]\s*'
    r"(?P<anchor>時点)(?:の|では|で)[^。！？!?；;\r\n]+[。！？!?]?"
)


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
    text = _PAST_AS_EVIDENCE.sub("", unquoted_text(message))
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
    # Keep quoted names available for matching, but quoted dates/example text cannot widen recall.
    unquoted = unquoted_text(value)
    requested_time = _PAST_AS_EVIDENCE.sub("", unquoted)
    temporal: Literal["past", "current", "comparison"] | None = None
    if asks_for_time_comparison(value):
        temporal = "comparison"
    elif _TURN_NOW.search(requested_time):
        temporal = "current"
    elif _PAST.search(requested_time):
        temporal = "past"
    elif _CURRENT.search(requested_time):
        temporal = "current"
    date_text = unquoted
    # A single direct 「日付」時点の質問 uses the quote as an explicit argument, not as evidence.
    as_of = _QUOTED_AS_OF_DAY.fullmatch(value)
    if as_of and unquoted[as_of.start("anchor"):as_of.end("anchor")] == "時点":
        date_text = as_of["date"]
    on_date = None
    try:
        if date_match := _DATE.search(date_text):
            on_date = date.fromisoformat(date_match[1])
        elif japanese_date := _JAPANESE_DATE.search(date_text):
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
    everyday: StrictBool = False  # Web capability; old Desktop keeps the goal/decision contract.
    quiet_gap: StrictBool = False
    use_memory: StrictBool = True  # New Web sends the live setting; legacy requests keep their contract.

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
        "model_pending", "model_wait", "model_later", "model_unavailable", "model_timeout",
        "model_incomplete", "model_invalid", "model_not_deliverable", "stale", "everyday",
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
    quiet_gap: Literal[True] | None = None
    verify_display: Literal[True] | None = None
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


class ProactiveObserved(ProactiveClaim):
    modality: Literal["display", "speech"]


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
    modern: bool = False
    opens_at: float | None = None
    rate: SpeechRateAdjustment | None = None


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
    memory_id: str | None
    revision: int | None
    expires: float
    intent: InitiativeIntent
    plan_versions: tuple[PersistentMemory, ...]
    transcript_dependencies: tuple[MemoryDependency, ...]
    spoken_line: str | None
    modern: bool = False
    quiet_gap: bool = False
    rate: SpeechRateAdjustment | None = None
    delivery_id: str = ""


@dataclass(frozen=True, slots=True)
class _DisplayOffer:
    token: str
    session_id: str
    memory_id: str | None
    revision: int | None
    expires: float
    plan_versions: tuple[PersistentMemory, ...]
    transcript_dependencies: tuple[MemoryDependency, ...]
    value: ProactivePresentation
    modern: bool = False
    quiet_gap: bool = False
    delivery_id: str = ""


@dataclass(frozen=True, slots=True)
class PresentedInitiative:
    delivery_id: str
    text: str
    dependencies: tuple[MemoryDependency, ...]


@dataclass(frozen=True, slots=True)
class InitiativeReceipt:
    # A paired display/voice authorization can yield two different success
    # receipts, but only the first creates an assistant history entry.
    event: PresentedInitiative | None


class ProactivePolicy:
    """The model may plan; only this policy can make an owner-bound, one-use offer."""

    def __init__(
        self, *, cooldown_seconds: float = 45 * 60, planner: InitiativePlanner | None = None,
        budget: InitiativeReservoir | None = None, everyday_cooldown_seconds: float | None = None,
    ) -> None:
        self._cooldown = cooldown_seconds
        self._everyday_cooldown = (min(cooldown_seconds, 20 * 60) if everyday_cooldown_seconds is None
                                   else everyday_cooldown_seconds)
        self._last_presentation: float | None = None
        self._last_candidate: float | None = None
        self._speech: _SpeechOffer | None = None
        self._delivery: _SpeechOffer | None = None
        self._authorized: _SpeechOffer | None = None
        self._voice_expiry: asyncio.TimerHandle | None = None
        self._display: _DisplayOffer | None = None
        self._display_authorized: str | None = None
        self._display_expiry: asyncio.TimerHandle | None = None
        self._job: _InitiativeJob | None = None
        self._retiring: set[asyncio.Task[InitiativeResult]] = set()
        self._planner = planner
        self._budget = budget
        self._delivered: OrderedDict[str, None] = OrderedDict()
        self._heard_signatures: OrderedDict[str, tuple[bytes, ...]] = OrderedDict()

    @property
    def model_configured(self) -> bool:
        return self._planner is not None and self._budget is not None

    def decide(
        self, options: ProactiveOptions, message: str, scene: Scene, selected: tuple[PersistentMemory, ...],
        *, has_image: bool, turns: int, now: float | None = None, session_id: str = "",
        reply: str = "", recent: tuple[ConversationMessage, ...] = (),
        transcript_dependencies: tuple[MemoryDependency, ...] = (),
        style: ResponseStyle = "balanced",
        share_reply: bool = True,
        rate: SpeechRateAdjustment | None = None,
    ) -> ProactiveDecision:
        if not options.enabled:
            return ProactiveDecision(action="wait", reason="off")
        desktop = _desktop_session(session_id)
        everyday_model = not desktop and options.everyday and options.model_planning and self.model_configured
        if (desktop or options.everyday) and not (options.display or options.speak):
            return ProactiveDecision(action="wait", reason="off")
        unquoted = unquoted_text(normalize("NFKC", message)).strip()
        invited = _voice_invited(unquoted)
        if options.paused or options.quiet or _QUIET.search(unquoted) or _FOCUS_NOW.match(unquoted) or has_image:
            return ProactiveDecision(action="wait", reason="quiet")
        if scene == "consultation" and not invited and not everyday_model:
            return ProactiveDecision(action="wait", reason="quiet")
        if turns < 2:
            return ProactiveDecision(action="wait", reason="not_a_checkpoint")
        at = monotonic() if now is None else now
        is_observed = not desktop and options.everyday
        cooldown = self._everyday_cooldown if is_observed else self._cooldown
        if self._last_presentation is not None and at - self._last_presentation < cooldown:
            return ProactiveDecision(action="wait", reason="cooldown")
        if (is_observed and self._last_candidate is not None
                and at - self._last_candidate < min(_MIN_OFFER_RETRY_SECONDS, cooldown)):
            return ProactiveDecision(action="wait", reason="cooldown")

        if everyday_model:
            if not session_id or not reply:
                return ProactiveDecision(action="wait", reason="model_unavailable")
            return self._prepare(
                session_id, options, message, reply if share_reply else "", recent, scene, selected, at,
                transcript_dependencies, modern=True, style=style, rate=rate,
            )

        # A low-cost social opening after an invitation or a clear conversational pause.
        # It does not need a goal, saved memory, model request, or idle polling.
        if (not desktop and options.everyday and options.display and session_id
                and scene in {"casual", "general"}
                and (_SOCIAL_INVITE.fullmatch(unquoted) or _SOCIAL_REST.fullmatch(unquoted))):
            line = _EVERYDAY_REST_LINE if _SOCIAL_REST.fullmatch(unquoted) else _EVERYDAY_LINE
            return self._offer(
                None, "continue_topic", session_id, at, voice=options.speak,
                preview=line, spoken_line=line,
                presentation="visible", recordable=True,
            )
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
                    transcript_dependencies=transcript_dependencies if desktop or options.everyday else (),
                    recordable=not desktop and options.everyday,
                )
        return ProactiveDecision(action="wait", reason="no_related_goal")

    def _prepare(
        self, session_id: str, options: ProactiveOptions, message: str, reply: str,
        recent: tuple[ConversationMessage, ...], scene: Scene, selected: tuple[PersistentMemory, ...], at: float,
        transcript_dependencies: tuple[MemoryDependency, ...],
        *, modern: bool = False, style: ResponseStyle = "balanced", rate: SpeechRateAdjustment | None = None,
    ) -> ProactiveDecision:
        if self._job is not None and self._job.expires > at:
            return ProactiveDecision(action="wait", reason="cooldown")
        # The current turn has a separate privacy gate. Older turns need not share its origin/permission.
        previous = None if modern else next(
            (row for row in reversed(recent) if row.role == "user" and row.visual_scope is None), None)
        if not all(safe_initiative_text(text) for text in (message, reply, previous.content if previous else None)):
            return ProactiveDecision(action="wait", reason="model_unavailable")
        versions = tuple(
            item for item in selected
            if can_follow_initiative(item, "continue_topic") and options.use_memory
            and not is_local_visual_decision(item)
            and (not modern or (item.timeline.topic and item.timeline.scope in {None, scene}
                and (not is_shared_decision(item) or is_owner_text_decision(item))))
            and all(safe_initiative_text(text) for text in (item.content, item.timeline.topic, item.timeline.scope))
        )[:4]
        if not versions and not modern:
            return ProactiveDecision(action="wait", reason="no_related_goal")
        # This is not ordinary dialogue history blindly copied to the planner.
        # Recover only pairs whose originating turn allowed this exact purpose.
        past: list[tuple[ConversationMessage, ConversationMessage | None]] = []
        if modern:
            for owner, assistant, *_ in dialogue_groups(recent):
                if (not owner.initiative_shareable or owner.visual_scope is not None
                        or (owner.dependencies and not options.use_memory)
                        or not owner.content.strip() or not safe_initiative_text(owner.content)):
                    continue
                share_assistant = (
                    assistant.initiative_shareable and assistant.visual_scope is None
                    and assistant.source == "dialogue" and (options.use_memory or not assistant.dependencies)
                    and assistant.content.strip() and safe_initiative_text(assistant.content)
                )
                past.append((owner, assistant if share_assistant else None))
            past = past[-2:]
        self._discard_pending()
        token = uuid4().hex
        unquoted = _QUOTED.sub("", message)
        open_to_voice = options.speak and (not _NO_VOICE.search(unquoted) if modern else _voice_checkpoint(unquoted))
        desktop = _desktop_session(session_id)
        can_display = options.display if desktop or modern else True
        if not (can_display or open_to_voice):
            return ProactiveDecision(action="wait", reason="model_not_deliverable")
        dependencies = tuple(dict.fromkeys((
            *transcript_dependencies, *(previous.dependencies if previous else ()),
            *(dep for pair in past for utterance in pair if utterance for dep in utterance.dependencies),
        )))
        delay = modern and options.quiet_gap
        ttl = _QUIET_PLAN_TTL_SECONDS if delay else _PLAN_TTL_SECONDS
        job = _InitiativeJob(token, session_id, at + ttl, InitiativeInput(
            scene, previous.content[:280] if previous else None, message[:480], reply[:360],
            tuple(InitiativeSource(item.facet, item.timeline.topic, item.content[:300], item.timeline.scope)
                  for item in versions),
            surface="desktop" if desktop else "web", allow_display=can_display, allow_voice=open_to_voice,
            opportunity=("quiet_gap" if delay else "after_turn") if modern else None, style=style,
            recent_dialogue=tuple(
                InitiativeExchange(owner.content[:240], assistant.content[:180] if assistant else None)
                for owner, assistant in past
            ),
        ), versions, dependencies, open_to_voice, modern=modern, opens_at=at + _QUIET_GAP_SECONDS if delay else None,
            rate=rate)
        self._job = job
        job.expiry = _timer(ttl, lambda: self._expire_job(token))
        # No remote call yet. The originating client must confirm consent *after* the turn.
        return _model_pending(job, at)

    def poll(
        self, request: ProactiveOfferRequest, store: PersistentMemoryStore,
        *, busy: bool = False, now: float | None = None,
    ) -> ProactiveDecision:
        job = self._job
        if job is None or (request.offer, request.session_id) != (job.token, job.session_id):
            return ProactiveDecision(action="wait", reason="stale")
        at = monotonic() if now is None else now
        options = request.options
        desktop = _desktop_session(job.session_id)
        can_display = options.display if desktop or job.modern else True
        if (at >= job.expires or busy or not (options.enabled and options.model_planning)
                or options.paused or options.quiet or ((desktop or job.modern) and not (can_display or options.speak))
                or (job.modern and not options.everyday) or (job.opens_at is not None and not options.quiet_gap)):
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="quiet")
        # A withdrawn source invalidates the whole plan, not just the winning source: it may have influenced the model.
        if ((job.modern and not options.use_memory and (job.versions or job.transcript_dependencies))
                or not _all_versions_active(store, job.versions, job.transcript_dependencies)):
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="stale")
        if job.opens_at is not None and at < job.opens_at:
            return _model_pending(job, at)
        if deferred := job.deferred:
            if not can_display:
                self._discard_pending()
                return ProactiveDecision(action="wait", reason="model_not_deliverable")
            if at < deferred.ready_at:
                return _deferred_pending(job.token, deferred.ready_at, at)
            self._discard_pending()
            return self._offer(
                job.versions[deferred.item_index], deferred.intent, job.session_id, at,
                voice=False, plan_versions=job.versions, preview=deferred.preview, presentation="deferred",
                display=desktop and options.display, recordable=not desktop and options.everyday,
                transcript_dependencies=job.transcript_dependencies,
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
            return _model_pending(job, at)
        if job.task.cancelled():
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="model_unavailable")
        result = job.task.result()
        choice = result.choice
        if choice is None:
            self._discard_pending()
            return ProactiveDecision(action="wait", reason=(
                "model_timeout" if result.failure == "timeout" else
                "model_incomplete" if result.failure == "incomplete" else
                "model_invalid" if result.failure == "invalid" else "model_unavailable"
            ), model_run=result.usage)
        if job.modern:
            self._discard_pending()
            return self._resolve_everyday(job, options, result, at)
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
        if (desktop and choice.action == "prepare") or (
            not can_display and choice.action in {"show", "later"}
        ):
            self._discard_pending()
            return ProactiveDecision(action="wait", reason="model_not_deliverable", model_run=result.usage)
        preview = grounded_preview(choice.preview, item.timeline.topic) or initiative_preview(
            item.timeline.topic, choice.intent,
        )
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
        if not can_display and spoken_line is None:
            return ProactiveDecision(action="wait", reason="model_not_deliverable", model_run=result.usage)
        return self._offer(
            item, choice.intent, job.session_id, at, usage=result.usage,
            voice=spoken_line is not None, spoken_line=spoken_line,
            plan_versions=job.versions, transcript_dependencies=job.transcript_dependencies,
            preview=None if choice.action == "prepare" else spoken_line or preview,
            presentation="prepared" if choice.action == "prepare" else "visible",
            display=desktop and options.display, recordable=not desktop and options.everyday,
        )

    def _resolve_everyday(
        self, job: _InitiativeJob, options: ProactiveOptions, result: InitiativeResult, at: float,
    ) -> ProactiveDecision:
        choice = result.choice
        assert choice is not None
        if choice.action == "wait" and (choice.intent, choice.index, choice.spoken_line) == (None, None, None):
            return ProactiveDecision(action="wait", reason="model_wait", model_run=result.usage)
        if (choice.action not in {"show", "speak"} or choice.intent is None
                or (choice.index is not None and not 0 <= choice.index < len(job.versions))):
            return ProactiveDecision(action="wait", reason="model_invalid", model_run=result.usage)
        item = job.versions[choice.index] if choice.index is not None else None
        if choice.intent != "continue_topic" and (item is None or not _initiative_goal(item)):
            return ProactiveDecision(action="wait", reason="model_invalid", model_run=result.usage)
        line = everyday_line(choice.spoken_line, item.timeline.topic if item else None)
        if not line:
            return ProactiveDecision(action="wait", reason="model_invalid", model_run=result.usage)
        voice = choice.action == "speak" and job.open_to_voice and options.speak
        display = options.display
        if not (voice or display) or _line_signature(line) in self._heard_signatures.get(job.session_id, ()):
            return ProactiveDecision(action="wait", reason="model_not_deliverable", model_run=result.usage)
        return self._offer(
            item, choice.intent, job.session_id, at, usage=result.usage, voice=voice, display=display,
            preview=line, spoken_line=line if voice else None, presentation="visible", recordable=display,
            plan_versions=job.versions, transcript_dependencies=job.transcript_dependencies,
            modern=True, quiet_gap=job.opens_at is not None, rate=job.rate,
        )

    async def _choose(self, planner: InitiativePlanner, context: InitiativeInput, token: str) -> InitiativeResult:
        started = monotonic()
        try:
            timeout = _EVERYDAY_MODEL_TIMEOUT_SECONDS if context.opportunity else _MODEL_TIMEOUT_SECONDS
            async with asyncio.timeout(timeout):
                return await planner.choose(context, token)
        except TimeoutError:
            return InitiativeResult(None, ModelRun(
                model=planner.model, calls=1, elapsed_ms=round((monotonic() - started) * 1000),
            ), failure="timeout")
        except Exception:
            # No silent fallback or retry after a remote failure/decline; the normal conversation is already complete.
            return InitiativeResult(None)

    def _offer(
        self, item: PersistentMemory | None, intent: InitiativeIntent, session_id: str, at: float,
        *, voice: bool, display: bool = False, plan_versions: tuple[PersistentMemory, ...] = (),
        usage: ModelRun | None = None,
        transcript_dependencies: tuple[MemoryDependency, ...] = (),
        preview: str | None = None,
        spoken_line: str | None = None,
        presentation: Literal["prepared", "visible", "deferred"] | None = None,
        recordable: bool = False,
        modern: bool = False, quiet_gap: bool = False, rate: SpeechRateAdjustment | None = None,
    ) -> ProactiveDecision:
        if _desktop_session(session_id) and not (voice or display):
            return ProactiveDecision(action="wait", reason="not_a_checkpoint", model_run=usage)
        # Current Web offers can be cancelled or fail before rendering. Only a
        # verified receipt spends the normal social cadence; a short retry
        # gate guards candidate churn. No receipt exists on the legacy API.
        observable = modern or recordable
        if observable:
            self._last_candidate = at
        else:
            self._last_presentation = at
        delivery_id = uuid4().hex
        token = None
        if voice:
            self._clear_voice()
            token = uuid4().hex
            self._speech = _SpeechOffer(
                token, session_id, item.id if item else None, item.revision if item else None,
                at + _VOICE_TTL_SECONDS, intent,
                plan_versions, transcript_dependencies, spoken_line, modern, quiet_gap, rate, delivery_id,
            )
            self._voice_expiry = _timer(_VOICE_TTL_SECONDS, lambda: self._expire_voice(token))
        label = (item.timeline.topic or _GENERIC_LABEL) if item else "ひとこと"
        display_token = None
        if display or (recordable and preview and presentation != "prepared"):
            self._clear_display()
            display_token = uuid4().hex
            self._display = _DisplayOffer(
                display_token, session_id, item.id if item else None, item.revision if item else None,
                at + _VOICE_TTL_SECONDS, plan_versions,
                transcript_dependencies, ProactivePresentation(label=label, preview=preview,
                    intent=intent if plan_versions else None, presentation=presentation),
                modern, quiet_gap, delivery_id,
            )
            self._display_expiry = _timer(_VOICE_TTL_SECONDS, lambda: self._expire_display(display_token))
        return ProactiveDecision(
            action="suggest", reason="related_goal" if item else "everyday",
            memory_id=item.id if item else None, revision=item.revision if item else None,
            label="ひとこと" if modern else label, speech_offer=token, display_offer=display_token,
            intent=intent if plan_versions and not modern else None,
            preview=None if modern else preview, presentation=presentation, model_run=usage,
            verify_display=True if modern else None,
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
        if any(lease and lease.token == token for lease in (self._speech, self._delivery, self._authorized)):
            self._clear_voice()

    def _clear_voice(self) -> None:
        self._speech = self._delivery = self._authorized = None
        if self._voice_expiry is not None:
            self._voice_expiry.cancel()
            self._voice_expiry = None

    def _expire_display(self, token: str) -> None:
        if self._display is not None and self._display.token == token:
            self._clear_display()

    def _clear_display(self) -> None:
        self._display = None
        self._display_authorized = None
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

        if any(offer and other(offer.session_id) for offer in (self._speech, self._delivery, self._authorized)):
            self._clear_voice()
        if self._display and other(self._display.session_id):
            self._clear_display()
        if self._job and other(self._job.session_id):
            self._discard_pending()

    def invalidate(self, session_id: str) -> None:
        if any(lease and lease.session_id == session_id for lease in (self._speech, self._delivery, self._authorized)):
            self._clear_voice()
        if self._display and self._display.session_id == session_id:
            self._clear_display()
        if self._job and self._job.session_id == session_id:
            self._discard_pending()

    def cancel(self, request: ProactiveCancel) -> None:
        if any(offer and (offer.session_id, offer.token) == (request.session_id, request.offer)
               for offer in (self._job, self._display, self._speech, self._delivery, self._authorized)):
            self.invalidate(request.session_id)

    def present(
        self, request: ProactiveClaim, store: PersistentMemoryStore, *, busy: bool = False, now: float | None = None,
    ) -> ProactivePresentation | None:
        offer = self._display
        if offer is None or (request.offer, request.session_id) != (offer.token, offer.session_id):
            return None
        is_desktop = _desktop_session(offer.session_id)
        if (not is_desktop and not offer.modern) or self._display_authorized is not None:
            return None
        at = monotonic() if now is None else now
        options = request.options
        dependencies = _offer_dependencies(offer, store)
        if (at >= offer.expires or busy or not (options.enabled and options.display) or options.paused or options.quiet
                or (offer.plan_versions and not options.model_planning) or not _everyday_offer_allowed(offer, options)
                or dependencies is None or (dependencies and not options.use_memory)):
            self._clear_display()
            return None
        if is_desktop:
            self._clear_display()  # Legacy Desktop's render authorization remains one-use and has no /heard.
        else:
            self._display_authorized = offer.token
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
        return _spoken_offer(lease)

    def delivery_pending(self, token: str) -> bool:
        return self._delivery is not None and self._delivery.token == token

    def delivery_rate(self, token: str) -> SpeechRateAdjustment | None:
        return self._delivery.rate if self._delivery and self._delivery.token == token else None

    def deliver(
        self, request: ProactiveClaim, store: PersistentMemoryStore, *, busy: bool = False, now: float | None = None,
    ) -> bool:
        lease = self._delivery
        if lease is None or (request.offer, request.session_id) != (lease.token, lease.session_id):
            return False
        self._delivery = None
        allowed = self._may_speak(request.options, lease, store, busy=busy, at=monotonic() if now is None else now)
        if allowed and request.options.everyday and not _desktop_session(lease.session_id):
            self._authorized = lease  # Authorization does not count as voice playback.
        else:
            self._clear_voice()
        return allowed

    def _may_speak(
        self, options: ProactiveOptions, lease: _SpeechOffer, store: PersistentMemoryStore, *, busy: bool, at: float,
    ) -> bool:
        if at >= lease.expires or busy or not options.enabled or not options.speak or options.paused or options.quiet:
            return False
        if not _everyday_offer_allowed(lease, options):
            return False
        if lease.plan_versions:
            return options.model_planning and options.use_memory and _all_versions_active(
                store, lease.plan_versions, lease.transcript_dependencies)
        dependencies = _offer_dependencies(lease, store)
        return dependencies is not None and (options.use_memory or not dependencies)

    def observe(
        self, request: ProactiveObserved, store: PersistentMemoryStore,
        *, busy: bool = False, now: float | None = None,
    ) -> InitiativeReceipt | None:
        options = request.options
        if (not options.everyday or _desktop_session(request.session_id)
                or busy or not options.enabled or options.paused or options.quiet):
            return None
        at = monotonic() if now is None else now
        offer = self._display if request.modality == "display" else self._authorized
        if offer is None or at >= offer.expires or (request.offer, request.session_id) != (
            offer.token, offer.session_id,
        ) or (offer.plan_versions and not options.model_planning) or not _everyday_offer_allowed(offer, options):
            return None
        if isinstance(offer, _DisplayOffer):
            if offer.modern and self._display_authorized != offer.token:
                return None
            text = offer.value.preview if options.display and offer.value.presentation != "prepared" else None
            self._clear_display()
        else:
            text = _spoken_offer(offer) if options.speak else None
            self._clear_voice()
        dependencies = _offer_dependencies(offer, store)
        if not text or dependencies is None or (dependencies and not options.use_memory):
            return None
        if offer.delivery_id in self._delivered:
            return InitiativeReceipt(event=None)
        self._delivered[offer.delivery_id] = None
        if len(self._delivered) > 32:
            self._delivered.popitem(last=False)
        self._last_presentation = at
        if offer.modern:
            signature = _line_signature(text)
            seen = self._heard_signatures.get(request.session_id, ())
            if signature not in seen:
                self._heard_signatures[request.session_id] = (*seen[-3:], signature)
                self._heard_signatures.move_to_end(request.session_id)
                if len(self._heard_signatures) > 32:
                    self._heard_signatures.popitem(last=False)
        return InitiativeReceipt(PresentedInitiative(offer.delivery_id, text, dependencies))

    async def aclose(self) -> None:
        self.interfere()
        self._delivered.clear()
        self._heard_signatures.clear()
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


def _model_pending(job: _InitiativeJob, at: float) -> ProactiveDecision:
    return ProactiveDecision(
        action="pending", reason="model_pending", plan_offer=job.token,
        quiet_gap=True if job.opens_at is not None else None,
        retry_after_ms=max(1, round((job.opens_at - at) * 1000)) if job.opens_at and at < job.opens_at else None,
    )


def _everyday_offer_allowed(offer: _SpeechOffer | _DisplayOffer, options: ProactiveOptions) -> bool:
    return not offer.modern or (options.everyday and options.model_planning
        and (options.quiet_gap or not offer.quiet_gap)
        and (options.use_memory or not (offer.plan_versions or offer.transcript_dependencies)))


def _line_signature(text: str) -> bytes:
    normalized = re.sub(r"[\s。！？!?、,」『』「]", "", normalize("NFKC", text)).casefold()
    return blake2s(normalized.encode("utf-8"), digest_size=16).digest()


def _desktop_session(session_id: str) -> bool:
    return session_id.startswith("desk-")


def _spoken_offer(offer: _SpeechOffer) -> str | None:
    return offer.spoken_line if offer.plan_versions or offer.spoken_line else _SPEECH_LINES[offer.intent]


def _offer_dependencies(
    offer: _SpeechOffer | _DisplayOffer, store: PersistentMemoryStore,
) -> tuple[MemoryDependency, ...] | None:
    if not _all_versions_active(store, offer.plan_versions, offer.transcript_dependencies):
        return None
    dependencies = list(offer.transcript_dependencies)
    dependencies.extend((item.id, item.revision, item.content_hash) for item in offer.plan_versions)
    if offer.memory_id:
        item = next((
            row for row in store.active() if (row.id, row.revision) == (offer.memory_id, offer.revision)
        ), None)
        if item is None:
            return None
        dependencies.append((item.id, item.revision, item.content_hash))
    return tuple(dict.fromkeys(dependencies))


def _timer(seconds: int, callback: Callable[[], None]) -> asyncio.TimerHandle | None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None  # Synchronous offline evaluation still enforces expiry at claim/poll.
    return loop.call_later(seconds, callback)


def _initiative_goal(memory: PersistentMemory) -> bool:
    return memory.enabled and memory.facet in {"project", "goal"} and memory.timeline.horizon in {"ongoing", "stable"}


def initiative_topic_candidate(
    message: str, scene: Scene, active: tuple[PersistentMemory, ...],
) -> tuple[PersistentMemory, ...]:
    """Supply a named current goal, not an answer to the foreground recall question."""
    unquoted = unquoted_text(normalize("NFKC", message)).casefold()
    if (not _NEXT_STEP.search(unquoted) or _QUIET.search(unquoted) or _FOCUS_NOW.match(unquoted.strip())
            or _TOPIC_CHANGE.match(unquoted.strip()) or _PAST.search(unquoted)
            or _DATE.search(unquoted) or _JAPANESE_DATE.search(unquoted)):
        return ()
    matches: list[PersistentMemory] = []
    for item in active:
        if not _initiative_goal(item) or item.timeline.scope not in {None, scene}:
            continue
        original = item.timeline.topic
        if not original or not all(safe_initiative_text(text) for text in (original, item.content)):
            continue
        topic = normalize("NFKC", original).casefold().strip()
        if len(topic) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(topic)}(?![a-z0-9])", unquoted):
            matches.append(item)
            if len(matches) > 1:
                return ()
    return tuple(matches)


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
