export type SpeechTransferPhase = "response_headers" | "audio_received" | "wav_validated";

export type SpeechPipelinePhase = SpeechTransferPhase |
  "first_text" | "segment_ready" | "stage_cue_received" | "stage_cue_bound" |
  "synthesis_started" | "synthesis_ready" |
  "media_created" | "media_ready" | "lip_sync_ready" |
  "cadence_wait_started" | "cadence_wait_completed" |
  "play_requested" | "play_started" | "play_completed" | "failed" | "stopped";

/** Local streaming diagnostics only: no reply text, audio, account, or server identifiers. */
export interface SpeechPipelineTiming {
  readonly operationId: number;
  readonly segmentIndex: number | null;
  readonly phase: SpeechPipelinePhase;
  /** Elapsed time from the streaming speech operation's start, not device audio onset. */
  readonly atMs: number;
  /** From the preceding media ended event to this browser's play() resolution. */
  readonly gapMs?: number;
  /** The local media tempo, reported only when a clip actually starts. */
  readonly playbackRate?: number;
  /** VOICEVOX's applied input setting from the returned WAV response. */
  readonly synthesisRatePercent?: number;
  /** Intentional scheduler delay only; excludes time already spent preparing the next segment. */
  readonly cadenceWaitMs?: number;
}
