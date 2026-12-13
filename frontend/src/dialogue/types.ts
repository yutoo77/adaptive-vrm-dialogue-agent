import type { GazeBehavior, PerformanceEmotion, PerformancePlan } from "../types/character";
import type { SpeechRateAdjustment } from "../speech/types";
import type { AdaptivePolicy, SpeechStageCue, StageDirection } from "./AdaptiveStage";

export type DialogueProviderName = "mock" | "ollama" | "openai";
export type DialogueRole = "user" | "assistant";
export const RESPONSE_STYLES = ["concise", "balanced", "detailed", "beginner"] as const;
export type ResponseStyle = (typeof RESPONSE_STYLES)[number];
export const MEMORY_KINDS = ["semantic", "episodic"] as const;
export const MEMORY_FACETS = ["general", "preference", "goal", "project", "detail"] as const;
export const DIALOGUE_PURPOSES = ["general", "learning", "consultation", "casual", "development"] as const;
export type MemoryKind = (typeof MEMORY_KINDS)[number];
export type MemoryFacet = (typeof MEMORY_FACETS)[number];
export type DialoguePurpose = (typeof DIALOGUE_PURPOSES)[number];

export type LearningPurpose = "memory" | "adaptation" | "shared_experience_dialogue";
export interface LearningConsent {
  readonly allowed: boolean;
  readonly available: boolean;
  readonly revision: string;
}
export interface LearningConsents {
  readonly memory: LearningConsent;
  readonly adaptation: LearningConsent;
  readonly shared_experience_dialogue?: LearningConsent;
}
export interface LearningConsentUpdate {
  readonly purpose: LearningPurpose;
  readonly allowed: boolean;
  readonly expected_revision: string;
}

export interface DialogueOptions {
  readonly expected_provider?: DialogueProviderName;
  readonly use_persistent_memory?: boolean;
  readonly suggest_memory?: boolean;
  readonly adaptive_context?: boolean;
  readonly auto_learn_memory?: boolean;
  readonly auto_memory_external?: boolean;
  readonly memory_consent_revision?: string;
  readonly auto_learn_adaptation?: boolean;
  readonly auto_adaptation_external?: boolean;
  readonly adaptation_consent_revision?: string;
  readonly auto_learn_behavior?: boolean;
  readonly shared_learning_target?: string;
  readonly shared_learning_focus?: "left" | "center" | "right";
  readonly shared_learning_visual?: LocalSharedVisual;
  readonly shared_learning_quarantined?: true;
  readonly shared_memory_owner_text_external?: true;
  readonly learning_tools?: boolean;
  readonly visual_context?: TurnVisualContext;
  readonly unavailable_visual_reference?: true;
  readonly reflect_after_turn?: boolean;
  readonly experience_reflection?: boolean;
  readonly timed_stage_cues?: boolean;
  readonly stage_policy_stream?: boolean;
  readonly speech_cadence?: boolean;
  readonly speech_rate_adaptation?: boolean;
  readonly deep_reasoning?: boolean;
  readonly proactive?: {
    readonly enabled: boolean;
    readonly local_minute: number;
    readonly quiet_start: number;
    readonly quiet_end: number;
    readonly paused: boolean;
    readonly speak?: boolean;
    readonly model_planning?: boolean;
    readonly everyday?: boolean;
    readonly quiet_gap?: true;
    readonly use_memory?: boolean;
  };
}

export interface GroundedProactiveOffer {
  readonly action: "suggest";
  readonly reason: "related_goal";
  readonly memory_id: string;
  readonly revision: number;
  readonly label: string;
  readonly speech_offer?: string;
  readonly display_offer?: string;
  readonly intent?: "continue_topic" | "check_in" | "plan_next_step";
  readonly preview?: string;
  readonly presentation?: "prepared" | "visible" | "deferred";
  readonly verify_display?: true;
}

export interface EverydayProactiveOffer {
  readonly action: "suggest";
  readonly reason: "everyday";
  readonly label: "ひとこと";
  readonly preview?: string;
  readonly speech_offer?: string;
  readonly display_offer?: string;
  readonly intent?: never;
  readonly presentation: "visible";
  readonly verify_display?: true;
}

export type ProactiveOffer = GroundedProactiveOffer | EverydayProactiveOffer;

export type ProactiveUpdate = ProactiveOffer | {
  readonly action: "pending";
  readonly reason: "model_pending";
  readonly plan_offer: string;
  readonly quiet_gap?: true;
  readonly retry_after_ms?: number;
} | {
  readonly action: "pending";
  readonly reason: "model_later";
  readonly plan_offer: string;
  readonly retry_after_ms: number;
};

export interface MemoryTimeline {
  readonly horizon: "stable" | "ongoing" | "episode" | "temporary";
  readonly occurred_at: string | null;
  readonly expires_at: string | null;
  readonly topic: string | null;
  readonly scope: string | null;
  readonly attribute?: string | null;
  readonly valid_from?: string | null;
  readonly valid_until?: string | null;
}

export interface SharedDecisionDraft {
  readonly topic: string;
  readonly choice: string;
  readonly reason: string;
}

export interface VisualObservation {
  readonly description: string;
  readonly visibility: "visible" | "unclear";
  readonly objects?: readonly ObservedObject[];
  readonly details?: readonly VisualDetail[];
}

export interface VisualDetail {
  readonly kind: "layout" | "text" | "relationship";
  readonly region: ObservedObject["position"];
  readonly detail: string;
}

export interface ObservedObject {
  readonly label: string;
  readonly color: string | null;
  readonly position: "left" | "center" | "right" | "unknown";
}

export interface LocalSharedVisual {
  readonly observation_id: string;
  readonly observation_source: "local" | "external";
  readonly receipt: string;
  readonly objects: readonly ObservedObject[];
  readonly selected_index?: number;
}

export interface TurnVisualContext {
  readonly observation: VisualObservation;
  readonly allow_openai_description: boolean;
  readonly question_focus?: "color";
  readonly target_id?: string;
  readonly focus_index?: number;
  readonly follow_up?: boolean;
}

export interface MemoryWriteOptions {
  readonly kind?: MemoryKind;
  readonly facet?: MemoryFacet;
  readonly enabled?: boolean;
  readonly expected_revision?: number;
}

export interface MemoryCandidate {
  readonly content: string;
  readonly kind: MemoryKind;
  readonly facet: MemoryFacet;
  readonly duplicate: boolean;
  readonly conflicts: readonly {
    readonly id: string;
    readonly content: string;
    readonly revision: number;
  }[];
}

interface ContextMemoryReference {
  readonly id: string;
  readonly score: number;
  readonly method: string;
}

export interface AIContextTrace {
  readonly purpose: DialoguePurpose;
  readonly effective_style: ResponseStyle;
  readonly memory_refs: readonly ContextMemoryReference[];
  readonly retrieved_memory_refs?: readonly ContextMemoryReference[];
  readonly retrieval_selection?: "selected" | "no_candidate" | "missing_evidence" | "general_question" | "ambiguous" | null;
  readonly retrieval_planner_calls?: number;
  readonly retrieval: "off" | "lexical" | "hybrid";
  readonly tools: { readonly status: string; readonly calls: number };
  readonly input_chars: number;
  readonly retrieval_mode?: string;
  readonly depth_route?: string;
  readonly depth_reserved_usd?: number | null;
  readonly model_run?: {
    readonly model: string;
    readonly calls: number;
    readonly elapsed_ms: number;
    readonly input_tokens: number | null;
    readonly output_tokens: number | null;
    readonly estimated_usd: number | null;
  } | null;
}

export interface CharacterVoiceProfile {
  readonly provider: "voicevox";
  readonly speaker_id: number;
  readonly speed_scale: number;
  readonly pitch_scale: number;
  readonly intonation_scale: number;
}

export interface CharacterPerformanceProfile {
  readonly maximum_intensity: number;
  readonly cue_intensity_scale: number;
  readonly default_voice_style: "neutral" | "warm" | "bright" | "gentle" | "serious";
}

export interface CharacterProfile {
  readonly id: string;
  readonly version: string;
  readonly display_name: string;
  readonly short_name: string;
  readonly tagline: string;
  readonly self_reference: string;
  readonly user_reference: string;
  readonly speech_principles: readonly string[];
  readonly values: readonly string[];
  readonly avoided_expressions: readonly string[];
  readonly theme_colors: readonly [string, string, string];
  readonly voice: CharacterVoiceProfile;
  readonly performance: CharacterPerformanceProfile;
}

export interface DialogueTiming {
  readonly total_ms: number;
  readonly idle_ms: number;
}

export interface DialogueHealth {
  readonly status: "ready" | "configuration_error";
  readonly provider: DialogueProviderName;
  readonly model: string;
  readonly deep_model_configured?: boolean;
  readonly proactive_model_configured?: boolean;
  readonly semantic_memory_configured?: boolean;
  readonly semantic_adaptation_configured?: boolean;
  readonly visual_decision_learning_configured?: boolean;
  readonly dialogue_timing?: DialogueTiming;
  readonly api_key_configured: boolean;
  readonly message: string;
  readonly session_memory_enabled: boolean;
  readonly session_memory_max_turns: number;
  readonly session_summary_enabled: boolean;
  readonly emotional_continuity_enabled: boolean;
  readonly emotional_continuity_max_carry_turns: number;
  readonly persistent_memory_enabled: boolean;
  readonly persistent_memory_count: number;
  readonly character: CharacterProfile;
}

export interface EmotionalContinuity {
  readonly emotion: PerformanceEmotion;
  readonly intensity: number;
  readonly turn_index: number;
  readonly turns_held: number;
  readonly carried_from_previous: boolean;
  readonly gaze_behavior: GazeBehavior;
  readonly motion_scale: number;
  readonly gesture_budget: number;
}

export interface PersistentMemoryItem {
  readonly id: string;
  readonly content: string;
  readonly source: "manual" | "explicit";
  readonly created_at: string;
  readonly updated_at: string;
  readonly use_count: number;
  readonly kind?: MemoryKind;
  readonly facet?: MemoryFacet;
  readonly enabled?: boolean;
  readonly revision?: number;
  readonly timeline?: MemoryTimeline;
  readonly lineage?: readonly { readonly id: string; readonly revision: number; readonly content_hash: string }[];
  readonly automatic_evidence?: {
    readonly origin: string;
    readonly signals: readonly { readonly quote: string; readonly recorded_at: string }[];
  } | null;
}

export interface PersistentMemoryListResponse {
  readonly items: readonly PersistentMemoryItem[];
  readonly total: number;
}

export interface PersistentMemoryMutationResponse {
  readonly item: PersistentMemoryItem;
  readonly created: boolean;
}

export interface PersistentMemoryDeleteResponse {
  readonly id: string;
  readonly deleted: boolean;
}

export interface PersistentMemoryClearResponse {
  readonly deleted_count: number;
}

export interface DialogueResponse {
  readonly reply: string;
  readonly response_style: ResponseStyle;
  readonly performance: PerformancePlan;
  readonly continuity: EmotionalContinuity;
  readonly provider: DialogueProviderName;
  readonly model: string;
  readonly request_id: string;
  readonly latency_ms: number;
  readonly first_text_ms: number;
  readonly text_complete_ms: number;
  readonly session_id: string;
  readonly memory_turns: number;
  readonly memory_max_turns: number;
  readonly session_summary_available: boolean;
  readonly relevant_memory_count: number;
  readonly saved_memory: PersistentMemoryItem | null;
  readonly learning_notice?: string | null;
  readonly memory_candidate?: MemoryCandidate | null;
  readonly ai_context?: AIContextTrace | null;
  readonly stage_direction?: StageDirection | null;
  readonly reflection_ready?: boolean;
  readonly experience_ready?: boolean;
  readonly proactive?: ProactiveUpdate | null;
}

export interface DialogueStreamStartEvent {
  readonly type: "start";
  readonly request_id: string;
  readonly provider: DialogueProviderName;
  readonly model: string;
}

export interface DialogueStreamTextDeltaEvent {
  readonly type: "text_delta";
  readonly delta: string;
  readonly elapsed_ms: number;
}

export interface DialogueStreamCompleteEvent {
  readonly type: "complete";
  readonly response: DialogueResponse;
}

export type DialogueStreamEvent =
  | DialogueStreamStartEvent
  | DialogueStreamTextDeltaEvent
  | { readonly type: "turn_pacing"; readonly gap_ms: number; readonly rateAdjustment?: SpeechRateAdjustment }
  | { readonly type: "turn_stage_policy"; readonly policy: AdaptivePolicy }
  | SpeechStageCue
  | DialogueStreamCompleteEvent;

export interface SessionResetResponse {
  readonly session_id: string;
  readonly cleared_turns: number;
  readonly cleared_emotional_state: boolean;
}

export interface DialogueCancellationResponse {
  readonly session_id: string;
  readonly cancelled: boolean;
}

export function isResponseStyle(value: unknown): value is ResponseStyle {
  return RESPONSE_STYLES.some((style) => style === value);
}
