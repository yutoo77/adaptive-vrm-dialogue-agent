from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from threading import Lock
from time import perf_counter
from typing import Protocol

from av.error import FFmpegError
from faster_whisper import WhisperModel
from faster_whisper.transcribe import TranscriptionInfo
from huggingface_hub.errors import LocalEntryNotFoundError

from app.config import Settings


@dataclass(frozen=True, slots=True)
class TranscriptionResult:
    text: str
    language: str
    language_probability: float
    audio_duration_seconds: float
    model_load_ms: int | None = None
    inference_ms: int | None = None
    runtime_device: str | None = None
    runtime_compute_type: str | None = None


class TranscriptionProviderError(RuntimeError):
    def __init__(self, status_code: int, code: str, public_message: str) -> None:
        super().__init__(public_message)
        self.status_code = status_code
        self.code = code
        self.public_message = public_message


def decode_japanese(model: WhisperModel, audio: bytes, beam_size: int) -> tuple[str, TranscriptionInfo]:
    segments, info = model.transcribe(
        BytesIO(audio),
        language="ja",
        task="transcribe",
        beam_size=beam_size,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    return "".join(segment.text for segment in segments).strip(), info


def model_runtime(model: WhisperModel) -> tuple[str | None, str | None]:
    engine = getattr(model, "model", None)
    device = getattr(engine, "device", None)
    compute = getattr(engine, "compute_type", None)
    return (
        device if device in ("cpu", "cuda") else None,
        compute if compute in ("int8", "int8_float16", "int8_float32", "float16", "float32") else None,
    )


def transcription_failure(
    error: Exception, *, device: str, phase: str, local_files_only: bool = False,
) -> TranscriptionProviderError:
    if phase == "decode" and isinstance(error, (FFmpegError, IndexError)):
        return TranscriptionProviderError(
            422, "invalid_audio", "録音データを音声として読み取れませんでした。もう一度録音してください。",
        )
    if device == "cuda" and isinstance(error, (RuntimeError, OSError, ValueError)):
        message = str(error).casefold()
        if any(marker in message for marker in (
            "out of memory", "cuda_error_out_of_memory", "cublas_status_alloc_failed",
        )):
            return TranscriptionProviderError(
                503, "transcription_cuda_memory",
                "GPUの空きメモリが足りません。負荷を減らすかCPU設定で起動してください。",
            )
        if (any(name in message for name in ("cublas", "cudart", "cudnn", "cufft", "nvrtc"))
                and any(marker in message for marker in (
                    "not found", "cannot be loaded", "cannot load", "could not", "unable to load", "not located",
                    "specified module could not be found", "failed to load",
                ))):
            return TranscriptionProviderError(
                503, "transcription_cuda_library_missing",
                "GPU音声認識の実行用ライブラリが見つかりません。起動環境のCUDAライブラリを確認してください。",
            )
        if any(marker in message for marker in ("cuda", "gpu", "driver", "int8_float16", "float16")):
            return TranscriptionProviderError(
                503, "transcription_cuda_unavailable",
                "設定したGPU音声認識を利用できません。GPUと計算方式を確認するか、CPU設定で起動してください。",
            )
    if phase == "load" and isinstance(error, LocalEntryNotFoundError):
        return TranscriptionProviderError(
            503, "transcription_model_not_cached",
            "取得済みの音声認識モデルが見つかりません。モデルの準備手順を確認してください。",
        )
    if phase == "load" and local_files_only:
        return TranscriptionProviderError(
            503, "transcription_model_not_cached",
            "取得済みの音声認識モデルを読み込めません。モデルの準備手順と設定を確認してください。",
        )
    if phase == "load":
        return TranscriptionProviderError(
            503, "transcription_model_unavailable",
            "音声認識モデルを準備できませんでした。モデルの準備手順と設定を確認してください。",
        )
    return TranscriptionProviderError(
        503, "transcription_engine_failed",
        "音声認識を完了できませんでした。少し待って再試行するか、文字で入力してください。",
    )


class TranscriptionProvider(Protocol):
    name: str
    model_name: str
    device: str
    compute_type: str

    @property
    def model_loaded(self) -> bool: ...

    def transcribe(self, audio: bytes, media_type: str, request_id: str) -> TranscriptionResult: ...

    def prepare(self) -> None: ...


class FasterWhisperTranscriptionProvider:
    name = "faster-whisper"

    def __init__(self, settings: Settings) -> None:
        self.model_name = settings.transcription_model
        self._model_dir = settings.transcription_model_dir
        self.device = settings.transcription_device
        self.compute_type = settings.transcription_compute_type
        self.beam_size = settings.transcription_beam_size
        self._model: WhisperModel | None = None
        self._model_lock = Lock()
        self._inference_lock = Lock()

    @property
    def model_loaded(self) -> bool:
        return self._model is not None

    def transcribe(self, audio: bytes, media_type: str, request_id: str) -> TranscriptionResult:
        del media_type, request_id
        self._claim_capacity()
        # The worker owns capacity until it actually finishes, even if HTTP is cancelled.
        try:
            was_loaded = self.model_loaded
            load_started = perf_counter()
            model = self._get_model()
            model_load_ms = 0 if was_loaded else round((perf_counter() - load_started) * 1000)
            inference_started = perf_counter()
            try:
                text, info = decode_japanese(model, audio, self.beam_size)
            except Exception as error:
                raise transcription_failure(error, device=self.device, phase="decode") from error
            inference_ms = round((perf_counter() - inference_started) * 1000)
            runtime_device, runtime_compute_type = model_runtime(model)
        finally:
            self._inference_lock.release()

        if not text:
            raise TranscriptionProviderError(
                422,
                "no_speech",
                "音声を認識できませんでした。マイクへ近づいて、もう一度話してください。",
            )

        return TranscriptionResult(
            text=text[:1000],
            language=info.language,
            language_probability=float(info.language_probability),
            audio_duration_seconds=round(float(info.duration), 3),
            model_load_ms=model_load_ms,
            inference_ms=inference_ms,
            runtime_device=runtime_device,
            runtime_compute_type=runtime_compute_type,
        )

    def prepare(self) -> None:
        if self.model_loaded:
            return
        self._claim_capacity()
        try:
            self._get_model(local_files_only=True)
        finally:
            self._inference_lock.release()

    def _claim_capacity(self) -> None:
        if not self._inference_lock.acquire(blocking=False):
            raise TranscriptionProviderError(
                429,
                "transcription_busy",
                "前の音声をまだ処理しています。少し待ってから、もう一度録音してください。",
            )

    def _get_model(self, *, local_files_only: bool = False) -> WhisperModel:
        if self._model is not None:
            return self._model
        with self._model_lock:
            if self._model is None:
                use_cache = local_files_only or self._model_dir is not None
                try:
                    model = WhisperModel(
                        self._model_dir or self.model_name,
                        device=self.device,
                        compute_type=self.compute_type,
                        local_files_only=use_cache,
                    )
                except Exception as error:
                    raise transcription_failure(
                        error, device=self.device, phase="load", local_files_only=use_cache,
                    ) from error
                if self.device == "cuda" and model_runtime(model) != ("cuda", self.compute_type):
                    raise TranscriptionProviderError(
                        503, "transcription_cuda_unavailable",
                        "設定どおりのGPU音声認識を確認できません。デバイスと計算方式を確認してください。",
                    )
                self._model = model
        return self._model


def build_transcription_provider(settings: Settings) -> TranscriptionProvider:
    return FasterWhisperTranscriptionProvider(settings)
