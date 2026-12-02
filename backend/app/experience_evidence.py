from __future__ import annotations

import re
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.adaptive_contract import AXES, GUIDANCE_FACETS, AdaptiveRule, InteractionGuidance, Scene
from app.adaptive_policy import extract_rule_spans, former_feedback, may_reflect, transient_feedback
from app.conversation import DialoguePurpose, MemoryDependency
from app.interaction_guidance import extract_guidance_spans
from app.longitudinal_memory import MemoryTimeline
from app.model_usage import ModelRun
from app.persistent_memory import MemoryFacet, MemoryKind
from app.personal_openai import OpenAIFailure

TurnId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
SessionId = Annotated[str, StringConstraints(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
Operation = Literal["remember", "update", "withdraw"]
ProposalSource = Literal["rules", "model"]
LookupPurpose = Literal["connect_experience", "compare_preference", "check_correction"]

MAX_TURNS = 10
MAX_WINDOW_CHARS = 4000
MAX_ASSISTANT_TURN_CHARS = 400
MAX_ASSISTANT_WINDOW_CHARS = 1600
MAX_ASSISTANT_DEPENDENCIES = 64
MAX_APPROVED = 6
MAX_DRAFTS = 6
MAX_EVIDENCE = 4
MAX_REFLECTION_LOOKUPS = 2
MAX_FEEDBACK_SPANS = 3

PERMITTED_MOTION_TAGS = frozenset({
    "wave", "welcome", "delight", "surprise", "ponder", "puzzle", "reassure", "listen", "nod", "explain",
    "contrast", "lean", "aside", "focus", "idleshift", "idle_shift",
})
PERMITTED_PERFORMANCE_TAGS = PERMITTED_MOTION_TAGS | frozenset({
    "camera-wave", "camera-nod", "simulation-wave", "simulation-nod", "simulation-present", "camera-present",
    "presence", "shared-object", "shared-image", "shared-image-selected", "shared-image-observed",
})
PERMITTED_SELECTIONS = PERMITTED_MOTION_TAGS | frozenset({
    "neutral", "greeting", "celebrate", "reflection", "empathy", "serious", "agreement",
    "explanation", "curiosity", "humor",
})
PERMITTED_STATE_CHANGES = frozenset({
    "topic-changed", "explicit-correction", "correction", "shared-focus-changed", "generation-interrupted",
})
_QUOTED_SETTING_START = (
    r"(?:前の|以前の|前回の|前に頼んだ|この前の)[「『]"
    r"(?P<label>[ぁ-んァ-ヶ一-鿿々ー、・ 　]{2,42})[」』](?:は|を)"
)
_QUOTED_SETTING = re.compile(_QUOTED_SETTING_START + r"(?:取り消|とりけ|撤回|訂正|変更|修正|やめ|無効)")
_EXPLICIT_QUOTED_WITHDRAWAL = re.compile(
    r"(?:^|(?<=[。！!；;\r\n]))[ \t]*" + _QUOTED_SETTING_START
    + r"(?:(?:撤回|取り消)し(?:たい(?:な|です)?|て(?:ください|ほしい(?:な)?|ね)?|ます)|撤回する|取り消す)"
      r"(?=\s*(?:[。！!；;\r\n]|$))"
)


def safe_tags(tags: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(tag for tag in tags if tag in PERMITTED_PERFORMANCE_TAGS))[:8]


def safe_selection(tags: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(tag.lower() for tag in tags if tag.lower() in PERMITTED_SELECTIONS))[:8]


def safe_state_changes(tags: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(tag for tag in tags if tag in PERMITTED_STATE_CHANGES))[:8]


def safe_user_text(text: str) -> bool:
    if may_reflect(text):
        return True
    # A short quotation naming one's earlier setting may be essential for an explicit
    # correction. It still must parse as a known setting, not quoted speech or commands.
    setting = _QUOTED_SETTING.search(text)
    if setting is None:
        return False
    label = setting.group("label")
    scopes = ("にしてほしい", "してほしい")
    if not any(extract_rule_spans(label + ending) or extract_guidance_spans(label + ending) for ending in scopes):
        return False
    start, end = setting.span("label")
    return may_reflect(text[:start - 1] + label + text[end + 1:])


def explicit_quoted_withdrawal(text: str) -> tuple[str, AdaptiveRule | InteractionGuidance] | None:
    """Recognize one affirmative withdrawal of a named, single-axis or single-facet policy."""
    if not safe_user_text(text):
        return None
    matches = tuple(_EXPLICIT_QUOTED_WITHDRAWAL.finditer(text))
    if len(matches) != 1:
        return None
    label = matches[0].group("label")
    rules: set[AdaptiveRule | InteractionGuidance] = {
        rule for suffix in ("にしてほしい", "してほしい")
        for span in extract_rule_spans(label + suffix) for rule in span.rules if span.action == "remember"
    }
    rules.update(
        guidance for suffix in ("にしてほしい", "してほしい")
        for span in extract_guidance_spans(label + suffix) for guidance in span.items
    )
    if len(rules) != 1:
        return None
    return matches[0].group().strip(), rules.pop()


FeedbackKind = Literal["evaluation", "change_request", "correction", "withdrawal"]
FeedbackScope = Literal["ongoing", "temporary", "unspecified"]
FeedbackTarget = Literal[
    "explanation", "speech_speed", "speech_pause", "motion", "gaze", "expression", "backchannel", "support", "reply",
]
_FEEDBACK_CLAUSE = re.compile(r"[。！？!?；;\r\n]+|けれども?|けど|ただし")
_FEEDBACK_PRIOR = re.compile(r"^(?:あの[、，\s]*)?(?:今の|先ほどの|さっきの|その|直前の)")
_FEEDBACK_FUTURE = re.compile(r"今後|これから|次から|毎回|普段|いつも|日頃|この先")
_FEEDBACK_RETRACT = re.compile(r"撤回|取り消|とりけ|無効に|やめに")
_FEEDBACK_NOT_RETRACT = re.compile(r"撤回し(?:ない|たくない)|取り消(?:さない|したくない)|無効に(?:しない|したくない)")
_FEEDBACK_CORRECTION = re.compile(r"訂正|言い直|変更|やっぱり|勘違い|という意味じゃな")
_FEEDBACK_EVALUATION = re.compile(
    r"(?:分か|わか)り(?:やす|にく)かった|(?:聞|聴)き(?:やす|にく)かった|"
    r"(?:大き|小さ|速|早|遅|長|短|多|少)すぎ(?:た|る|ます)|"
    r"(?:助か|落ち着|安心し|ありがた|良か|よか|合ってい|気になっ)(?:っ?た|ました)|"
    r"ちょうどよかった"
)
_FEEDBACK_REQUEST = re.compile(
    r"ほしい|欲しい|お願い|を希望|もらえ|してくれ|くれると|控えて|抑えて|短くして|"
    r"ゆっくり(?:話して|読み上げて)|まず聞いて|聞くだけ|詰めて|置いて|戻して"
)
_FEEDBACK_TARGETS: tuple[tuple[FeedbackTarget, re.Pattern[str]], ...] = (
    ("speech_pause", re.compile(r"文間|文と文|間合い|間隔|文の間|一呼吸|間が(?:長|短)")),
    ("speech_speed", re.compile(r"話速|読み上げ.{0,8}(?:速|早|遅)|(?:話す|声の)速さ|(?:ゆっくり|速めに|早口で)話")),
    ("gaze", re.compile(r"視線|目線|目を(?:合わせ|そら)")),
    ("expression", re.compile(r"表情|笑顔|眉|口元")),
    ("backchannel", re.compile(r"相[づず]ち|うなずき|頷き")),
    ("motion", re.compile(r"仕草|しぐさ|身振り|ジェスチャー|動き|手振り|姿勢")),
    ("support", re.compile(r"助言|アドバイス|話を聞|選択肢|受け止め")),
    ("explanation", re.compile(r"説明|解説|具体例|全体像|原理")),
    ("reply", re.compile(r"返事|回答|返答|話し方|言い方")),
)


class OwnerFeedback(BaseModel):
    """A bounded owner statement in RAM, not an interpretation of satisfaction."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: FeedbackKind
    scope: FeedbackScope
    target: FeedbackTarget
    start: int = Field(ge=0, le=998)
    end: int = Field(ge=2, le=1000)
    target_turn_id: TurnId | None = None  # A possible referent within the same finalized session window.

    @model_validator(mode="after")
    def check_span(self) -> OwnerFeedback:
        if self.end - self.start < 2:
            raise ValueError("Feedback must refer to one concrete owner span.")
        return self


def observe_owner_feedback(message: str, previous_turn_id: str | None = None) -> tuple[OwnerFeedback, ...]:
    """Classify explicit Japanese clauses; silence, engagement and delivery are not inputs."""
    if not 2 <= len(message) <= 1000 or not safe_user_text(message):
        return ()
    observed = []
    start = 0
    for boundary in (*_FEEDBACK_CLAUSE.finditer(message), None):
        end = boundary.start() if boundary is not None else len(message)
        raw = message[start:end]
        text = raw.strip()
        offset = start + len(raw) - len(raw.lstrip())
        start = boundary.end() if boundary is not None else end
        if len(text) < 2 or not safe_user_text(text) or former_feedback(text):
            continue
        prior = _FEEDBACK_PRIOR.search(text) is not None
        targets = tuple(item for item, marker in _FEEDBACK_TARGETS if marker.search(text))
        specific = tuple(item for item in targets if item != "reply")
        if len(specific) > 1:
            continue  # Leave mixed clauses unclassified, rather than assigning multiple modalities to one label.
        target = next(iter(specific or targets), None)
        if target is None:
            if not prior:
                continue
            target = "reply"
        kind: FeedbackKind
        if _FEEDBACK_NOT_RETRACT.search(text):
            continue
        if _FEEDBACK_RETRACT.search(text):
            kind = "withdrawal"
        elif _FEEDBACK_CORRECTION.search(text) and _FEEDBACK_REQUEST.search(text):
            kind = "correction"
        elif _FEEDBACK_REQUEST.search(text):
            kind = "change_request"
        elif _FEEDBACK_EVALUATION.search(text):
            kind = "evaluation"
        else:
            continue
        scope: FeedbackScope = (
            "temporary" if transient_feedback(text) else "ongoing" if _FEEDBACK_FUTURE.search(text) else "unspecified"
        )
        observed.append(OwnerFeedback(
            kind=kind, scope=scope, target=target, start=offset, end=offset + len(text),
            target_turn_id=previous_turn_id if prior else None,
        ))
    return tuple(observed[-MAX_FEEDBACK_SPANS:])


SpeechMilestone = Literal["started", "completed", "stopped", "failed"]
SegmentIndex = Annotated[int, Field(ge=0, le=31, strict=True)]
ShortTag = Annotated[str, StringConstraints(max_length=32)]
VoiceRatePercent = Annotated[int, Field(ge=60, le=160, strict=True)]
CadenceWaitMs = Annotated[int, Field(ge=1, le=2000, strict=True)]
SelectedRatePercent = Annotated[int, Field(ge=80, le=120, strict=True)]
SelectedGapMs = Annotated[int, Field(ge=0, le=700, strict=True)]


def safe_selected_policy(tags: tuple[str, ...]) -> tuple[str, ...]:
    scenes = get_args(Scene)
    safe = []
    for tag in tags:
        parts = tag.split(":")
        if parts[0] in scenes and (
            (len(parts) == 2 and parts[1] in GUIDANCE_FACETS)
            or (len(parts) == 3 and parts[1] in AXES and parts[2] in {"less", "normal", "more"})
        ):
            safe.append(tag)
    return tuple(dict.fromkeys(safe))[:8]


class PresentationReport(BaseModel):
    """Local client acknowledgment, not a claim that the user saw, heard or liked it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    displayed: bool = False
    speech: SpeechMilestone | None = None
    segment: SegmentIndex | None = None
    motions: tuple[ShortTag, ...] = Field(default=(), max_length=8)
    rate_percent: VoiceRatePercent | None = None
    cadence_wait_ms: CadenceWaitMs | None = None

    @model_validator(mode="after")
    def require_meaningful_acknowledgment(self) -> PresentationReport:
        if not (self.displayed or self.speech is not None or self.motions):
            raise ValueError("At least one presentation acknowledgment is required.")
        if self.segment is not None and self.speech is None:
            raise ValueError("A segment index is meaningful only for a speech milestone.")
        if any(motion.lower() not in PERMITTED_MOTION_TAGS for motion in self.motions):
            raise ValueError("Unknown motion acknowledgment.")
        if (self.rate_percent is not None or self.cadence_wait_ms is not None) and (
            self.speech != "started" or self.segment is None
        ):
            raise ValueError("Voice delivery details require a started segment.")
        if self.segment == 0 and self.cadence_wait_ms is not None:
            raise ValueError("The first playback segment has no preceding intentional gap.")
        return self


class SpeechReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    milestone: SpeechMilestone
    segment: SegmentIndex


class VoiceDelivery(BaseModel):
    """Local started-segment acknowledgement, not synthesis elapsed time or listener feedback."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    segment: SegmentIndex
    rate_percent: VoiceRatePercent | None = None
    cadence_wait_ms: CadenceWaitMs | None = None


class SpeechDelivery(BaseModel):
    """Counts refer to acknowledged browser segments, never a whole reply or user perception."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    started: int = Field(default=0, ge=0, le=32)
    completed: int = Field(default=0, ge=0, le=32)
    interrupted: int = Field(default=0, ge=0, le=32)
    failed: int = Field(default=0, ge=0, le=32)
    pending: int = Field(default=0, ge=0, le=32)
    unconfirmed: int = Field(default=0, ge=0, le=32)


def summarize_speech(receipts: tuple[SpeechReceipt, ...]) -> SpeechDelivery:
    segments: dict[int, set[SpeechMilestone]] = {}
    for receipt in receipts:
        segments.setdefault(receipt.segment, set()).add(receipt.milestone)
    counts = {name: 0 for name in SpeechDelivery.model_fields}
    for milestones in segments.values():
        started = "started" in milestones
        counts["started"] += int(started)
        if "failed" in milestones:
            counts["failed"] += 1
        elif "stopped" in milestones:
            counts["interrupted"] += 1
        elif "completed" in milestones:
            # Transport can reorder acknowledgments. A terminal event alone proves neither a
            # successful start nor completed playback; contradictory outcomes remain conservative.
            counts["completed" if started else "unconfirmed"] += 1
        elif started:
            counts["pending"] += 1
    return SpeechDelivery(**counts)


class ExperiencePresentation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: TurnId
    generated_reply: bool = False
    text_displayed: bool = False
    speech: tuple[SpeechReceipt, ...] = Field(default=(), max_length=128)
    speech_delivery: SpeechDelivery = Field(default_factory=SpeechDelivery)
    selected: tuple[ShortTag, ...] = Field(default=(), max_length=8)
    motions_started: tuple[ShortTag, ...] = Field(default=(), max_length=8)
    observed: tuple[ShortTag, ...] = Field(default=(), max_length=8)
    state_changes: tuple[ShortTag, ...] = Field(default=(), max_length=8)
    selected_speed_percent: SelectedRatePercent | None = None
    selected_gap_ms: SelectedGapMs | None = None
    selected_policy: tuple[ShortTag, ...] = Field(default=(), max_length=8)
    voice: tuple[VoiceDelivery, ...] = Field(default=(), max_length=32)

    @property
    def has_delivery_details(self) -> bool:
        return bool(
            self.voice or self.selected_policy or self.selected_speed_percent or self.selected_gap_ms is not None
        )

    def without_delivery_details(self) -> ExperiencePresentation:
        return self.model_copy(update={
            "selected_speed_percent": None, "selected_gap_ms": None, "selected_policy": (), "voice": (),
        })

    def acknowledge(self, report: PresentationReport) -> ExperiencePresentation:
        speech = self.speech
        voice = self.voice
        if report.speech is not None:
            receipt = SpeechReceipt(milestone=report.speech, segment=report.segment or 0)
            if receipt not in speech:
                speech += (receipt,)
            if report.segment is not None and (report.rate_percent is not None or report.cadence_wait_ms is not None):
                if not any(item.segment == report.segment for item in voice):
                    voice += (VoiceDelivery(
                        segment=report.segment, rate_percent=report.rate_percent,
                        cadence_wait_ms=report.cadence_wait_ms,
                    ),)
        return self.model_copy(update={
            "text_displayed": self.text_displayed or report.displayed,
            "speech": speech,
            "speech_delivery": summarize_speech(speech),
            "voice": voice,
            "motions_started": tuple(dict.fromkeys((*self.motions_started, *(m.lower() for m in report.motions))))[:8],
        })


class ExperienceTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: TurnId
    message: str = Field(max_length=1000)
    scene: Scene
    performed: tuple[str, ...] = Field(default=(), max_length=8)
    observed: tuple[str, ...] = Field(default=(), max_length=8)
    assistant_reply: str | None = Field(default=None, max_length=MAX_ASSISTANT_TURN_CHARS)
    assistant_dependencies: tuple[MemoryDependency, ...] = Field(
        default=(), max_length=MAX_ASSISTANT_DEPENDENCIES, exclude=True,
    )
    presentation: ExperiencePresentation | None = None
    purpose: DialoguePurpose | None = None
    feedback: tuple[OwnerFeedback, ...] = Field(default=(), max_length=MAX_FEEDBACK_SPANS)
    delivery_shareable: bool = Field(default=False, exclude=True)

    def without_assistant(self) -> ExperienceTurn:
        return self.model_copy(update={
            "assistant_reply": None, "assistant_dependencies": (), "delivery_shareable": False,
            "presentation": self.presentation.without_delivery_details() if self.presentation else None,
        })

    def for_review(self, *, include_assistant: bool, use_memory: bool) -> ExperienceTurn:
        evidence = self.presentation
        # A played fragment cannot upgrade the unplayed rest of a generated reply. Retain the
        # full text only after UI acknowledgment and the same memory-use consent as its sources.
        share = include_assistant and (use_memory or not self.assistant_dependencies)
        if not share or not (self.delivery_shareable or (evidence and evidence.text_displayed)):
            reviewed = self.without_assistant()
        else:
            reviewed = self if (evidence and evidence.text_displayed) else self.model_copy(update={
                "assistant_reply": None,
            })
            if evidence and not self.delivery_shareable:
                reviewed = reviewed.model_copy(update={"presentation": evidence.without_delivery_details()})
        # Legacy tags (including inspected stage snapshots) may be planned or unrelated.
        return reviewed.model_copy(update={"performed": evidence.motions_started if evidence else ()})


class ApprovedMemoryRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: TurnId
    revision: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=500)
    kind: MemoryKind
    facet: MemoryFacet
    rules: tuple[AdaptiveRule, ...] = Field(max_length=7)
    guidance: tuple[InteractionGuidance, ...] = Field(default=(), max_length=3)
    timeline: MemoryTimeline = Field(default_factory=MemoryTimeline)


class ExperienceWindow(BaseModel):
    """Immutable finalized turns; optional assistant text is context, not evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turns: tuple[ExperienceTurn, ...] = Field(max_length=MAX_TURNS)
    approved: tuple[ApprovedMemoryRef, ...] = Field(max_length=MAX_APPROVED)
    allow_related_lookup: bool = False

    @model_validator(mode="after")
    def validate_total_budget(self) -> ExperienceWindow:
        if sum(len(turn.message) for turn in self.turns) > MAX_WINDOW_CHARS:
            raise ValueError("Experience window exceeds its input budget.")
        if sum(len(turn.assistant_reply or "") for turn in self.turns) > MAX_ASSISTANT_WINDOW_CHARS:
            raise ValueError("Assistant context exceeds its input budget.")
        if len({turn.turn_id for turn in self.turns}) != len(self.turns):
            raise ValueError("A committed turn can enter the window only once.")
        return self


class EvidenceReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: TurnId
    quote: str = Field(min_length=2, max_length=500)


class EvidenceSpan(EvidenceReference):
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class ExperienceDraft(BaseModel):
    """Untrusted model output. All fields are required for strict structured output."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: MemoryKind
    facet: MemoryFacet
    operation: Operation
    rules: tuple[AdaptiveRule, ...] = Field(max_length=7)
    guidance: tuple[InteractionGuidance, ...] = Field(default=(), max_length=3)
    evidence: tuple[EvidenceReference, ...] = Field(min_length=1, max_length=MAX_EVIDENCE)
    target_id: TurnId | None
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=260)] | None

    @model_validator(mode="after")
    def validate_operation(self) -> ExperienceDraft:
        if (self.rules or self.guidance) and (self.kind, self.facet) != ("semantic", "preference"):
            raise ValueError("Only a semantic preference may affect behavior.")
        if len({(rule.scene, rule.axis) for rule in self.rules}) != len(self.rules):
            raise ValueError("An operation must not conflict with itself.")
        if len({(rule.scene, rule.facet) for rule in self.guidance}) != len(self.guidance):
            raise ValueError("A guidance proposal must not conflict with itself.")
        if (self.operation == "remember") != (self.target_id is None):
            raise ValueError("Updating or withdrawing an item requires one known ID.")
        if self.operation == "withdraw" and (
            not (self.rules or self.guidance) or any(rule.level != "normal" for rule in self.rules)
        ):
            raise ValueError("A withdrawal must name the typed behavior it removes.")
        return self


class ExperienceModelOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    drafts: tuple[ExperienceDraft, ...] = Field(max_length=MAX_DRAFTS)


class ReflectionModelFailure(RuntimeError):
    """Only a sanitized reason can cross the adapter boundary."""

    def __init__(self, failure: OpenAIFailure) -> None:
        super().__init__(failure)
        self.failure = failure


class ExperienceLookup(BaseModel):
    """The model may select an owner quote, but cannot supply a search query or ID."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    anchor: EvidenceReference
    purpose: LookupPurpose


class LookupOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    purpose: LookupPurpose
    status: Literal["invalid_anchor", "duplicate_anchor", "no_eligible_record", "added"]
    related_turn_id: TurnId | None = None
    approved_id: TurnId | None = None  # Knowable only after the local store and revision checks pass.


class VerificationChanges(BaseModel):
    """Measured changes to admitted drafts, not an automatic quality judgment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    initial: int = Field(ge=0, le=MAX_DRAFTS)
    final: int = Field(ge=0, le=MAX_DRAFTS)
    retained: int = Field(ge=0, le=MAX_DRAFTS)
    revised: int = Field(ge=0, le=MAX_DRAFTS)
    dropped: int = Field(ge=0, le=MAX_DRAFTS)
    added: int = Field(ge=0, le=MAX_DRAFTS)


class ExperienceExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    drafts: tuple[ExperienceDraft, ...] = Field(max_length=MAX_DRAFTS)
    run: ModelRun | None = None
    lookups: tuple[ExperienceLookup, ...] = Field(default=(), max_length=MAX_REFLECTION_LOOKUPS)


class ExperienceVerification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    window: ExperienceWindow
    initial_drafts: tuple[ExperienceDraft, ...] = Field(max_length=MAX_DRAFTS)
    lookup_outcomes: tuple[LookupOutcome, ...] = Field(default=(), max_length=MAX_REFLECTION_LOOKUPS)


class ExperienceMatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: TurnId
    revision: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=500)


class ExperienceProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: TurnId
    content: str = Field(min_length=2, max_length=500)
    kind: MemoryKind
    facet: MemoryFacet
    operation: Operation
    source: ProposalSource
    evidence: tuple[EvidenceSpan, ...] = Field(min_length=1, max_length=MAX_EVIDENCE)
    rules: tuple[AdaptiveRule, ...] = Field(max_length=7)
    guidance: tuple[InteractionGuidance, ...] = Field(default=(), max_length=3)
    matches: tuple[ExperienceMatch, ...] = Field(max_length=MAX_APPROVED)
    target_id: TurnId | None
    decision: Literal["pending", "approved", "rejected"] = "pending"
    memory_id: TurnId | None = None
    review: OwnerFeedback | None = None
