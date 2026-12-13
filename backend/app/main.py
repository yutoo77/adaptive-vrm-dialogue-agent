from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, Path, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from app.adaptive_contract import AXES, AdaptivePolicy, Scene
from app.adaptive_policy import resolve_policy_from_snapshot
from app.automatic_preferences import auto_preferences
from app.behavior_store import PreferenceAdmission
from app.character_profile import DEFAULT_CHARACTER_PROFILE, CharacterProfile
from app.config import Settings
from app.context_builder import (
    MAX_CONTEXT_CHARS,
    build_context,
    regulate_performance,
    style_from_preference,
    topic_shift,
)
from app.continuity import ContinuityResolution, EmotionalContinuityStore
from app.conversation import ConversationMemoryStore, ConversationMessage, DialogueContext, MemoryDependency
from app.core_auth import (
    DESKTOP_PROACTIVE_CAPABILITY,
    DESKTOP_PROACTIVE_HEADER,
    CoreCredentials,
    install_core_auth,
    require_memory_revision,
    require_session_owner,
)
from app.depth_routing import DEEP_OUTPUT_CAP, DepthBudget, DepthDecision
from app.dialogue_deadlines import dialogue_deadlines
from app.everyday_memory import EverydayMemory
from app.experience_reflection import ExperienceReflection
from app.interaction_guidance import cadence_gap_ms, guidance_for_dialogue, speech_speed_percent
from app.learning_consent import (
    LearningConsentConflict,
    LearningConsents,
    LearningConsentStore,
    LearningConsentUnavailable,
    LearningConsentUpdate,
    is_learning_consent_web,
    learning_scope,
    require_learning_consent_web,
)
from app.living_policy import (
    MemoryQuery,
    ProactiveCancel,
    ProactiveClaim,
    ProactiveDecision,
    ProactiveObserved,
    ProactiveOfferRequest,
    ProactiveOptions,
    ProactivePolicy,
    ProactivePresentation,
    can_follow_initiative,
    initiative_draft,
    initiative_topic_candidate,
    is_memory_reference,
    plan_memory_query,
)
from app.longitudinal_memory import MemorySourceRef
from app.longitudinal_memory_routes import consolidation_router
from app.memory_candidates import propose_memory
from app.memory_hypothesis import APPLICABILITY, classify_applicability, is_hypothesis, relevant_hypothesis
from app.memory_retrieval import EmbeddingProvider, MemoryRetriever, OllamaEmbeddingProvider, RetrievalResult
from app.memory_timeline import includes_past, overlapping_series, state_series, temporal_match
from app.ollama_dialogue import LOCAL_CONTEXT_CHARS, OllamaDialogueProvider
from app.openai_consolidation import OpenAIConsolidationPlanner
from app.openai_experience import OpenAIExperienceExtractor
from app.openai_memory_reference import (
    MemoryReferencePlanner,
    OpenAIMemoryReference,
    TurnRecall,
    reference_candidates,
    retrieve_for_turn,
)
from app.openai_semantic_adaptation import OpenAISemanticAdaptation
from app.openai_semantic_memory import OpenAISemanticMemoryExtractor
from app.openai_tool_planner import OpenAIToolPlanner
from app.openai_vision import OpenAIVisionProvider
from app.persistent_memory import (
    InactiveMemoryError,
    MemoryRevisionError,
    PersistentMemory,
    PersistentMemoryStore,
    extract_explicit_memory,
)
from app.proactive_planner import InitiativeIntent, OpenAIProactivePlanner, build_proactive_budget
from app.providers import (
    DialogueProvider,
    ProviderError,
    ProviderReply,
    ProviderStreamCompleted,
    ProviderTextDelta,
    build_provider,
    stream_provider_reply,
)
from app.reflection_budget import build_reflection_budget
from app.reflection_session import ReflectionSession
from app.scene_direction import StageDirection, direct_stage, semantic_scene
from app.schemas import (
    AIContextDiagnostics,
    CandidateConflict,
    CommittedSpeechGuidance,
    DialogueCancellationResponse,
    DialogueRequest,
    DialogueResponse,
    HealthResponse,
    MemoryCandidateItem,
    MemoryReference,
    PersistentMemoryClearResponse,
    PersistentMemoryCreateRequest,
    PersistentMemoryDeleteResponse,
    PersistentMemoryItem,
    PersistentMemoryListResponse,
    PersistentMemoryMutationResponse,
    PersistentMemoryUpdateRequest,
    SessionResetResponse,
    SharedDecisionCreateRequest,
    SpeechHealthResponse,
    SpeechRequest,
    ToolDiagnostics,
    TranscriptionHealthResponse,
    TranscriptionResponse,
)
from app.semantic_adaptation_learning import AdaptationExtractor, SemanticAdaptationLearning
from app.semantic_memory import did_expose_decision, safe_semantic_turn
from app.semantic_memory_learning import SemanticExtractor, SemanticMemoryLearning
from app.shared_decision_recall import (
    VisualEpisodeRecall,
    declines_prior_decision,
    is_local_visual_decision,
    is_outbound_visual_episode,
    is_owner_text_decision,
    is_shared_decision,
    visual_episode_visible,
)
from app.speech import (
    SpeechProvider,
    SpeechProviderError,
    SpeechRateAdjustment,
    build_speech_provider,
    speech_server_timing,
    speech_timing_headers,
)
from app.speech_stage import SpeechStageCue
from app.tool_agent import BoundedToolAgent, MockToolPlanner
from app.transcription import (
    TranscriptionProvider,
    TranscriptionProviderError,
    build_transcription_provider,
)
from app.turn_brief import interpret_turn, unquoted_text
from app.turn_reflection import OllamaReflectionExtractor, ReflectionExtractor, ReflectionSnapshot
from app.vision import OllamaVisionProvider, VisionProvider, vision_router
from app.visual_decision_learning import (
    LocalOllamaVisualDecision,
    VisualDecisionInterpreter,
    VisualDecisionLearning,
    VisualObservationReceipts,
)
from app.visual_grounding import ground_visual_reference
from app.voice_settings import VoiceCatalog

logger = logging.getLogger("adaptive_vrm.dialogue")
MAX_TRANSCRIPTION_BYTES = 4 * 1024 * 1024
ALLOWED_TRANSCRIPTION_MEDIA_TYPES = {"audio/webm", "audio/ogg", "audio/mp4", "audio/wav", "audio/mpeg"}


@dataclass
class _ActiveDialogue:
    provider_task: asyncio.Task[object] | None = None
    cancel_requested: bool = False
    committing: bool = False
    experience_generation: str | None = None
    semantic_revoked: bool = False
    adaptation_revoked: bool = False
    shared_memory_scope: str | None = None
    local_visual_learning: bool = False
    admitted_memory_epoch: int = 0
    preference_admission: PreferenceAdmission | None = None
    memory_grant_revision: str | None = None
    adaptation_grant_revision: str | None = None
    shared_experience_revision: str | None = None
    memory_dependencies: tuple[MemoryDependency, ...] = ()
    historical_memory: bool = False
    uses_hypothesis: bool = False
    outbound_visual_dependencies: tuple[MemoryDependency, ...] = ()


@dataclass(frozen=True, slots=True)
class _PreparedDialogue:
    context: DialogueContext
    retrieval: RetrievalResult | None
    retrieval_ms: int
    tools: ToolDiagnostics
    scene: Scene
    policy: AdaptivePolicy | None
    experience_generation: str | None
    depth: DepthDecision = DepthDecision(False, "unavailable")
    dependencies: tuple[MemoryDependency, ...] = ()
    preparation_ms: int = 0
    recall: TurnRecall | None = None
    local_visual_dependencies: bool = False


@dataclass(frozen=True, slots=True)
class _CommittedDialogue:
    turns: int
    summary_available: bool
    resolution: ContinuityResolution
    saved_memory: PersistentMemoryItem | None
    candidate: MemoryCandidateItem | None
    stage: StageDirection
    experience_ready: bool
    proactive: ProactiveDecision | None
    speech_guidance: CommittedSpeechGuidance | None = None
    learning_notice: str | None = None


class _DialogueCancelled(Exception):
    pass


class _DialogueMemorySaveError(Exception):
    def __init__(self, error: ValueError) -> None:
        super().__init__(str(error))
        conflict = isinstance(error, InactiveMemoryError)
        self.status_code = 409 if conflict else 422
        self.code = "inactive_memory" if conflict else "invalid_memory"
        self.public_message = str(error)


@dataclass(frozen=True, slots=True)
class _ProviderStreamFailure:
    error: BaseException


def create_app(
    settings: Settings | None = None,
    provider: DialogueProvider | None = None,
    speech_provider: SpeechProvider | None = None,
    transcription_provider: TranscriptionProvider | None = None,
    conversation_store: ConversationMemoryStore | None = None,
    emotional_continuity_store: EmotionalContinuityStore | None = None,
    persistent_memory_store: PersistentMemoryStore | None = None,
    character_profile: CharacterProfile = DEFAULT_CHARACTER_PROFILE,
    embedding_provider: EmbeddingProvider | None = None,
    tool_agent: BoundedToolAgent | None = None,
    vision_provider: VisionProvider | None = None,
    reflection_extractor: ReflectionExtractor | None = None,
    continuous_reflection: ExperienceReflection | None = None,
    core_credentials: CoreCredentials | None = None,
    injected_proactive_policy: ProactivePolicy | None = None,
    memory_reference_planner: MemoryReferencePlanner | None = None,
    semantic_extractor: SemanticExtractor | None = None,
    adaptation_extractor: AdaptationExtractor | None = None,
    visual_decision_interpreter: VisualDecisionInterpreter | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings.from_env()
    if settings is None and core_credentials is None:
        core_credentials = CoreCredentials.from_env()
    resolved_provider = provider or build_provider(resolved_settings, character_profile)
    dialogue_timing = dialogue_deadlines(resolved_provider.name, resolved_settings)
    resolved_speech_provider = speech_provider or build_speech_provider(resolved_settings, character_profile)
    resolved_transcription_provider = transcription_provider or build_transcription_provider(resolved_settings)
    resolved_conversation_store = conversation_store or ConversationMemoryStore()
    resolved_emotional_continuity_store = emotional_continuity_store or EmotionalContinuityStore()
    resolved_persistent_memory_store = persistent_memory_store or (
        PersistentMemoryStore(resolved_settings.memory_db_path)
        if resolved_settings.memory_db_path else PersistentMemoryStore()
    )
    everyday_memory = EverydayMemory(resolved_persistent_memory_store)
    if embedding_provider is None and resolved_settings.memory_embedding_model:
        embedding_provider = OllamaEmbeddingProvider(
            model=resolved_settings.memory_embedding_model,
            dimensions=resolved_settings.memory_embedding_dimensions,
            base_url=resolved_settings.memory_embedding_base_url,
        )
    retriever = MemoryRetriever(
        resolved_persistent_memory_store, embedding_provider,
        timeout_seconds=resolved_settings.memory_embedding_timeout_seconds,
    )
    initiative_model = resolved_settings.proactive_openai_model
    initiative_budget = build_proactive_budget(
        resolved_persistent_memory_store.database_path, initiative_model,
        max_calls=resolved_settings.proactive_daily_calls,
        max_usd=resolved_settings.proactive_daily_usd,
        min_interval_seconds=resolved_settings.proactive_min_interval_seconds,
    ) if (
        initiative_model and injected_proactive_policy is None and provider is None
        and resolved_provider.name == "openai" and resolved_settings.openai_api_key
    ) else None
    initiative_planner = (
        OpenAIProactivePlanner(resolved_settings, initiative_model) if initiative_budget and initiative_model else None
    )
    proactive_policy = injected_proactive_policy if injected_proactive_policy is not None else ProactivePolicy(
        planner=initiative_planner, budget=initiative_budget,
    )
    depth_budget = None
    deep_provider = None
    if (provider is None and resolved_settings.provider == "openai"
            and resolved_settings.openai_api_key and resolved_settings.openai_semantic_direction
            and resolved_settings.openai_deep_model):
        depth_budget = DepthBudget(
            resolved_persistent_memory_store.database_path, resolved_settings.openai_deep_model,
            resolved_settings.openai_deep_daily_calls, resolved_settings.openai_deep_daily_usd,
        )
        deep_provider = build_provider(replace(
            resolved_settings, openai_model=resolved_settings.openai_deep_model, openai_dialogue_effort="medium",
            semantic_dialogue_max_output_tokens=DEEP_OUTPUT_CAP, openai_max_retries=0,
        ), character_profile)
    openai_planner = (
        OpenAIToolPlanner(resolved_settings)
        if tool_agent is None and provider is None and resolved_settings.provider == "openai"
        and resolved_settings.openai_api_key
        else None
    )
    resolved_tool_agent = tool_agent or BoundedToolAgent(openai_planner or MockToolPlanner())
    openai_reference = OpenAIMemoryReference(resolved_settings) if (
        memory_reference_planner is None and provider is None and resolved_settings.provider == "openai"
        and resolved_settings.openai_api_key and resolved_settings.openai_semantic_direction
    ) else None
    reference_planner = memory_reference_planner or openai_reference
    if vision_provider is None and resolved_settings.vision_model:
        vision_provider = OllamaVisionProvider(
            model=resolved_settings.vision_model,
            base_url=resolved_settings.vision_base_url,
            timeout_seconds=resolved_settings.vision_timeout_seconds,
        )
    state_lock = asyncio.Lock()
    active_dialogue_lock = asyncio.Lock()
    active_dialogues: dict[str, _ActiveDialogue] = {}
    if reflection_extractor is None and resolved_settings.reflection_model:
        reflection_extractor = OllamaReflectionExtractor(
            resolved_settings.reflection_model,
            resolved_settings.reflection_base_url,
            resolved_settings.reflection_timeout_seconds,
        )
    inference_lane = asyncio.Lock()
    visual_decision_model = resolved_settings.reflection_model or resolved_settings.vision_model or (
        resolved_settings.ollama_dialogue_model if resolved_settings.provider == "ollama" else None
    )
    visual_decision_base_url = (
        resolved_settings.reflection_base_url if resolved_settings.reflection_model else
        resolved_settings.vision_base_url if resolved_settings.vision_model else
        resolved_settings.ollama_dialogue_base_url
    )
    if visual_decision_interpreter is None and visual_decision_model:
        try:
            visual_decision_interpreter = LocalOllamaVisualDecision(
                visual_decision_model, visual_decision_base_url,
                timeout_seconds=resolved_settings.reflection_timeout_seconds,
            )
        except ValueError:
            # The other reflection configuration must not open a non-local visual learning path.
            pass
    visual_learning = VisualDecisionLearning(
        resolved_persistent_memory_store, visual_decision_interpreter, state_lock, inference_lane,
        timeout_seconds=resolved_settings.reflection_timeout_seconds + 3,
    )
    visual_observation_receipts = VisualObservationReceipts()
    background_learning_lane = asyncio.Lock()
    reflections = ReflectionSession(resolved_persistent_memory_store, reflection_extractor, inference_lane)
    remote_experience = OpenAIExperienceExtractor(resolved_settings) if (
        continuous_reflection is None and resolved_settings.experience_reflection_model
        and resolved_settings.openai_api_key
    ) else None
    if (
        semantic_extractor is None and resolved_settings.openai_api_key
        and resolved_settings.experience_reflection_model
    ):
        try:
            semantic_extractor = OpenAISemanticMemoryExtractor(
                resolved_settings,
                stage_models={
                    stage: model for stage, model in (
                        ("rebuild", resolved_settings.experience_reflection_rebuild_model),
                        ("verify", resolved_settings.experience_reflection_verify_model),
                    ) if model
                },
                stage_efforts={
                    stage: effort for stage, effort in (
                        ("rebuild", resolved_settings.experience_reflection_rebuild_effort),
                        ("verify", resolved_settings.experience_reflection_verify_effort),
                    ) if effort
                },
            )
        except ValueError:
            logger.warning("semantic_memory_disabled reason=invalid_personal_model_configuration")
    if (
        adaptation_extractor is None and resolved_settings.openai_api_key
        and resolved_settings.experience_reflection_model
    ):
        try:
            adaptation_extractor = OpenAISemanticAdaptation(
                resolved_settings, verify_model=resolved_settings.experience_reflection_verify_model,
                verify_effort=resolved_settings.experience_reflection_verify_effort,
            )
        except ValueError:
            logger.warning("semantic_adaptation_disabled reason=invalid_personal_model_configuration")
    learning_models: list[str] = []
    if semantic_extractor:
        model_for = getattr(semantic_extractor, "model_for", None)
        if model_for:
            learning_models.extend(model_for(stage) for stage in ("extract", "rebuild", "verify"))
        else:
            learning_models.append(semantic_extractor.model)
    if adaptation_extractor:
        learning_models.extend((
            adaptation_extractor.model, getattr(adaptation_extractor, "verification_model", adaptation_extractor.model),
        ))
    shared_reflection_budget = build_reflection_budget(
        resolved_persistent_memory_store.database_path,
        remote_experience.model if remote_experience else (learning_models[0] if learning_models else None),
        max_calls=resolved_settings.experience_reflection_daily_calls,
        max_usd=resolved_settings.experience_reflection_daily_usd,
        min_interval_seconds=resolved_settings.experience_reflection_min_interval_seconds,
        additional_models=tuple(dict.fromkeys(learning_models)),
    ) if remote_experience or semantic_extractor or adaptation_extractor else None
    semantic_memory = SemanticMemoryLearning(
        resolved_persistent_memory_store, retriever, semantic_extractor,
        shared_reflection_budget, state_lock, background_learning_lane,
        timeout=resolved_settings.experience_reflection_timeout_seconds,
        cooldown=resolved_settings.semantic_memory_cooldown_seconds,
    )
    experiences = continuous_reflection or ExperienceReflection(
        resolved_persistent_memory_store, remote_experience,
        timeout_seconds=resolved_settings.experience_reflection_timeout_seconds,
        retriever=retriever,
        automatic_budget=shared_reflection_budget,
    )
    semantic_adaptation = SemanticAdaptationLearning(
        resolved_persistent_memory_store, experiences.behavior, adaptation_extractor,
        shared_reflection_budget, state_lock, background_learning_lane,
        timeout=resolved_settings.experience_reflection_timeout_seconds,
    )
    memory_model_for = getattr(semantic_extractor, "model_for", None)
    learning_consents = LearningConsentStore(resolved_persistent_memory_store.database_path, {
        "memory": learning_scope(resolved_settings, "memory", (
            tuple(memory_model_for(stage) for stage in ("extract", "rebuild", "verify"))
            if memory_model_for else (semantic_extractor.model,)
        )) if semantic_extractor and semantic_memory.available else None,
        "adaptation": learning_scope(resolved_settings, "adaptation", (
            adaptation_extractor.model,
            getattr(adaptation_extractor, "verification_model", adaptation_extractor.model),
        )) if adaptation_extractor and semantic_adaptation.available else None,
        # Same recipient/purpose for both foreground models, not blanket learning permission.
        "shared_experience_dialogue": learning_scope(resolved_settings, "shared_experience_dialogue", ())
        if resolved_settings.openai_api_key or (resolved_provider.name == "openai" and resolved_provider.ready)
        else None,
    })
    consolidation = OpenAIConsolidationPlanner(resolved_settings) if (
        resolved_settings.openai_api_key and resolved_settings.experience_consolidation_model
    ) else None

    def dialogue_memory_rows(
        rows: tuple[PersistentMemory, ...], query: MemoryQuery | None = None,
    ) -> tuple[PersistentMemory, ...]:
        at = resolved_persistent_memory_store.clock_now()
        allowed = tuple(row for row in rows if temporal_match(row, query, at) is not None)
        contested = overlapping_series(allowed, query, at)
        return tuple(row for row in allowed if state_series(row) not in contested)

    def history_versions(
        rows: tuple[PersistentMemory, ...], query: MemoryQuery,
    ) -> dict[str, tuple[int, str]]:
        return {row.id: (row.revision, row.content_hash) for row in dialogue_memory_rows(rows, query)}

    def dialogue_approved_memory(use_memory: bool) -> tuple[PersistentMemory, ...]:
        rows = resolved_persistent_memory_store.active(include_behavior=True) if use_memory else ()
        return dialogue_memory_rows(rows)

    def automatic_behavior(request: DialogueRequest) -> bool:
        return request.use_persistent_memory and request.auto_learn_behavior

    def shared_experience_revision(request: DialogueRequest, transport: Request, *, desktop: bool) -> str | None:
        return learning_consents.active_revision("shared_experience_dialogue") if (
            not desktop and request.use_persistent_memory and is_learning_consent_web(transport)
        ) else None

    def require_dialogue_sources_current(active: _ActiveDialogue) -> None:
        # Only exact sources that survived context budgeting are checked, not the
        # whole database or the candidate list. No external operation holds a lock.
        if active.cancel_requested:
            raise _DialogueCancelled
        if active.uses_hypothesis and (
            active.semantic_revoked or not learning_consents.authorize("memory", active.memory_grant_revision)
        ):
            raise _DialogueCancelled
        outbound = active.outbound_visual_dependencies
        if outbound and not learning_consents.authorize(
            "shared_experience_dialogue", active.shared_experience_revision,
        ):
            raise _DialogueCancelled
        if active.memory_dependencies:
            versions = {record_id: (revision, digest) for record_id, revision, digest in active.memory_dependencies}
            valid = resolved_persistent_memory_store.current_versions(
                versions, include_historical=active.historical_memory, content_is_hash=True,
            )
            if len(versions) != len(active.memory_dependencies) or versions.keys() != valid:
                raise _DialogueCancelled
        if outbound and active.historical_memory:
            # The standing external grant covers current saved visual episodes,
            # not superseded snapshots that a historical lookup may otherwise select.
            visual_versions = {record_id: (revision, digest) for record_id, revision, digest in outbound}
            if visual_versions.keys() != resolved_persistent_memory_store.current_versions(
                visual_versions, content_is_hash=True,
            ):
                raise _DialogueCancelled

    def cancel_stale_dialogue_sources() -> None:
        # Called by owner mutations under active_dialogue_lock and state_lock.
        # Wake a waiting provider immediately, including a stream between packets.
        for active in active_dialogues.values():
            if not active.memory_dependencies or active.committing or active.cancel_requested:
                continue
            try:
                require_dialogue_sources_current(active)
            except _DialogueCancelled:
                active.cancel_requested = True
                if active.provider_task is not None and not active.provider_task.done():
                    active.provider_task.cancel()

    def semantic_consent(request: DialogueRequest) -> bool:
        return request.use_persistent_memory and request.auto_learn_memory and request.auto_memory_external and (
            learning_consents.authorize("memory", request.memory_consent_revision)
        )

    def semantic_memory_admitted(request: DialogueRequest) -> bool:
        if not semantic_consent(request):
            return False
        if request.shared_learning_target is not None:
            # This is a third, independent opt-in; neither Vision consent nor
            # permission to use its description grants learning from the share.
            return (
                request.shared_memory_owner_text_external and not request.unavailable_visual_reference
                and safe_semantic_turn(request.message)
            )
        return (
            request.visual_context is None and not request.unavailable_visual_reference
            and not request.shared_learning_quarantined
        )

    def adaptation_consent(request: DialogueRequest) -> bool:
        return request.use_persistent_memory and request.auto_adaptation_external and (
            request.auto_learn_adaptation or request.auto_learn_behavior
        ) and learning_consents.authorize("adaptation", request.adaptation_consent_revision)

    def invalidate_semantic_learning() -> None:
        # Called on the event loop under state_lock, without an await. Besides cancelling
        # scheduled jobs, block already-admitted turns from relearning pre-edit evidence.
        for active in active_dialogues.values():
            active.semantic_revoked = True
            active.adaptation_revoked = True
        semantic_memory.revoke_all()
        semantic_adaptation.revoke_all()
        resolved_conversation_store.clear_adopted_decisions()
        everyday_memory.reset_all()
        visual_learning.reset_all()

    def align_visual_learning(request: DialogueRequest, *, desktop: bool) -> None:
        scope, visual = request.shared_learning_target, request.shared_learning_visual
        if scope is not None and not semantic_memory.shared_scope_allowed(request.session_id, scope):
            return
        old_scope = visual_learning.active_scope(request.session_id)
        if old_scope is not None and old_scope != scope:
            semantic_memory.revoke_scope(request.session_id, old_scope)
        if (
            desktop or not request.use_persistent_memory or not request.auto_learn_memory
            or request.unavailable_visual_reference or visual is None or not visual_observation_receipts.valid(visual)
        ):
            visual_learning.reset(request.session_id)
            return
        visual_learning.align(request.session_id, scope, visual)

    def user_reference_history(
        session_id: str, rows: tuple[PersistentMemory, ...],
    ) -> tuple[ConversationMessage, ...]:
        # A change of time can make the previous assistant answer inapplicable without making
        # the topic name the owner wrote in that same turn invalid. Only this local routing
        # view ignores the time window; it still drops revoked or revised source turns.
        snapshot = resolved_conversation_store.context(
            session_id, memory_versions={item.id: (item.revision, item.content_hash) for item in rows},
        )
        return tuple(message for message in snapshot.recent_messages if message.role == "user")

    async def prepare_dialogue(
        request: DialogueRequest, request_id: str, capture: str | None, active: _ActiveDialogue,
    ) -> _PreparedDialogue:
        preparation_started = perf_counter()
        brief = interpret_turn(request.message)
        skip_prior_decision = declines_prior_decision(request.message)
        scene = brief.purpose
        semantic_enabled = resolved_provider.name == "openai" and resolved_settings.openai_semantic_direction
        # Do not give a planner the user's stored memory/history. Run slow work
        # in the same cancellable task as generation, outside state_lock.
        tool_result = await resolved_tool_agent.run(request.message, request_id) if request.learning_tools else None
        offered = request.visual_context
        allowed = offered is not None and (resolved_provider.name != "openai" or offered.allow_openai_description)
        grounded = ground_visual_reference(request.message, offered) if offered is not None and allowed else None
        visual = grounded.context if grounded else None
        visual_description = grounded.description if grounded else None
        started = perf_counter()
        external_dialogue = resolved_provider.name == "openai" or (request.deep_reasoning and deep_provider is not None)
        visual_recall: VisualEpisodeRecall = "local" if not external_dialogue else "blocked"
        if (external_dialogue and offered is None and not request.shared_learning_target
                and not request.unavailable_visual_reference and not request.shared_learning_quarantined
                and not skip_prior_decision
                and learning_consents.authorize("shared_experience_dialogue", active.shared_experience_revision)):
            visual_recall = "allowed"
        approved_snapshot = resolved_persistent_memory_store.active() if request.use_persistent_memory else ()
        # A dated replay may use an ended state only in its own time window. Metadata never promotes
        # a previous assistant answer to proof, and ordinary/current dialogue cannot inherit it.
        window = plan_memory_query(request.message, (), scene, shared_visual=visual is not None)
        if brief.skip_personal_recall:
            window = replace(window, mode="no_retrieval", temporal=None, on_date=None)
        historical_recall = includes_past(window)
        # Consent-valid historical labels also disambiguate current names; their contents remain
        # unavailable to a current-state ranker unless the owner asks about another time.
        label_records = resolved_persistent_memory_store.active(include_historical=True) if (
            request.use_persistent_memory and not brief.skip_personal_recall
        ) else ()
        label_records = tuple(row for row in label_records if visual_episode_visible(row, visual_recall))
        searchable = label_records if historical_recall else tuple(
            row for row in approved_snapshot if visual_episode_visible(row, visual_recall)
        )
        search_versions = {item.id: (item.revision, item.content_hash) for item in searchable}
        protected_at_search = {row.id for row in searchable if is_local_visual_decision(row)}
        use_reference_history = (
            request.use_persistent_memory and visual is None and not brief.skip_personal_recall
            and is_memory_reference(request.message)
        )
        reference_history = user_reference_history(request.session_id, tuple(
            row for row in label_records if not external_dialogue or not is_local_visual_decision(row)
        )) if use_reference_history else ()
        query = plan_memory_query(
            request.message, reference_history, scene,
            shared_visual=visual is not None,
        )
        if brief.skip_personal_recall:
            query = window
        candidates = reference_candidates(reference_history)
        recall = await retrieve_for_turn(
            retriever, request.message, query, candidates,
            labels=tuple(dict.fromkeys(row.timeline.topic for row in label_records if row.timeline.topic)),
            visible_count=len(searchable),
            planner=reference_planner if semantic_enabled and request.adaptive_context and visual is None else None,
            allow_history=visual is None and not brief.skip_personal_recall,
            visual_episode_recall=visual_recall,
            episode_permission=(
                "none" if skip_prior_decision or offered is not None or request.unavailable_visual_reference
                or request.shared_learning_quarantined else
                "foreground_openai" if visual_recall == "allowed" else
                "owner_text" if external_dialogue else "local"
            ),
        ) if request.use_persistent_memory else None
        retrieval = recall.retrieval if recall is not None else None
        preview_hypotheses = tuple(
            row for row in resolved_persistent_memory_store.active(include_hypotheses=True)
            if is_hypothesis(row) and row.automatic_evidence and len(row.automatic_evidence.signals) >= 2
        )[:8] if (
            semantic_consent(request) and request.adaptive_context and semantic_enabled
            and not brief.skip_personal_recall and not brief.phatic and not brief.explicit_recall
            and brief.intent != "listen" and offered is None and visual is None
            and not request.shared_learning_quarantined and not request.unavailable_visual_reference
            and tool_result is None and (retrieval is None or not retrieval.hits)
        ) else ()
        applicability = None
        hypothesis_scores: dict[tuple[str, int], float] = {}
        if preview_hypotheses and retriever.provider is not None:
            vector_scores = await retriever.bounded_text_scores(
                request.message,
                (*tuple(row.content for row in preview_hypotheses), *APPLICABILITY.values()),
                timeout=1.25,
            )
            if vector_scores:
                hypothesis_scores = {
                    (row.id, row.revision): score
                    for row, score in zip(preview_hypotheses, vector_scores[:len(preview_hypotheses)], strict=True)
                }
                applicability = classify_applicability(
                    vector_scores[len(preview_hypotheses):], model=retriever.provider.model,
                )
        retrieval_ms = round((perf_counter() - started) * 1000)
        async with state_lock:
            found_hits = len(retrieval.hits) if retrieval is not None else 0
            if retrieval is not None:
                retrieval = retriever.revalidate(retrieval)
            # The legacy review option explicitly includes applying approved preferences. Merely
            # collecting a multi-turn experience does not give that permission.
            durable_current = request.use_persistent_memory and request.auto_learn_adaptation
            uses_approved_policy = (
                request.adaptive_context or request.reflect_after_turn or durable_current or automatic_behavior(request)
            )
            approved = dialogue_approved_memory(request.use_persistent_memory)
            dependency_records = (
                resolved_persistent_memory_store.active(include_historical=True, include_behavior=True)
                if historical_recall and request.use_persistent_memory else approved
            )
            if external_dialogue:
                approved = tuple(row for row in approved if not is_local_visual_decision(row))
                # Never retransmit a prior reply, paired owner turn, or excerpt with
                # this provenance, even if fresh saved-memory recall is allowed.
                dependency_records = tuple(row for row in dependency_records if visual_episode_visible(
                    row, visual_recall,
                ))
            # Explicitly setting aside a previous choice also excludes replies that depended on that choice.
            usable_history = tuple(
                row for row in dependency_records if not is_shared_decision(row)
            ) if skip_prior_decision else dependency_records
            hypotheses = tuple(
                row for row in resolved_persistent_memory_store.active(include_hypotheses=True)
                if is_hypothesis(row)
            ) if semantic_consent(request) else ()
            preview_versions = {(row.id, row.revision, row.content_hash) for row in preview_hypotheses}
            hint = relevant_hypothesis(
                request.message,
                tuple(row for row in hypotheses if (row.id, row.revision, row.content_hash) in preview_versions),
                semantic={row.id: hypothesis_scores.get((row.id, row.revision), -1) for row in hypotheses},
                floor=max(.55, retriever.dense_threshold), applicability=applicability,
            )
            current = resolved_conversation_store.context(
                request.session_id,
                emotional_continuity=resolved_emotional_continuity_store.current(request.session_id),
                memory_versions=history_versions(tuple(
                    row for row in (*usable_history, *hypotheses)
                    if not external_dialogue or not is_local_visual_decision(row)
                ), window),
                visual_scope=visual.target_id if visual and grounded and grounded.reference == "focused" else None,
                preserve_corrected_thread=request.use_persistent_memory and (
                    request.auto_learn_memory or request.auto_learn_adaptation
                ) and not skip_prior_decision,
            )
            changed_reference = False
            if recall and recall.history_bound:
                current_labels = resolved_persistent_memory_store.active(include_historical=True)
                if external_dialogue:
                    current_labels = tuple(row for row in current_labels if not is_local_visual_decision(row))
                changed_reference = reference_history != user_reference_history(request.session_id, current_labels)
            changed_hits = bool(retrieval and any(
                search_versions.get(hit.id, (-1, ""))[0] != hit.revision for hit in retrieval.hits
            )) or bool(retrieval and len(retrieval.hits) != found_hits)
            if retrieval is not None and (changed_reference or changed_hits):
                # A hit can still be valid while the prior turn that explained “that” was invalidated.
                # Do not perform another asynchronous lookup while holding state_lock.
                retrieval = RetrievalResult(
                    query_mode="no_retrieval", considered=retrieval.considered, excluded=retrieval.considered,
                    selection="ambiguous" if retrieval.selection == "ambiguous" else "missing_evidence",
                )
            preferences = tuple(
                item.content for item in approved
                if item.facet == "preference" and not (
                    item.adaptation and item.adaptation.origin == "behavior_hypothesis"
                )
            ) if (
                request.adaptive_context
            ) else ()
            policy = resolve_policy_from_snapshot(
                approved, scene, request.message, durable_current=durable_current,
            ) if uses_approved_policy else None
            legacy_preferences = () if policy and policy.sources.get("detail", "default") != "default" else preferences
            dependency_ids = set(policy.memory_ids if policy else ())
            acting_preferences = []
            if (semantic_enabled and policy and request.use_persistent_memory
                    and not brief.skip_personal_recall and brief.intent != "listen"):
                values = [f"{axis}={getattr(policy, axis)}" for axis in AXES if policy.sources.get(axis) == "approved"]
                if values:
                    acting_preferences.append(f"{policy.scene}: {', '.join(values)}")
            recall_status = None
            if retrieval is not None and not retrieval.hits:
                if retrieval.selection == "ambiguous":
                    recall_status = "ambiguous"
                elif retrieval.selection == "missing_evidence" and (
                    brief.explicit_recall or historical_recall or is_memory_reference(request.message)
                    or retrieval.query_mode == "shared_decision"
                ):
                    recall_status = "unavailable"
            context = build_context(
                replace(
                    current, relevant_memories=retrieval.snippets if retrieval is not None else (),
                    recall_status=recall_status,
                ),
                request.message,
                request.response_style,
                adapt=uses_approved_policy or semantic_enabled,
                tool_data=tool_result.context if tool_result is not None else None,
                visual_description=visual_description,
                visual_context=visual,
                visual_reference=grounded.reference if grounded else None,
                tool_lookup_unavailable=(
                    tool_result is not None and tool_result.context is None
                    and tool_result.diagnostics.reason not in {"not_requested", "direct"}
                ),
                preference_texts=legacy_preferences,
                guidance_memories=approved if uses_approved_policy else (),
                approved_acting_preferences="; ".join(acting_preferences) or None,
                historical_recall=historical_recall,
                durable_current=durable_current,
                max_context_chars=LOCAL_CONTEXT_CHARS if resolved_provider.name == "ollama" else MAX_CONTEXT_CHARS,
            )
            if policy and policy.detail != "normal" and context.explicit_style is None and (
                context.effective_style == "balanced" or policy.sources.get("detail") == "current"
            ) and (not semantic_enabled or policy.sources.get("detail") == "current"):
                context = replace(context, effective_style="concise" if policy.detail == "less" else "detailed")
            if semantic_enabled:
                context = replace(context, semantic_direction=True, timed_stage_cues=request.timed_stage_cues)
            if hint is not None:
                context = replace(context, tentative_hint=hint.content)
            dependency_ids.update(item.id for item in context.relevant_memories)
            if context.explicit_style is None and context.effective_style != request.response_style:
                dependency_ids.update(
                    item.id for item in approved if item.content in legacy_preferences
                    and style_from_preference(item.content) == context.effective_style
                )
            dependencies = tuple(dict.fromkeys((
                *context.history_dependencies,
                *((row.id, row.revision, row.content_hash) for row in dependency_records if row.id in dependency_ids),
                *(((hint.id, hint.revision, hint.content_hash),) if hint else ()),
            )))
            protected = tuple(
                dep for dep in dependencies
                if (row := resolved_persistent_memory_store.get(dep[0])) is not None and is_local_visual_decision(row)
            )
            outbound_protected = protected if external_dialogue else ()
            if external_dialogue and (
                {item.id for item in context.relevant_memories if item.id in protected_at_search}
                - {dep[0] for dep in outbound_protected}
            ):
                # If a source expired/disappeared between the two snapshots,
                # do not mistake the already built snippet for unprotected text.
                raise _DialogueCancelled
            if any(not is_outbound_visual_episode(row) for record_id, _, _ in outbound_protected
                   if (row := resolved_persistent_memory_store.get(record_id)) is not None):
                raise _DialogueCancelled
            active.memory_dependencies = dependencies
            active.historical_memory = historical_recall
            active.uses_hypothesis = bool({dep[0] for dep in dependencies}.intersection(row.id for row in hypotheses))
            active.outbound_visual_dependencies = outbound_protected
            if dependencies:
                context = replace(context, revision_bound_memory=True)
        tools = ToolDiagnostics()
        if tool_result is not None:
            details = tool_result.diagnostics
            tools = ToolDiagnostics(
                status=details.reason, calls=len(details.tools), planner_calls=details.planner_calls,
                elapsed_ms=details.elapsed_ms, tool_names=details.tools,
                input_tokens=details.input_tokens, output_tokens=details.output_tokens,
            )
        return _PreparedDialogue(
            context, retrieval, retrieval_ms, tools, scene, policy, capture, dependencies=dependencies,
            preparation_ms=round((perf_counter() - preparation_started) * 1000), recall=recall,
            local_visual_dependencies=bool(protected),
        )

    def route_provider(
        request: DialogueRequest, prepared: _PreparedDialogue,
    ) -> tuple[DialogueProvider, _PreparedDialogue]:
        if deep_provider is None or depth_budget is None:
            return resolved_provider, prepared
        choice = depth_budget.decide(request.message, consent=request.deep_reasoning)
        return (deep_provider if choice.use_deep else resolved_provider), replace(prepared, depth=choice)

    async def commit_dialogue(
        active: _ActiveDialogue, request: DialogueRequest, prepared: _PreparedDialogue, result: ProviderReply,
        request_id: str, started_at: float, *, desktop: bool = False,
    ) -> _CommittedDialogue:
        async with active_dialogue_lock:
            if active.cancel_requested:
                raise _DialogueCancelled
            active.committing = True
        async with state_lock:
            dialogue_timing.require_remaining(started_at)
            require_dialogue_sources_current(active)
            explicit_memory = extract_explicit_memory(request.message)
            visual_for_turn = prepared.context.visual_context
            visual_scope = (
                visual_for_turn.target_id if visual_for_turn else None
            ) or (
                "!unavailable-visual" if request.visual_context or request.unavailable_visual_reference
                or request.shared_learning_visual else None
            )
            learning_quarantine = bool(
                explicit_memory or request.shared_learning_target or request.visual_context
                or request.unavailable_visual_reference or visual_scope or request.shared_learning_quarantined
            )
            retired_share = request.shared_learning_target is not None and not semantic_memory.shared_scope_allowed(
                request.session_id, request.shared_learning_target,
            )
            external_memory = not desktop and semantic_memory.available and (
                semantic_memory_admitted(request) and not (explicit_memory or active.semantic_revoked or retired_share)
            )
            external_adaptation = not desktop and adaptation_consent(request) and not (
                active.adaptation_revoked or learning_quarantine
            )
            saved_memory = None
            candidate = None
            learning_notices: list[str] = []
            stale_memory_grant = request.memory_consent_revision is not None and not (
                learning_consents.authorize("memory", request.memory_consent_revision)
            )
            stale_adaptation_grant = request.adaptation_consent_revision is not None and not (
                learning_consents.authorize("adaptation", request.adaptation_consent_revision)
            )
            local_visual_authority = request.shared_learning_visual is not None
            auto_enabled = (
                request.use_persistent_memory and request.auto_learn_memory and not explicit_memory
                and not retired_share
                and (local_visual_authority or not (active.semantic_revoked or stale_memory_grant))
            )
            if local_visual_authority:
                external_memory = False
            # Local only. A selected region can disambiguate labels already
            # written by the owner in this same generation, not prove a
            # Vision model's label. No region is passed to a provider.
            shared_focus = request.shared_learning_focus if not request.unavailable_visual_reference else None
            if request.visual_context is not None:
                offered_visual = request.visual_context
                focus = offered_visual.focused()
                position = focus.position if focus is not None else None
                if (
                    not request.unavailable_visual_reference
                    and offered_visual.observation.visibility == "visible"
                    and position in ("left", "center", "right")
                    and sum(item.position == position for item in offered_visual.observation.objects) == 1
                    and shared_focus in (None, position)
                ):
                    shared_focus = position
                else:
                    shared_focus = None
            try:
                learned = everyday_memory.apply_committed(
                    request.session_id, request.message, request_id, enabled=bool(auto_enabled),
                    visual_target_id=request.shared_learning_target,
                    visual_focus=shared_focus,
                    allow_new_decision=not (
                        request.shared_learning_quarantined and request.shared_learning_target is None
                    ),
                    semantic_authority=external_memory,
                    visual_semantic_authority=local_visual_authority,
                )
                if learned.notice:
                    learning_notices.append(learned.notice)
                learning_quarantine = learning_quarantine or learned.withhold_learning
                external_memory = external_memory and not learned.withhold_learning
                external_adaptation = external_adaptation and not learned.withhold_learning
                if learned.action in {"updated", "deleted", "ended"}:
                    semantic_memory.memory_changed(learned.previous, learned.saved)
                if local_visual_authority and visual_learning.owns(
                    request.session_id, request.shared_learning_target, request.shared_learning_visual,
                ):
                    if auto_enabled and not learned.withhold_learning and learned.action != "deleted":
                        visual_learning.record(request.session_id, request_id, request.message)
                    else:
                        visual_learning.reset(request.session_id, request.shared_learning_target)
                # Use one durable writer for explicit preferences. Otherwise a
                # local regex can save "only this time" before semantic review.
                # The immediate, non-persistent turn guidance is unchanged.
                if (request.use_persistent_memory and request.auto_learn_adaptation and not explicit_memory
                        and not (active.adaptation_revoked or stale_adaptation_grant)
                        and not (external_adaptation and semantic_adaptation.available)):
                    if notice := auto_preferences(
                        resolved_persistent_memory_store, request.message, request_id,
                        admission=active.preference_admission,
                    ):
                        learning_notices.append(notice)
            except ValueError:
                learning_notices.append("この会話から記憶を更新できませんでした。記憶の一覧で確認できます。")
            if explicit_memory:
                try:
                    saved_memory, _ = resolved_persistent_memory_store.create(explicit_memory, source="explicit")
                except ValueError as error:
                    # No turn, follow-up job or accepted save notice for a rejected write.
                    raise _DialogueMemorySaveError(error) from error
            elif request.suggest_memory and not auto_enabled:
                proposed = propose_memory(request.message, resolved_persistent_memory_store)
                if proposed is not None:
                    candidate = MemoryCandidateItem(
                        content=proposed.content, kind=proposed.kind, facet=proposed.facet,
                        duplicate=any(row.reason == "duplicate" for row in proposed.matches),
                        conflicts=[
                            CandidateConflict(id=row.id, revision=row.revision, content=row.content)
                            for row in proposed.matches if row.reason == "same_facet"
                        ],
                    )
            valid: set[str] = set()
            if prepared.retrieval is not None:
                valid = {hit.id for hit in retriever.revalidate(prepared.retrieval).hits}
                resolved_persistent_memory_store.mark_used(
                    tuple(memory.id for memory in prepared.context.relevant_memories if memory.id in valid)
                )
            prior_decision = resolved_conversation_store.recent_adopted_decision(request.session_id) if (
                request.use_persistent_memory and not desktop and not learning_quarantine
                and not declines_prior_decision(request.message)
            ) else None
            adopted = None
            if (request.use_persistent_memory and not desktop and not learning_quarantine
                    and not active.semantic_revoked and not stale_memory_grant):
                decision_ids = tuple(
                    item.id for item in prepared.context.relevant_memories
                    if item.provenance is not None and item.provenance.attribute == "shared_decision"
                )
                if len(decision_ids) == 1 and decision_ids[0] in valid:
                    decision = resolved_persistent_memory_store.get(decision_ids[0])
                    if (decision is not None
                            and (decision.id, decision.revision, decision.content_hash) in prepared.dependencies
                            and did_expose_decision(decision, result.text)):
                        adopted = MemorySourceRef(
                            id=decision.id, revision=decision.revision, content_hash=decision.content_hash,
                        )
            proactive_memory_allowed = request.use_persistent_memory and request.proactive.use_memory
            protected_shared_ids = {
                row.id for row in resolved_persistent_memory_store.active(include_historical=True)
                if is_shared_decision(row) and not is_owner_text_decision(row)
            } if request.proactive.model_planning else set()
            initiative_owner_allowed = (
                not desktop and request.proactive.enabled and request.proactive.everyday
                and request.proactive.model_planning and not request.proactive.paused and not learning_quarantine
            )
            prior_context = prepared.context.recent_messages
            initiative_reply_allowed = (
                not prepared.context.tool_data and not prepared.context.tentative_hint
                and not prepared.local_visual_dependencies
                and not prepared.context.session_excerpts and not prepared.context.session_summary
                and not prepared.context.session_recent_excerpts and not any(
                    row.visual_scope or not row.initiative_shareable for row in prior_context
                ) and not any(dep[0] in protected_shared_ids for dep in prepared.dependencies)
                and (not prepared.dependencies or proactive_memory_allowed)
            )
            turns = resolved_conversation_store.append_turn(
                request.session_id, request.message, result.text, prepared.dependencies,
                visual_scope=visual_scope,
                initiative_shareable=initiative_owner_allowed,
                initiative_reply_shareable=initiative_reply_allowed,
                adopted_decision=adopted,
            )
            semantic_memory.record(
                request.session_id, request_id, request.message,
                enabled=external_memory and not active.semantic_revoked,
                # No context / raw observation / reply enters the memory worker.
                # The local scope keeps these opted-in owner utterances out of
                # the ordinary window and is never included in provider input.
                shared_scope=request.shared_learning_target,
                admitted_epoch=active.admitted_memory_epoch,
                authorized=lambda: semantic_consent(request),
                adopted_decision=prior_decision,
            )
            scene = semantic_scene(request.message, result.semantic, prepared.scene)
            performance_context = (
                replace(prepared.context, purpose=scene)
                if result.semantic is not None else prepared.context
            )
            resolution = resolved_emotional_continuity_store.resolve(
                request.session_id,
                regulate_performance(result.performance, performance_context),
                character_profile,
                request.message,
                allow_carry=not (
                    (prepared.context.adaptation_enabled and topic_shift(request.message))
                    or (result.semantic is not None and result.semantic.topic_changed)
                ),
                honor_emotion_markers=not prepared.context.adaptation_enabled,
            )
            current_policy = resolve_policy_from_snapshot(
                dialogue_approved_memory(request.use_persistent_memory), scene, request.message,
                durable_current=request.use_persistent_memory and request.auto_learn_adaptation,
            ) if prepared.policy is not None else None
            stage = direct_stage(
                request.message, scene, resolution.performance, current_policy,
                has_shared_image=prepared.context.visual_context is not None,
                semantic=result.semantic,
            )
            if request.reflect_after_turn and not explicit_memory:
                reflections.record(request.session_id, request_id, ReflectionSnapshot(
                    message=request.message, reply=result.text[:1000], scene=scene,
                ))
            experience_ready = False
            experiences.behavior.set_automatic(
                request.session_id,
                automatic_behavior(request) and not (stale_adaptation_grant or active.adaptation_revoked),
            )
            if prepared.experience_generation is not None and not explicit_memory:
                visual = prepared.context.visual_context
                observed = ("shared-image",) if visual is not None else ()
                if visual is not None and visual.focused() is not None:
                    observed += ("shared-object",)
                review_ready = experiences.record(
                    request.session_id, request_id, request.message, scene,
                    generation=prepared.experience_generation, observed=observed,
                    allow_review=request.experience_reflection,
                    allow_semantic_behavior=(external_adaptation and request.auto_learn_behavior
                                             and not prepared.local_visual_dependencies
                                             and semantic_adaptation.available),
                    allow_semantic_preferences=(external_adaptation and request.auto_learn_adaptation
                                                and semantic_adaptation.available),
                    # Local-only image details must not reach a later external reflection via the assistant's text.
                    assistant_reply=result.text if not prepared.local_visual_dependencies and (
                        visual is None or visual.allow_openai_description
                    ) else None,
                    assistant_dependencies=prepared.dependencies,
                    selected=(stage.intent,),
                    state_changes=("topic-changed",) if result.semantic and result.semantic.topic_changed else (),
                    purpose=performance_context.purpose,
                    selected_speed_percent=prepared.context.speech_speed_percent if (
                        request.speech_cadence and request.speech_rate_adaptation
                    ) else None,
                    selected_gap_ms=prepared.context.speech_gap_ms if request.speech_cadence else None,
                    selected_policy=tuple(
                        f"{current_policy.scene}:{axis}:{getattr(current_policy, axis)}"
                        for axis in AXES
                        if current_policy and current_policy.sources.get(axis) in {"approved", "current"}
                    ),
                    applied_policy_versions=tuple(
                        dep for dep in prepared.dependencies
                        if (current_policy is not None and dep[0] in current_policy.memory_ids)
                        or dep in prepared.context.guidance_dependencies
                    ),
                )
                experience_ready = request.experience_reflection and review_ready
            semantic_adaptation.record(
                request.session_id, request_id, request.message,
                explicit=external_adaptation and request.auto_learn_adaptation,
                experience=external_adaptation and request.auto_learn_behavior,
                capture=experiences.behavior.take_semantic_capture(request.session_id, request_id)
                if external_adaptation and request.auto_learn_behavior else None,
                quarantine=learning_quarantine,
                authorized=lambda: adaptation_consent(request),
                preference_admission=active.preference_admission,
            )
            initiative = None
            other_turn_active = any(session != request.session_id for session in active_dialogues)
            if request.proactive.enabled and not other_turn_active and not other_client_activity(desktop):
                dispatched = {item.id for item in prepared.context.relevant_memories if item.id in valid}
                active = resolved_persistent_memory_store.active()
                selected = tuple(item for item in active if item.id in dispatched)
                if (not selected and request.use_persistent_memory and request.proactive.model_planning
                        and proactive_policy.model_configured and prepared.retrieval is not None
                        and prepared.retrieval.selection == "missing_evidence"
                        and request.visual_context is None and not request.unavailable_visual_reference):
                    # Missing a requested fact needn't hide a named project from a separate, opted-in next-step plan.
                    selected = initiative_topic_candidate(request.message, scene, active)
                proactive_options = request.proactive.model_copy(update={
                    "use_memory": request.proactive.use_memory and request.use_persistent_memory,
                })
                everyday_model = not desktop and request.proactive.everyday and request.proactive.model_planning
                speed, speed_source = prepared.context.speech_speed_percent, prepared.context.speech_speed_source
                initiative_rate = SpeechRateAdjustment(percent=speed, source=speed_source) if (
                    everyday_model and request.speech_rate_adaptation
                    and speed in {92, 108} and speed_source is not None
                ) else None
                initiative = proactive_policy.decide(
                    proactive_options, request.message, scene, selected,
                    # An unavailable image still anchors this turn; it isn't a cue to change the subject.
                    has_image=visual_scope is not None or prepared.local_visual_dependencies
                    or (everyday_model and learning_quarantine),
                    turns=turns, session_id=request.session_id,
                    reply=result.text, recent=prepared.context.recent_messages,
                    transcript_dependencies=tuple(dict.fromkeys((
                        *prepared.dependencies,
                        *(prepared.context.guidance_dependencies if initiative_rate or everyday_model else ()),
                    ))),
                    style=prepared.context.effective_style,
                    rate=initiative_rate,
                    # Do not repurpose a prior observation, tool result or owner-only memory via a generated reply.
                    share_reply=initiative_reply_allowed,
                )
                if desktop:
                    initiative = initiative.for_desktop()
            speech_guidance = None
            if desktop and request.speech_cadence:
                context = prepared.context
                speed = context.speech_speed_percent if request.speech_rate_adaptation else 100
                gap = context.speech_gap_ms
                if gap or speed != 100:
                    current_memories = dialogue_approved_memory(request.use_persistent_memory)
                    current_versions = {(row.id, row.revision, row.content_hash) for row in current_memories}
                    # Desktop speaks only the final reply. Don't apply a voice choice that wasn't
                    # still valid when the answer committed (for example on a concurrent Web edit).
                    current_guidance = guidance_for_dialogue(
                        current_memories, context.purpose, unquoted_text(request.message),
                        context.explicit_style or request.response_style,
                        durable_current=request.use_persistent_memory and request.auto_learn_adaptation,
                    )
                    current_speed = (
                        speech_speed_percent(current_guidance.items) if request.speech_rate_adaptation else 100
                    )
                    if (set(context.history_dependencies) <= current_versions
                            and (gap, speed) == (cadence_gap_ms(current_guidance.items), current_speed)):
                        speech_guidance = CommittedSpeechGuidance(
                            gap_ms=gap, speed_percent=speed,
                            speed_source=context.speech_speed_source if speed != 100 else None,
                        )
            return _CommittedDialogue(
                turns, resolved_conversation_store.summary(request.session_id) is not None,
                resolution, _memory_item(saved_memory) if saved_memory else None, candidate, stage, experience_ready,
                initiative, speech_guidance, " ".join(learning_notices) or None,
            )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if core_speech_lease is not None:
            core_speech_lease.start()
        try:
            yield
        finally:
            if core_speech_lease is not None:
                core_speech_lease.stop()
            reflections.close()
            await semantic_memory.aclose()
            await visual_learning.aclose()
            await semantic_adaptation.aclose()
            learning_consents.close()
            experiences.close()
            if continuous_reflection is not None and shared_reflection_budget is not None:
                shared_reflection_budget.close()
            if depth_budget is not None:
                depth_budget.close()
            try:
                await proactive_policy.aclose()
                if openai_planner is not None:
                    await openai_planner.aclose()
                if openai_reference is not None:
                    await openai_reference.aclose()
                if remote_experience is not None:
                    await remote_experience.aclose()
                close_semantic = getattr(semantic_extractor, "aclose", None)
                if close_semantic is not None:
                    await close_semantic()
                close_adaptation = getattr(adaptation_extractor, "aclose", None)
                if close_adaptation is not None:
                    await close_adaptation()
                if consolidation is not None:
                    await consolidation.aclose()
            finally:
                for resource in (resolved_provider, deep_provider, resolved_speech_provider):
                    close_resource = getattr(resource, "aclose", None)
                    if close_resource is not None:
                        await close_resource()

    app = FastAPI(
        lifespan=lifespan,
        title="Adaptive VRM Dialogue API",
        version="0.6.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    core_speech_lease = install_core_auth(app, core_credentials, proactive_policy.interfere_other_client)
    external_vision = OpenAIVisionProvider(resolved_settings) if (
        resolved_settings.openai_vision_enabled and resolved_settings.openai_api_key
    ) else None
    app.include_router(vision_router(
        vision_provider, resolved_settings.vision_timeout_seconds, inference_lane,
        observation_receipt=visual_observation_receipts.issue if visual_learning.available else None,
        external_provider=external_vision,
    ))
    app.include_router(reflections.router())
    app.include_router(experiences.router())
    app.include_router(experiences.behavior.router())
    app.include_router(consolidation_router(resolved_persistent_memory_store, planner=consolidation))

    @app.get("/api/health", response_model=HealthResponse, response_model_exclude_none=True)
    async def health() -> HealthResponse:
        ready = resolved_provider.ready
        message = resolved_provider.configuration_message
        if isinstance(resolved_provider, OllamaDialogueProvider):
            message = await resolved_provider.connection()
            ready = message is None
        return HealthResponse(
            status="ready" if ready else "configuration_error",
            provider=resolved_provider.name,
            model=resolved_provider.model,
            api_key_configured=resolved_settings.provider == "openai" and resolved_settings.api_key_configured,
            message=message or "Dialogue Providerは利用可能です。",
            session_memory_enabled=True,
            session_memory_max_turns=resolved_conversation_store.max_turns,
            session_summary_enabled=True,
            emotional_continuity_enabled=True,
            emotional_continuity_max_carry_turns=resolved_emotional_continuity_store.max_carry_turns,
            persistent_memory_enabled=True,
            semantic_memory_configured=True if semantic_memory.available else None,
            semantic_adaptation_configured=True if semantic_adaptation.available else None,
            visual_decision_learning_configured=True if visual_learning.available else None,
            persistent_memory_count=resolved_persistent_memory_store.count(),
            character=character_profile,
            deep_model_configured=True if deep_provider is not None else None,
            proactive_model_configured=True if proactive_policy.model_configured else None,
            dialogue_timing=dialogue_timing,
        )

    def verify_provider(transport: Request) -> None:
        selected = transport.headers.get("x-adaptive-expected-provider")
        if selected is not None and selected != resolved_provider.name:
            raise HTTPException(409, detail={
                "code": "dialogue_provider_changed",
                "message": "対話の接続先が変わりました。もう一度接続して確認してください。",
            })

    def verify_dialogue_client(request: DialogueRequest, transport: Request) -> bool:
        require_session_owner(transport, request.session_id)
        verify_provider(transport)
        desktop = getattr(transport.state, "core_client", None) == "desktop"
        if desktop and (
            transport.headers.get("x-adaptive-expected-provider") != resolved_provider.name
            or request.visual_context is not None or request.unavailable_visual_reference
            or request.deep_reasoning or request.learning_tools or request.experience_reflection
            or request.reflect_after_turn or request.auto_learn_behavior or request.shared_learning_target is not None
            or request.shared_memory_owner_text_external
            or request.shared_learning_quarantined
            or request.shared_learning_focus is not None
            or request.shared_learning_visual is not None
            or request.auto_memory_external
            or request.auto_adaptation_external
        ):
            raise HTTPException(409, detail="reconnect_shared_core")
        if desktop and request.proactive.enabled:
            if transport.headers.get(DESKTOP_PROACTIVE_HEADER) != DESKTOP_PROACTIVE_CAPABILITY:
                raise HTTPException(409, detail="reconnect_shared_core")
            require_desktop_proactive(transport, request.proactive)
            if not (request.proactive.display or request.proactive.speak):
                raise HTTPException(422, detail="desktop_proactive_output_required")
        return desktop

    def require_desktop_proactive(transport: Request, options: ProactiveOptions | None = None) -> None:
        if (getattr(transport.state, "core_client", None) != "desktop"
                or transport.headers.get(DESKTOP_PROACTIVE_HEADER) != DESKTOP_PROACTIVE_CAPABILITY):
            raise HTTPException(403, detail="desktop_proactive_capability_required")
        if not transport.headers.get("x-adaptive-expected-instance"):
            raise HTTPException(428, detail="expected_core_instance_required")
        if transport.headers.get("x-adaptive-expected-provider") != resolved_provider.name:
            raise HTTPException(409, detail="reconnect_shared_core")
        if options is not None and "display" not in options.model_fields_set:
            raise HTTPException(422, detail="desktop_proactive_display_opt_in_required")

    def verify_proactive_owner(transport: Request, body: ProactiveClaim) -> bool:
        require_session_owner(transport, body.session_id)
        desktop = getattr(transport.state, "core_client", None) == "desktop"
        if desktop:
            require_desktop_proactive(transport, body.options)
        return desktop

    def other_client_activity(desktop: bool) -> bool:
        return core_speech_lease is not None and core_speech_lease.other_manual_activity(
            "desktop" if desktop else "web",
        )

    def proactive_busy(desktop: bool) -> bool:
        return bool(active_dialogues) or other_client_activity(desktop)

    @app.post("/api/dialogue/local/prepare")
    async def prepare_local_dialogue(response: Response) -> dict[str, str]:
        if not isinstance(resolved_provider, OllamaDialogueProvider):
            raise HTTPException(409, detail="local_dialogue_not_selected")
        try:
            await resolved_provider.prepare()
        except ProviderError as error:
            raise HTTPException(
                error.status_code, detail={"code": error.code, "message": error.public_message},
            ) from error
        response.headers["Cache-Control"] = "no-store"
        return {"status": "ready", "model": resolved_provider.model}

    @app.post("/api/dialogue", response_model=DialogueResponse)
    async def dialogue(request: DialogueRequest, transport: Request) -> DialogueResponse:
        desktop = verify_dialogue_client(request, transport)
        if not adaptation_consent(request):
            semantic_adaptation.revoke(request.session_id)
        if not (adaptation_consent(request) and request.auto_learn_behavior):
            experiences.pause_semantic_behavior(request.session_id)
        request_id = uuid4().hex
        started_at = perf_counter()
        active_dialogue = _ActiveDialogue(
            shared_memory_scope=request.shared_learning_target,
            local_visual_learning=request.shared_learning_visual is not None,
            memory_grant_revision=request.memory_consent_revision
            if not desktop and semantic_consent(request) else None,
            adaptation_grant_revision=request.adaptation_consent_revision
            if not desktop and adaptation_consent(request) else None,
        )

        async with active_dialogue_lock:
            if request.session_id in active_dialogues:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "dialogue_in_progress",
                        "message": "この会話では既に応答を生成しています。",
                        "request_id": request_id,
                    },
                )
            active_dialogue.admitted_memory_epoch = semantic_memory.mutation_epoch
            if request.use_persistent_memory and request.auto_learn_adaptation:
                active_dialogue.preference_admission = resolved_persistent_memory_store.behavior.admit_preference()
            active_dialogue.shared_experience_revision = shared_experience_revision(request, transport, desktop=desktop)
            active_dialogues[request.session_id] = active_dialogue
            semantic_memory.align_scope(
                request.session_id, request.shared_learning_target,
                authorized=not desktop and semantic_memory_admitted(request),
            )
            align_visual_learning(request, desktop=desktop)
            reflections.invalidate(request.session_id)
            proactive_policy.interfere()
            capture = experiences.capture_generation(request.session_id) if (
                request.experience_reflection or automatic_behavior(request)
            ) else None
            active_dialogue.experience_generation = capture

        try:
            try:
                async def generate() -> tuple[_PreparedDialogue, ProviderReply]:
                    async with dialogue_timing.enforce(started_at):
                        prepared = await prepare_dialogue(request, request_id, capture, active_dialogue)
                        require_dialogue_sources_current(active_dialogue)
                        selected, prepared = route_provider(request, prepared)
                        return prepared, await selected.generate_reply(
                            request.message, prepared.context, prepared.context.effective_style, request_id,
                        )

                async with active_dialogue_lock:
                    if active_dialogue.cancel_requested:
                        raise _DialogueCancelled
                    provider_task = asyncio.create_task(generate())
                    active_dialogue.provider_task = provider_task

                try:
                    prepared, result = await provider_task
                except asyncio.CancelledError:
                    if active_dialogue.cancel_requested:
                        raise _DialogueCancelled from None
                    raise

                committed = await commit_dialogue(
                    active_dialogue, request, prepared, result, request_id, started_at, desktop=desktop,
                )
            except _DialogueCancelled:
                latency_ms = round((perf_counter() - started_at) * 1000)
                logger.info(
                    "dialogue_cancelled request_id=%s provider=%s latency_ms=%s",
                    request_id,
                    resolved_provider.name,
                    latency_ms,
                )
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "dialogue_cancelled",
                        "message": "応答生成を停止しました。",
                        "request_id": request_id,
                    },
                ) from None
            except (ProviderError, _DialogueMemorySaveError) as error:
                latency_ms = round((perf_counter() - started_at) * 1000)
                logger.warning(
                    "dialogue_failed request_id=%s provider=%s code=%s latency_ms=%s",
                    request_id,
                    resolved_provider.name,
                    error.code,
                    latency_ms,
                )
                raise HTTPException(
                    status_code=error.status_code,
                    detail={"code": error.code, "message": error.public_message, "request_id": request_id},
                ) from error
            except Exception as error:
                latency_ms = round((perf_counter() - started_at) * 1000)
                logger.error(
                    "dialogue_failed request_id=%s provider=%s code=unexpected error_type=%s latency_ms=%s",
                    request_id,
                    resolved_provider.name,
                    type(error).__name__,
                    latency_ms,
                )
                raise HTTPException(
                    status_code=500,
                    detail={
                        "code": "unexpected_error",
                        "message": "予期しないエラーが発生しました。",
                        "request_id": request_id,
                    },
                ) from None

            latency_ms = round((perf_counter() - started_at) * 1000)
            logger.info(
                "dialogue_completed request_id=%s provider=%s model=%s latency_ms=%s "
                "response_style=%s memory_turns=%s upstream_request_id=%s",
                request_id,
                resolved_provider.name,
                resolved_provider.model,
                latency_ms,
                request.response_style,
                committed.turns,
                result.upstream_request_id or "none",
            )
            return DialogueResponse(
                reply=result.text,
                response_style=request.response_style,
                performance=committed.resolution.performance,
                continuity=committed.resolution.continuity,
                provider=resolved_provider.name,
                model=result.model_run.model if result.model_run is not None else resolved_provider.model,
                request_id=request_id,
                latency_ms=latency_ms,
                first_text_ms=latency_ms,
                text_complete_ms=latency_ms,
                session_id=request.session_id,
                memory_turns=committed.turns,
                memory_max_turns=resolved_conversation_store.max_turns,
                session_summary_available=committed.summary_available,
                relevant_memory_count=len(prepared.context.relevant_memories),
                saved_memory=committed.saved_memory,
                learning_notice=committed.learning_notice,
                memory_candidate=committed.candidate,
                ai_context=_context_diagnostics(prepared, result, committed.stage),
                stage_direction=committed.stage,
                speech_guidance=committed.speech_guidance,
                reflection_ready=request.reflect_after_turn and committed.saved_memory is None,
                experience_ready=committed.experience_ready,
                proactive=committed.proactive,
            )
        finally:
            async with active_dialogue_lock:
                if active_dialogues.get(request.session_id) is active_dialogue:
                    active_dialogues.pop(request.session_id, None)

    @app.post("/api/dialogue/stream")
    async def dialogue_stream(request: DialogueRequest, transport: Request) -> StreamingResponse:
        desktop = verify_dialogue_client(request, transport)
        if not adaptation_consent(request):
            semantic_adaptation.revoke(request.session_id)
        if not (adaptation_consent(request) and request.auto_learn_behavior):
            experiences.pause_semantic_behavior(request.session_id)
        request_id = uuid4().hex
        started_at = perf_counter()
        active_dialogue = _ActiveDialogue(
            shared_memory_scope=request.shared_learning_target,
            local_visual_learning=request.shared_learning_visual is not None,
            memory_grant_revision=request.memory_consent_revision
            if not desktop and semantic_consent(request) else None,
            adaptation_grant_revision=request.adaptation_consent_revision
            if not desktop and adaptation_consent(request) else None,
        )

        async with active_dialogue_lock:
            if request.session_id in active_dialogues:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "dialogue_in_progress",
                        "message": "この会話では既に応答を生成しています。",
                        "request_id": request_id,
                    },
                )
            active_dialogue.admitted_memory_epoch = semantic_memory.mutation_epoch
            if request.use_persistent_memory and request.auto_learn_adaptation:
                active_dialogue.preference_admission = resolved_persistent_memory_store.behavior.admit_preference()
            active_dialogue.shared_experience_revision = shared_experience_revision(request, transport, desktop=desktop)
            active_dialogues[request.session_id] = active_dialogue
            semantic_memory.align_scope(
                request.session_id, request.shared_learning_target,
                authorized=not desktop and semantic_memory_admitted(request),
            )
            align_visual_learning(request, desktop=desktop)
            reflections.invalidate(request.session_id)
            proactive_policy.interfere()
            capture = experiences.capture_generation(request.session_id) if (
                request.experience_reflection or automatic_behavior(request)
            ) else None
            active_dialogue.experience_generation = capture

        async def stream_body() -> AsyncIterator[bytes]:
            provider_task: asyncio.Task[object] | None = None
            prepared: _PreparedDialogue | None = None
            first_text_ms: int | None = None
            text_complete_ms: int | None = None
            try:
                yield _ndjson(
                    {
                        "type": "start",
                        "request_id": request_id,
                        "provider": resolved_provider.name,
                        "model": resolved_provider.model,
                    }
                )

                queue: asyncio.Queue[
                    ProviderTextDelta | ProviderStreamCompleted | SpeechStageCue | _ProviderStreamFailure | None
                ]
                queue = asyncio.Queue()

                async def pump_provider() -> None:
                    nonlocal prepared
                    try:
                        async with dialogue_timing.enforce(started_at):
                            prepared = await prepare_dialogue(request, request_id, capture, active_dialogue)
                            require_dialogue_sources_current(active_dialogue)
                            selected, prepared = route_provider(request, prepared)
                            async for event in stream_provider_reply(
                                selected,
                                request.message,
                                prepared.context,
                                prepared.context.effective_style,
                                request_id,
                            ):
                                queue.put_nowait(event)
                    except BaseException as error:
                        queue.put_nowait(_ProviderStreamFailure(error))

                async with active_dialogue_lock:
                    if active_dialogue.cancel_requested:
                        raise _DialogueCancelled
                    provider_task = asyncio.create_task(pump_provider())
                    # This also wakes the reader if cancellation prevents the pump from starting.
                    provider_task.add_done_callback(lambda _task: queue.put_nowait(None))
                    active_dialogue.provider_task = provider_task

                result: ProviderReply | None = None
                controls_announced = False
                while result is None:
                    event = await queue.get()
                    require_dialogue_sources_current(active_dialogue)
                    dialogue_timing.require_remaining(started_at)
                    if event is None:
                        raise ProviderError(
                            502,
                            "incomplete_stream",
                            "AIの応答が完了する前に接続が終了しました。もう一度試してください。",
                        )
                    if isinstance(event, _ProviderStreamFailure):
                        if isinstance(event.error, asyncio.CancelledError):
                            if active_dialogue.cancel_requested:
                                raise _DialogueCancelled
                            raise event.error
                        if isinstance(event.error, Exception):
                            raise event.error
                        raise RuntimeError("Provider stream failed with a non-standard error.")
                    if not controls_announced and prepared is not None:
                        controls_announced = True
                        policy = prepared.policy
                        if request.stage_policy_stream and policy and any(
                            source in {"approved", "current"} for source in policy.sources.values()
                        ):
                            yield _ndjson({"type": "turn_stage_policy", "policy": policy.model_copy(
                                update={"memory_ids": ()},
                            ).model_dump(mode="json")})
                            require_dialogue_sources_current(active_dialogue)
                            dialogue_timing.require_remaining(started_at)
                        context = prepared.context
                        rate_supported = request.speech_rate_adaptation and context.speech_speed_source is not None
                        rate_changed = rate_supported and context.speech_speed_percent != 100
                        if request.speech_cadence and (context.speech_gap_ms or rate_changed):
                            pacing = {"type": "turn_pacing", "gap_ms": context.speech_gap_ms}
                            if rate_changed:
                                pacing.update(speed_percent=context.speech_speed_percent,
                                              speed_source=context.speech_speed_source)
                            yield _ndjson(pacing)
                            require_dialogue_sources_current(active_dialogue)
                            dialogue_timing.require_remaining(started_at)
                    if isinstance(event, SpeechStageCue):
                        yield _ndjson(event.model_dump(mode="json"))
                        continue
                    if isinstance(event, ProviderTextDelta):
                        if not event.text:
                            continue
                        elapsed_ms = round((perf_counter() - started_at) * 1000)
                        if first_text_ms is None:
                            first_text_ms = elapsed_ms
                        yield _ndjson(
                            {
                                "type": "text_delta",
                                "delta": event.text,
                                "elapsed_ms": elapsed_ms,
                            }
                        )
                        continue
                    result = event.reply
                    text_complete_ms = round((perf_counter() - started_at) * 1000)

                assert prepared is not None
                committed = await commit_dialogue(
                    active_dialogue, request, prepared, result, request_id, started_at, desktop=desktop,
                )

                latency_ms = round((perf_counter() - started_at) * 1000)
                resolved_first_text_ms = first_text_ms if first_text_ms is not None else text_complete_ms
                response = DialogueResponse(
                    reply=result.text,
                    response_style=request.response_style,
                    performance=committed.resolution.performance,
                    continuity=committed.resolution.continuity,
                    provider=resolved_provider.name,
                    model=result.model_run.model if result.model_run is not None else resolved_provider.model,
                    request_id=request_id,
                    latency_ms=latency_ms,
                    first_text_ms=resolved_first_text_ms,
                    text_complete_ms=text_complete_ms,
                    session_id=request.session_id,
                    memory_turns=committed.turns,
                    memory_max_turns=resolved_conversation_store.max_turns,
                    session_summary_available=committed.summary_available,
                    relevant_memory_count=len(prepared.context.relevant_memories),
                    saved_memory=committed.saved_memory,
                    learning_notice=committed.learning_notice,
                    memory_candidate=committed.candidate,
                    ai_context=_context_diagnostics(prepared, result, committed.stage),
                    stage_direction=committed.stage,
                    speech_guidance=committed.speech_guidance,
                    reflection_ready=request.reflect_after_turn and committed.saved_memory is None,
                    experience_ready=committed.experience_ready,
                    proactive=committed.proactive,
                )
                logger.info(
                    "dialogue_stream_completed request_id=%s provider=%s model=%s first_text_ms=%s "
                    "text_complete_ms=%s latency_ms=%s response_style=%s memory_turns=%s upstream_request_id=%s",
                    request_id,
                    resolved_provider.name,
                    resolved_provider.model,
                    resolved_first_text_ms,
                    text_complete_ms,
                    latency_ms,
                    request.response_style,
                    committed.turns,
                    result.upstream_request_id or "none",
                )
                yield _ndjson({"type": "complete", "response": response.model_dump(mode="json")})
            except _DialogueCancelled:
                latency_ms = round((perf_counter() - started_at) * 1000)
                logger.info(
                    "dialogue_stream_cancelled request_id=%s provider=%s latency_ms=%s",
                    request_id,
                    resolved_provider.name,
                    latency_ms,
                )
                yield _stream_error(
                    "dialogue_cancelled",
                    "応答生成を停止しました。",
                    request_id,
                )
            except (ProviderError, _DialogueMemorySaveError) as error:
                latency_ms = round((perf_counter() - started_at) * 1000)
                logger.warning(
                    "dialogue_stream_failed request_id=%s provider=%s code=%s latency_ms=%s",
                    request_id,
                    resolved_provider.name,
                    error.code,
                    latency_ms,
                )
                yield _stream_error(error.code, error.public_message, request_id)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                latency_ms = round((perf_counter() - started_at) * 1000)
                logger.error(
                    "dialogue_stream_failed request_id=%s provider=%s code=unexpected error_type=%s latency_ms=%s",
                    request_id,
                    resolved_provider.name,
                    type(error).__name__,
                    latency_ms,
                )
                yield _stream_error(
                    "unexpected_error",
                    "予期しないエラーが発生しました。",
                    request_id,
                )
            finally:
                if provider_task is not None and not provider_task.done():
                    provider_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await provider_task
                async with active_dialogue_lock:
                    if active_dialogues.get(request.session_id) is active_dialogue:
                        active_dialogues.pop(request.session_id, None)

        return StreamingResponse(
            stream_body(),
            media_type="application/x-ndjson",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
                "X-Content-Type-Options": "nosniff",
                "X-Request-Id": request_id,
                "X-Adaptive-Dialogue-Timing": f"{dialogue_timing.total_ms},{dialogue_timing.idle_ms}",
            },
        )

    @app.delete(
        "/api/dialogue/sessions/{session_id}/active",
        response_model=DialogueCancellationResponse,
    )
    async def cancel_active_dialogue(
        session_id: Annotated[
            str,
            Path(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
        ],
    ) -> DialogueCancellationResponse:
        async with active_dialogue_lock:
            proactive_policy.invalidate(session_id)
            active_dialogue = active_dialogues.get(session_id)
            if active_dialogue is None or active_dialogue.committing:
                return DialogueCancellationResponse(session_id=session_id, cancelled=False)
            active_dialogue.cancel_requested = True
            semantic_memory.revoke(session_id)
            resolved_conversation_store.clear_adopted_decisions(session_id)
            semantic_adaptation.revoke(session_id)
            everyday_memory.reset(session_id)
            if active_dialogue.experience_generation is not None:
                experiences.note_interruption(session_id, active_dialogue.experience_generation)
            provider_task = active_dialogue.provider_task
            if provider_task is not None and not provider_task.done():
                provider_task.cancel()

        settled = provider_task is None or provider_task.done()
        if provider_task is not None and not provider_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(provider_task), timeout=5)
                settled = provider_task.done()
            except asyncio.CancelledError:
                if not provider_task.cancelled():
                    raise
                settled = True
            except TimeoutError:
                settled = False

        logger.info("dialogue_cancel_requested accepted=true provider_settled=%s", settled)
        return DialogueCancellationResponse(session_id=session_id, cancelled=True)

    @app.delete("/api/dialogue/sessions/{session_id}", response_model=SessionResetResponse)
    async def reset_dialogue_session(
        session_id: Annotated[
            str,
            Path(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
        ],
    ) -> SessionResetResponse:
        async with active_dialogue_lock:
            active = active_dialogues.get(session_id)
            if active is not None and not active.cancel_requested:
                raise HTTPException(
                    409,
                    detail={
                        "code": "dialogue_in_progress",
                        "message": "応答を停止してから会話をリセットしてください。",
                    },
                )
            async with state_lock:
                reflections.invalidate(session_id)
                proactive_policy.invalidate(session_id)
                everyday_memory.reset(session_id)
                semantic_memory.revoke(session_id)
                visual_learning.reset(session_id)
                semantic_adaptation.revoke(session_id)
                experiences.discard(session_id)
                cleared_turns = resolved_conversation_store.reset(session_id)
                cleared_emotional_state = resolved_emotional_continuity_store.reset(session_id)
        logger.info("dialogue_session_reset cleared_turns=%s", cleared_turns)
        return SessionResetResponse(
            session_id=session_id,
            cleared_turns=cleared_turns,
            cleared_emotional_state=cleared_emotional_state,
        )

    @app.get("/api/memories", response_model=PersistentMemoryListResponse)
    async def list_persistent_memories() -> PersistentMemoryListResponse:
        async with state_lock:
            items = resolved_persistent_memory_store.list()
        return PersistentMemoryListResponse(
            items=[_memory_item(item) for item in items],
            total=resolved_persistent_memory_store.count(),
        )

    @app.get("/api/learning-consents", response_model=LearningConsents)
    async def read_learning_consents(transport: Request, response: Response) -> LearningConsents:
        require_learning_consent_web(transport)
        response.headers["Cache-Control"] = "no-store"
        async with state_lock:
            return learning_consents.read()

    @app.patch("/api/learning-consents", response_model=LearningConsents)
    async def update_learning_consent(
        change: LearningConsentUpdate, transport: Request, response: Response,
    ) -> LearningConsents:
        require_learning_consent_web(transport)
        response.headers["Cache-Control"] = "no-store"
        async with active_dialogue_lock, state_lock:
            try:
                result, changed = learning_consents.update(change)
            except LearningConsentConflict as error:
                raise HTTPException(409, detail="learning_consent_changed") from error
            except LearningConsentUnavailable as error:
                raise HTTPException(503, detail="learning_processor_unavailable") from error
            if changed:
                if change.purpose == "memory":
                    for active in active_dialogues.values():
                        if active.memory_grant_revision is not None:
                            active.semantic_revoked = True
                    semantic_memory.revoke_all()
                    resolved_conversation_store.clear_adopted_decisions()
                elif change.purpose == "adaptation":
                    for active in active_dialogues.values():
                        if active.adaptation_grant_revision is not None:
                            active.adaptation_revoked = True
                    experiences.pause_semantic_behavior_all()
                    semantic_adaptation.revoke_all()
                elif not change.allowed:
                    resolved_conversation_store.clear_adopted_decisions(record_ids={
                        row.id for row in resolved_persistent_memory_store.active(include_historical=True)
                        if is_local_visual_decision(row)
                    })
                cancel_stale_dialogue_sources()
            return result

    @app.get("/api/dialogue/sessions/{session_id}/semantic-memory")
    async def semantic_memory_status(
        session_id: Annotated[str, Path(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
        transport: Request, response: Response,
    ) -> dict[str, str | int | bool]:
        require_session_owner(transport, session_id)
        response.headers["Cache-Control"] = "no-store"
        return semantic_memory.status(session_id)

    @app.delete("/api/dialogue/sessions/{session_id}/semantic-memory", status_code=204)
    async def stop_semantic_memory(
        session_id: Annotated[str, Path(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
        transport: Request,
        shared_learning_target: Annotated[str | None, Query(pattern=r"^[a-f0-9-]{36}$")] = None,
    ) -> Response:
        require_session_owner(transport, session_id)
        async with active_dialogue_lock, state_lock:
            active = active_dialogues.get(session_id)
            if active is not None and (
                shared_learning_target == active.shared_memory_scope
                or (shared_learning_target is None and not active.local_visual_learning)
            ):
                active.semantic_revoked = True
            if shared_learning_target is None:
                if active is not None and active.shared_memory_scope is not None and not active.local_visual_learning:
                    semantic_memory.revoke_scope(session_id, active.shared_memory_scope)
                semantic_memory.stop(session_id)
                resolved_conversation_store.clear_adopted_decisions(session_id)
                everyday_memory.reset(session_id)
            else:
                semantic_memory.revoke_scope(session_id, shared_learning_target)
                everyday_memory.reset_scope(session_id, shared_learning_target)
                visual_learning.reset(session_id, shared_learning_target)
            cancel_stale_dialogue_sources()
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.get("/api/dialogue/sessions/{session_id}/semantic-adaptation")
    async def semantic_adaptation_status(
        session_id: Annotated[str, Path(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
        transport: Request, response: Response,
    ) -> dict[str, str | int | bool]:
        require_session_owner(transport, session_id)
        response.headers["Cache-Control"] = "no-store"
        return semantic_adaptation.status(session_id)

    @app.delete("/api/dialogue/sessions/{session_id}/semantic-adaptation", status_code=204)
    async def stop_semantic_adaptation(
        session_id: Annotated[str, Path(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
        transport: Request,
    ) -> Response:
        require_session_owner(transport, session_id)
        async with active_dialogue_lock, state_lock:
            active = active_dialogues.get(session_id)
            if active is not None:
                active.adaptation_revoked = True
            semantic_adaptation.revoke(session_id)
            experiences.pause_semantic_behavior(session_id)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.post("/api/proactive/offer", response_model=ProactiveDecision, response_model_exclude_none=True)
    async def proactive_offer(body: ProactiveOfferRequest, transport: Request, response: Response) -> ProactiveDecision:
        desktop = verify_proactive_owner(transport, body)
        async with active_dialogue_lock, state_lock:
            decision = proactive_policy.poll(body, resolved_persistent_memory_store, busy=proactive_busy(desktop))
        response.headers["Cache-Control"] = "no-store"
        return decision.for_desktop() if desktop else decision

    @app.post("/api/proactive/presentation", response_model=ProactivePresentation, response_model_exclude_none=True)
    async def present_proactive(body: ProactiveClaim, transport: Request) -> ProactivePresentation:
        desktop = verify_proactive_owner(transport, body)
        async with active_dialogue_lock, state_lock:
            value = proactive_policy.present(body, resolved_persistent_memory_store, busy=proactive_busy(desktop))
        if value is None:
            raise HTTPException(409, detail="proactive_presentation_unavailable")
        return value

    @app.post("/api/proactive/cancel", status_code=204)
    async def cancel_proactive(body: ProactiveCancel, transport: Request) -> Response:
        require_session_owner(transport, body.session_id)
        if getattr(transport.state, "core_client", None) == "desktop":
            require_desktop_proactive(transport)
        async with active_dialogue_lock, state_lock:
            proactive_policy.cancel(body)
        return Response(status_code=204)

    @app.post("/api/proactive/claim")
    async def claim_proactive(body: ProactiveClaim, transport: Request, response: Response) -> dict[str, object]:
        desktop = verify_proactive_owner(transport, body)
        async with active_dialogue_lock, state_lock:
            line = proactive_policy.claim(body, resolved_persistent_memory_store, busy=proactive_busy(desktop))
            delivery_token = body.offer if proactive_policy.delivery_pending(body.offer) else None
            rate = proactive_policy.delivery_rate(body.offer)
        if line is None:
            raise HTTPException(409, detail="proactive_offer_unavailable")
        response.headers["Cache-Control"] = "no-store"
        return {"text": line, **({"delivery_token": delivery_token} if delivery_token else {}),
                **({"rate_adjustment": rate} if rate else {})}

    @app.post("/api/proactive/delivery")
    async def deliver_proactive(body: ProactiveClaim, transport: Request) -> Response:
        desktop = verify_proactive_owner(transport, body)
        async with active_dialogue_lock, state_lock:
            if desktop and (core_speech_lease is None or not core_speech_lease.owns_initiative(
                "desktop", transport.headers.get("x-adaptive-speech-lease", ""),
            )):
                raise HTTPException(409, detail="proactive_initiative_lease_required")
            allowed = proactive_policy.deliver(body, resolved_persistent_memory_store, busy=proactive_busy(desktop))
        if not allowed:
            raise HTTPException(409, detail="proactive_delivery_unavailable")
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.post("/api/proactive/heard", status_code=204)
    async def observed_proactive(body: ProactiveObserved, transport: Request) -> Response:
        require_session_owner(transport, body.session_id)
        if getattr(transport.state, "core_client", None) == "desktop":
            raise HTTPException(403, detail="web_presentation_receipt_required")
        async with active_dialogue_lock, state_lock:
            receipt = proactive_policy.observe(
                body, resolved_persistent_memory_store, busy=proactive_busy(False),
            )
            if receipt is None:
                raise HTTPException(409, detail="proactive_receipt_unavailable")
            if receipt.event is not None:
                resolved_conversation_store.append_initiative(
                    body.session_id, receipt.event.delivery_id, receipt.event.text, receipt.event.dependencies,
                )
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.post("/api/memories", response_model=PersistentMemoryMutationResponse)
    async def create_persistent_memory(
        request: PersistentMemoryCreateRequest,
    ) -> PersistentMemoryMutationResponse:
        try:
            async with state_lock:
                item, created = resolved_persistent_memory_store.create(
                    request.content, kind=request.kind, facet=request.facet,
                    timeline=request.timeline,
                )
        except ValueError as error:
            raise HTTPException(status_code=422, detail={"code": "invalid_memory", "message": str(error)}) from error
        return PersistentMemoryMutationResponse(item=_memory_item(item), created=created)

    @app.post("/api/memories/shared-decision", response_model=PersistentMemoryMutationResponse)
    async def create_shared_decision(
        request: SharedDecisionCreateRequest, response: Response,
    ) -> PersistentMemoryMutationResponse:
        try:
            async with state_lock:
                item, created = resolved_persistent_memory_store.create_shared_decision(
                    request.topic, request.choice, request.reason,
                )
        except ValueError as error:
            raise HTTPException(status_code=422, detail={"code": "invalid_memory", "message": str(error)}) from error
        response.headers["Cache-Control"] = "no-store"
        return PersistentMemoryMutationResponse(item=_memory_item(item), created=created)

    @app.patch("/api/memories/{memory_id}", response_model=PersistentMemoryMutationResponse)
    async def update_persistent_memory(
        memory_id: Annotated[str, Path(min_length=32, max_length=32, pattern=r"^[a-f0-9]{32}$")],
        request: PersistentMemoryUpdateRequest,
        transport: Request,
    ) -> PersistentMemoryMutationResponse:
        require_memory_revision(transport, request.expected_revision)
        try:
            async with active_dialogue_lock, state_lock:
                previous = resolved_persistent_memory_store.get(memory_id)
                item = resolved_persistent_memory_store.update(
                    memory_id, request.content, kind=request.kind, facet=request.facet,
                    enabled=request.enabled, expected_revision=request.expected_revision,
                    timeline=request.timeline,
                )
                if item is not None:
                    semantic_memory.memory_changed(previous, item)
                    cancel_stale_dialogue_sources()
        except MemoryRevisionError as error:
            raise HTTPException(status_code=409, detail={"code": "stale_memory", "message": str(error)}) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail={"code": "duplicate_memory", "message": str(error)}) from error
        if item is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "memory_not_found", "message": "指定された長期記憶は見つかりません。"},
            )
        return PersistentMemoryMutationResponse(item=_memory_item(item), created=False)

    @app.get("/api/memories/{memory_id}/follow-up")
    async def memory_follow_up(
        memory_id: Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")], revision: int,
        intent: InitiativeIntent = "continue_topic",
    ) -> dict[str, str]:
        item = next((
            row for row in resolved_persistent_memory_store.active()
            if row.id == memory_id and row.revision == revision and can_follow_initiative(row, intent)
        ), None)
        if item is None:
            raise HTTPException(409, detail="stale_follow_up")
        return {"draft": initiative_draft(item, intent)}

    @app.delete("/api/memories/{memory_id}", response_model=PersistentMemoryDeleteResponse)
    async def delete_persistent_memory(
        memory_id: Annotated[str, Path(min_length=32, max_length=32, pattern=r"^[a-f0-9]{32}$")],
        expected_revision: Annotated[int | None, Query(ge=1)] = None,
    ) -> PersistentMemoryDeleteResponse:
        try:
            async with active_dialogue_lock, state_lock:
                previous = resolved_persistent_memory_store.get(memory_id)
                deleted = resolved_persistent_memory_store.delete(memory_id, expected_revision=expected_revision)
                if deleted:
                    semantic_memory.memory_changed(previous)
                    cancel_stale_dialogue_sources()
        except MemoryRevisionError as error:
            raise HTTPException(status_code=409, detail={"code": "stale_memory", "message": str(error)}) from error
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail={"code": "memory_not_found", "message": "指定された長期記憶は見つかりません。"},
            )
        return PersistentMemoryDeleteResponse(id=memory_id, deleted=True)

    @app.delete("/api/memories", response_model=PersistentMemoryClearResponse)
    async def clear_persistent_memories() -> PersistentMemoryClearResponse:
        async with active_dialogue_lock, state_lock:
            invalidate_semantic_learning()
            deleted_count = resolved_persistent_memory_store.clear()
            experiences.behavior.clear()
            cancel_stale_dialogue_sources()
        return PersistentMemoryClearResponse(deleted_count=deleted_count)

    @app.get("/api/speech/health", response_model=SpeechHealthResponse)
    async def speech_health() -> SpeechHealthResponse:
        health_result = await resolved_speech_provider.check_health()
        return SpeechHealthResponse(
            status="ready" if health_result.available else "unavailable",
            provider=resolved_speech_provider.name,
            speaker_id=resolved_speech_provider.speaker_id,
            engine_version=health_result.engine_version,
            speaker_name=health_result.speaker_name,
            style_name=health_result.style_name,
            credit=health_result.credit,
            message=health_result.message,
        )

    @app.get("/api/speech/voices", response_model=VoiceCatalog)
    async def speech_voices() -> VoiceCatalog:
        try:
            return await resolved_speech_provider.list_voices()
        except SpeechProviderError as error:
            raise HTTPException(
                status_code=error.status_code, detail={"code": error.code, "message": error.public_message},
            ) from error

    @app.post("/api/speech")
    async def speech(request: SpeechRequest) -> Response:
        request_id = uuid4().hex
        started_at = perf_counter()
        speaker_id = request.voice.speaker_id if request.voice else resolved_speech_provider.speaker_id
        try:
            if request.rate_adjustment is not None:
                synthesis = await resolved_speech_provider.synthesize(
                    request.text, request_id, voice=request.voice, rate_adjustment=request.rate_adjustment,
                )
            elif request.voice is None:
                synthesis = await resolved_speech_provider.synthesize(request.text, request_id)
            else:
                synthesis = await resolved_speech_provider.synthesize(request.text, request_id, voice=request.voice)
        except SpeechProviderError as error:
            latency_ms = round((perf_counter() - started_at) * 1000)
            logger.warning(
                "speech_failed request_id=%s provider=%s speaker_id=%s code=%s latency_ms=%s",
                request_id,
                resolved_speech_provider.name,
                speaker_id,
                error.code,
                latency_ms,
            )
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": error.public_message, "request_id": request_id},
            ) from error
        except Exception as error:
            latency_ms = round((perf_counter() - started_at) * 1000)
            logger.exception(
                "speech_failed request_id=%s provider=%s speaker_id=%s code=unexpected latency_ms=%s",
                request_id,
                resolved_speech_provider.name,
                speaker_id,
                latency_ms,
            )
            raise HTTPException(
                status_code=500,
                detail={
                    "code": "unexpected_error",
                    "message": "音声生成中に予期しないエラーが発生しました。",
                    "request_id": request_id,
                },
            ) from error

        latency_ms = round((perf_counter() - started_at) * 1000)
        logger.info(
            "speech_completed request_id=%s provider=%s speaker_id=%s latency_ms=%s bytes=%s",
            request_id,
            resolved_speech_provider.name,
            speaker_id,
            latency_ms,
            len(synthesis.audio),
        )
        response_headers = {
            "X-Request-Id": request_id, "Cache-Control": "no-store", "X-Speech-Speaker-Id": str(speaker_id),
        }
        if (rate_percent := getattr(synthesis, "rate_percent", None)) is not None:
            response_headers["X-Speech-Rate-Percent"] = str(rate_percent)
        response_headers.update(speech_timing_headers(synthesis.timing))
        if (server_timing := speech_server_timing(synthesis.metrics)) is not None:
            response_headers["Server-Timing"] = server_timing
        return Response(
            content=synthesis.audio,
            media_type="audio/wav",
            headers=response_headers,
        )

    @app.get("/api/transcription/health", response_model=TranscriptionHealthResponse)
    async def transcription_health(response: Response) -> TranscriptionHealthResponse:
        response.headers["Cache-Control"] = "no-store"
        return TranscriptionHealthResponse(
            status="ready",
            provider="faster-whisper",
            model=resolved_transcription_provider.model_name,
            device=resolved_transcription_provider.device,
            compute_type=resolved_transcription_provider.compute_type,
            model_loaded=resolved_transcription_provider.model_loaded,
            message="音声はLocal Backend内で認識し、保存しません。",
        )

    @app.post("/api/transcription/prepare", response_model=TranscriptionHealthResponse)
    async def prepare_transcription(response: Response) -> TranscriptionHealthResponse:
        request_id = uuid4().hex
        started_at = perf_counter()
        try:
            await asyncio.to_thread(resolved_transcription_provider.prepare)
        except TranscriptionProviderError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": error.public_message, "request_id": request_id},
            ) from error
        logger.info(
            "transcription_prepared request_id=%s model=%s latency_ms=%s",
            request_id, resolved_transcription_provider.model_name, round((perf_counter() - started_at) * 1000),
        )
        return await transcription_health(response)

    @app.post("/api/transcription", response_model=TranscriptionResponse)
    async def transcription(response: Response, audio: Annotated[UploadFile, File()]) -> TranscriptionResponse:
        request_id = uuid4().hex
        started_at = perf_counter()
        media_type = (audio.content_type or "").split(";", 1)[0].strip().lower()
        if media_type not in ALLOWED_TRANSCRIPTION_MEDIA_TYPES:
            await audio.close()
            raise HTTPException(
                status_code=415,
                detail={
                    "code": "unsupported_audio_type",
                    "message": "この音声形式には対応していません。Browserの録音形式を確認してください。",
                    "request_id": request_id,
                },
            )

        try:
            audio_bytes = await audio.read(MAX_TRANSCRIPTION_BYTES + 1)
        finally:
            await audio.close()
        if not audio_bytes:
            raise HTTPException(
                status_code=422,
                detail={"code": "empty_audio", "message": "録音Dataが空です。", "request_id": request_id},
            )
        if len(audio_bytes) > MAX_TRANSCRIPTION_BYTES:
            raise HTTPException(
                status_code=413,
                detail={
                    "code": "audio_too_large",
                    "message": "録音Dataが大きすぎます。15秒以内で録音してください。",
                    "request_id": request_id,
                },
            )

        try:
            result = await asyncio.to_thread(
                resolved_transcription_provider.transcribe,
                audio_bytes,
                media_type,
                request_id,
            )
        except TranscriptionProviderError as error:
            latency_ms = round((perf_counter() - started_at) * 1000)
            logger.warning(
                "transcription_failed request_id=%s provider=%s model=%s code=%s latency_ms=%s bytes=%s",
                request_id,
                resolved_transcription_provider.name,
                resolved_transcription_provider.model_name,
                error.code,
                latency_ms,
                len(audio_bytes),
            )
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": error.public_message, "request_id": request_id},
            ) from error

        latency_ms = round((perf_counter() - started_at) * 1000)
        if result.model_load_ms is not None and result.inference_ms is not None:
            response.headers["Server-Timing"] = (
                f"stt_load;dur={result.model_load_ms}, stt_inference;dur={result.inference_ms}"
            )
        response.headers["Cache-Control"] = "no-store"
        logger.info(
            "transcription_completed request_id=%s provider=%s model=%s latency_ms=%s bytes=%s duration_seconds=%s",
            request_id,
            resolved_transcription_provider.name,
            resolved_transcription_provider.model_name,
            latency_ms,
            len(audio_bytes),
            result.audio_duration_seconds,
        )
        return TranscriptionResponse(
            text=result.text,
            language=result.language,
            language_probability=result.language_probability,
            audio_duration_seconds=result.audio_duration_seconds,
            request_id=request_id,
            latency_ms=latency_ms,
            model_load_ms=result.model_load_ms,
            inference_ms=result.inference_ms,
            runtime_device=result.runtime_device,
            runtime_compute_type=result.runtime_compute_type,
        )

    return app


def _memory_item(memory: PersistentMemory) -> PersistentMemoryItem:
    return PersistentMemoryItem(
        id=memory.id,
        content=memory.content,
        source=memory.source,
        created_at=memory.created_at,
        updated_at=memory.updated_at,
        use_count=memory.use_count,
        kind=memory.kind,
        facet=memory.facet,
        enabled=memory.enabled,
        revision=memory.revision,
        timeline=memory.timeline,
        lineage=memory.lineage,
        automatic_evidence=memory.automatic_evidence,
    )


def _context_diagnostics(
    prepared: _PreparedDialogue, result: ProviderReply, stage: StageDirection,
) -> AIContextDiagnostics:
    retrieval = prepared.retrieval
    selected = {memory.id for memory in prepared.context.relevant_memories}
    return AIContextDiagnostics(
        purpose=stage.scene if result.semantic is not None else prepared.context.purpose,
        effective_style=prepared.context.effective_style,
        input_chars=prepared.context.input_chars,
        input_tokens=result.usage.input_tokens if result.usage else None,
        output_tokens=result.usage.output_tokens if result.usage else None,
        memory_refs=[
            MemoryReference(id=hit.id, score=round(hit.score, 4), method=hit.reason)
            for hit in retrieval.hits if hit.id in selected
        ] if retrieval is not None else [],
        retrieved_memory_refs=[
            MemoryReference(id=hit.id, score=round(hit.score, 4), method=hit.reason)
            for hit in retrieval.hits
        ] if retrieval is not None else [],
        retrieval=retrieval.mode if retrieval is not None else "off",
        retrieval_fallback=retrieval.fallback if retrieval is not None else None,
        retrieval_selection=retrieval.selection if retrieval is not None else None,
        retrieval_planner_calls=prepared.recall.planner_calls if prepared.recall else 0,
        retrieval_planner_run=prepared.recall.planner_run if prepared.recall else None,
        retrieval_ms=prepared.retrieval_ms,
        preparation_ms=prepared.preparation_ms,
        tools=prepared.tools,
        model_run=result.model_run,
        retrieval_mode=retrieval.query_mode if retrieval is not None else "disabled",
        depth_route=prepared.depth.reason,
        depth_reserved_usd=prepared.depth.reserved_usd,
    )


def _ndjson(payload: dict[str, object]) -> bytes:
    return f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n".encode()


def _stream_error(code: str, message: str, request_id: str) -> bytes:
    return _ndjson(
        {
            "type": "error",
            "error": {
                "code": code,
                "message": message,
                "request_id": request_id,
            },
        }
    )


app = create_app()
