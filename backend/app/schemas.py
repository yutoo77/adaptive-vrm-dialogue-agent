from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from app.automatic_evidence import AutomaticMemoryEvidence
from app.character_profile import CharacterProfile
from app.config import ProviderName
from app.continuity import EmotionalContinuity
from app.conversation import DialoguePurpose
from app.dialogue_deadlines import DialogueTiming
from app.interaction import ResponseStyle
from app.learning_consent import LearningConsentRevision
from app.living_policy import ProactiveDecision, ProactiveOptions
from app.longitudinal_memory import MemorySourceRef, MemoryTimeline
from app.model_usage import ModelRun
from app.performance import PerformancePlan
from app.persistent_memory import MemoryFacet, MemoryKind
from app.scene_direction import StageDirection
from app.speech import SpeechRateAdjustment
from app.vision import TurnVisualContext
from app.visual_decision_learning import LocalSharedVisual
from app.voice_settings import VoiceSettings


class DialogueRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=1000)
    session_id: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    response_style: ResponseStyle = "balanced"
    use_persistent_memory: bool = True
    suggest_memory: bool = False
    adaptive_context: bool = False
    auto_learn_memory: StrictBool = False
    auto_memory_external: StrictBool = False
    memory_consent_revision: LearningConsentRevision | None = None
    auto_learn_adaptation: StrictBool = False
    auto_learn_behavior: StrictBool = False
    auto_adaptation_external: StrictBool = False
    adaptation_consent_revision: LearningConsentRevision | None = None
    shared_learning_target: str | None = Field(default=None, pattern=r"^[a-f0-9-]{36}$")
    shared_learning_focus: Literal["left", "center", "right"] | None = None
    shared_learning_visual: LocalSharedVisual | None = None
    shared_memory_owner_text_external: StrictBool = False
    shared_learning_quarantined: StrictBool = False
    learning_tools: bool = False
    visual_context: TurnVisualContext | None = None
    unavailable_visual_reference: bool = False
    reflect_after_turn: bool = False
    experience_reflection: bool = False
    timed_stage_cues: bool = False
    speech_cadence: bool = False
    stage_policy_stream: bool = False
    speech_rate_adaptation: bool = False
    deep_reasoning: bool = False
    proactive: ProactiveOptions = Field(default_factory=ProactiveOptions)

    @model_validator(mode="after")
    def validate_shared_owner_text_scope(self) -> DialogueRequest:
        if self.shared_learning_target is None and (
            self.shared_memory_owner_text_external or self.shared_learning_focus is not None
            or self.shared_learning_visual is not None
        ):
            raise ValueError("Shared owner-text consent and local focus require a current shared learning target.")
        if self.shared_learning_visual is not None and self.shared_memory_owner_text_external:
            raise ValueError("Local visual learning does not share the owner-text external scope.")
        return self


class SpeechRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=1000)
    voice: VoiceSettings | None = None
    rate_adjustment: SpeechRateAdjustment | None = None


class CommittedSpeechGuidance(BaseModel):
    gap_ms: Literal[0, 180, 360]
    speed_percent: Literal[92, 100, 108]
    speed_source: Literal["approved", "current"] | None = None


class DialogueResponse(BaseModel):
    reply: str
    response_style: ResponseStyle
    performance: PerformancePlan
    continuity: EmotionalContinuity
    provider: ProviderName
    model: str
    request_id: str
    latency_ms: int
    first_text_ms: int
    text_complete_ms: int
    session_id: str
    memory_turns: int
    memory_max_turns: int
    session_summary_available: bool
    relevant_memory_count: int
    saved_memory: PersistentMemoryItem | None = None
    learning_notice: str | None = None
    memory_candidate: MemoryCandidateItem | None = None
    ai_context: AIContextDiagnostics | None = None
    stage_direction: StageDirection | None = None
    speech_guidance: CommittedSpeechGuidance | None = None
    reflection_ready: bool = False
    experience_ready: bool = False
    proactive: ProactiveDecision | None = None


class CandidateConflict(BaseModel):
    id: str
    content: str
    revision: int


class MemoryCandidateItem(BaseModel):
    content: str
    kind: MemoryKind
    facet: MemoryFacet
    conflicts: list[CandidateConflict]
    duplicate: bool


class MemoryReference(BaseModel):
    id: str
    score: float
    method: str


class ToolDiagnostics(BaseModel):
    status: str = "off"
    calls: int = 0
    planner_calls: int = 0
    elapsed_ms: int = 0
    tool_names: tuple[str, ...] = ()
    input_tokens: int | None = None
    output_tokens: int | None = None


class AIContextDiagnostics(BaseModel):
    purpose: DialoguePurpose
    effective_style: ResponseStyle
    input_chars: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    memory_refs: list[MemoryReference]
    retrieved_memory_refs: list[MemoryReference] = Field(default_factory=list)
    retrieval: str
    retrieval_fallback: str | None = None
    retrieval_selection: str | None = None
    retrieval_planner_calls: int = Field(default=0, ge=0, le=1)
    retrieval_planner_run: ModelRun | None = None
    retrieval_ms: int
    preparation_ms: int = Field(default=0, ge=0)
    tools: ToolDiagnostics
    model_run: ModelRun | None = None
    retrieval_mode: str = "literal"
    depth_route: str = "unavailable"
    depth_reserved_usd: float | None = None


class SessionResetResponse(BaseModel):
    session_id: str
    cleared_turns: int
    cleared_emotional_state: bool


class DialogueCancellationResponse(BaseModel):
    session_id: str
    cancelled: bool


class HealthResponse(BaseModel):
    status: Literal["ready", "configuration_error"]
    provider: ProviderName
    model: str
    api_key_configured: bool
    message: str
    session_memory_enabled: bool
    session_memory_max_turns: int
    session_summary_enabled: bool
    emotional_continuity_enabled: bool
    emotional_continuity_max_carry_turns: int
    persistent_memory_enabled: bool
    persistent_memory_count: int
    character: CharacterProfile
    deep_model_configured: bool | None = None
    proactive_model_configured: bool | None = None
    semantic_memory_configured: bool | None = None
    semantic_adaptation_configured: bool | None = None
    visual_decision_learning_configured: bool | None = None
    dialogue_timing: DialogueTiming | None = None


class PersistentMemoryItem(BaseModel):
    id: str
    content: str
    source: Literal["manual", "explicit"]
    created_at: str
    updated_at: str
    use_count: int
    kind: MemoryKind = "semantic"
    facet: MemoryFacet = "general"
    enabled: bool = True
    revision: int = 1
    timeline: MemoryTimeline = Field(default_factory=MemoryTimeline)
    lineage: tuple[MemorySourceRef, ...] = ()
    automatic_evidence: AutomaticMemoryEvidence | None = None


class PersistentMemoryListResponse(BaseModel):
    items: list[PersistentMemoryItem]
    total: int


class PersistentMemoryCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    content: str = Field(min_length=1, max_length=500)
    kind: MemoryKind = "semantic"
    facet: MemoryFacet = "general"
    timeline: MemoryTimeline | None = None


class SharedDecisionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    topic: str = Field(min_length=2, max_length=64)
    choice: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=240)
    approved: StrictBool

    @field_validator("approved")
    @classmethod
    def require_approval(cls, value: bool) -> bool:
        if not value:
            raise ValueError("確認してから長期記憶に残してください。")
        return value


class PersistentMemoryUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    content: str = Field(min_length=1, max_length=500)
    kind: MemoryKind | None = None
    facet: MemoryFacet | None = None
    enabled: bool | None = None
    expected_revision: int | None = Field(default=None, ge=1)
    timeline: MemoryTimeline | None = None


class PersistentMemoryMutationResponse(BaseModel):
    item: PersistentMemoryItem
    created: bool


class PersistentMemoryDeleteResponse(BaseModel):
    id: str
    deleted: bool


class PersistentMemoryClearResponse(BaseModel):
    deleted_count: int


class SpeechHealthResponse(BaseModel):
    status: Literal["ready", "unavailable"]
    provider: Literal["voicevox"]
    speaker_id: int
    engine_version: str | None
    speaker_name: str | None
    style_name: str | None
    credit: str | None
    message: str


class TranscriptionHealthResponse(BaseModel):
    status: Literal["ready"]
    provider: Literal["faster-whisper"]
    model: str
    device: str
    compute_type: str
    model_loaded: bool
    message: str


class TranscriptionResponse(BaseModel):
    text: str
    language: str
    language_probability: float
    audio_duration_seconds: float
    request_id: str
    latency_ms: int
    model_load_ms: int | None = Field(default=None, ge=0)
    inference_ms: int | None = Field(default=None, ge=0)
    runtime_device: str | None = None
    runtime_compute_type: str | None = None
