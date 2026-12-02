from __future__ import annotations

import asyncio
import io
import math
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic, perf_counter
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict

from app.character_profile import DEFAULT_CHARACTER_PROFILE, CharacterProfile
from app.config import Settings
from app.voice_settings import VoiceCatalog, VoiceOption, VoiceSettings, prepare_speech_text

SpeechProviderName = Literal["voicevox"]
SpeechViseme = Literal["a", "i", "u", "e", "o"]
MAX_VISEME_SEGMENTS = 240
MAX_PHRASE_BOUNDARIES = 64
DEFAULT_SPEAKER_WARMUP_COOLDOWN_SECONDS = 180


@dataclass(frozen=True, slots=True)
class SpeechHealth:
    available: bool
    engine_version: str | None
    message: str
    speaker_name: str | None = None
    style_name: str | None = None
    credit: str | None = None


@dataclass(frozen=True, slots=True)
class SpeechVisemeSegment:
    viseme: SpeechViseme
    start_ms: int
    duration_ms: int


@dataclass(frozen=True, slots=True)
class SpeechTiming:
    duration_ms: int
    phrase_boundaries_ms: tuple[int, ...]
    visemes: tuple[SpeechVisemeSegment, ...]


@dataclass(frozen=True, slots=True)
class SpeechSynthesisResult:
    audio: bytes
    timing: SpeechTiming | None
    metrics: SpeechSynthesisMetrics | None = None
    rate_percent: int | None = None


class SpeechRateAdjustment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    percent: Literal[92, 108]
    source: Literal["current", "approved"]


@dataclass(frozen=True, slots=True)
class SpeechSynthesisMetrics:
    warmup_wait_ms: float
    query_ms: float
    synthesis_ms: float
    timing_ms: float


class SpeechProviderError(RuntimeError):
    def __init__(self, status_code: int, code: str, public_message: str) -> None:
        super().__init__(public_message)
        self.status_code = status_code
        self.code = code
        self.public_message = public_message


class SpeechProvider(Protocol):
    name: SpeechProviderName
    speaker_id: int

    async def check_health(self) -> SpeechHealth: ...

    async def list_voices(self) -> VoiceCatalog: ...

    async def synthesize(
        self, text: str, request_id: str, voice: VoiceSettings | None = None,
        *, rate_adjustment: SpeechRateAdjustment | None = None,
    ) -> SpeechSynthesisResult: ...


class VoicevoxSpeechProvider:
    name: SpeechProviderName = "voicevox"

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        profile: CharacterProfile = DEFAULT_CHARACTER_PROFILE,
        *,
        prewarm_default: bool = False,
    ) -> None:
        self.speaker_id = settings.voicevox_speaker_id
        self._base_url = settings.voicevox_base_url
        self._timeout = settings.voicevox_timeout_seconds
        self._transport = transport
        self._voice_profile = profile.voice
        self._client: httpx.AsyncClient | None = None
        self._voices: list[VoiceOption] | None = None
        self._prewarm_default = prewarm_default
        self._warmup_task: asyncio.Task[None] | None = None
        self._last_warmup = -float("inf")

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[httpx.AsyncClient]:
        # The application owns this pool; a sentence must not rebuild it.
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
                trust_env=False,
            )
        yield self._client

    async def aclose(self) -> None:
        warmup, self._warmup_task = self._warmup_task, None
        if warmup is not None and not warmup.done():
            warmup.cancel()
            await asyncio.gather(warmup, return_exceptions=True)
        self._last_warmup = -float("inf")
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def check_health(self) -> SpeechHealth:
        speaker_name: str | None = None
        style_name: str | None = None
        try:
            async with self._connection() as client:
                response = await client.get("/version")
                response.raise_for_status()
                version = response.json()
                if not isinstance(version, str) or not version.strip():
                    raise ValueError("VOICEVOX returned an invalid version.")

                try:
                    speakers_response = await client.get("/speakers")
                    speakers_response.raise_for_status()
                    speaker_name, style_name = _find_speaker_details(
                        speakers_response.json(),
                        self.speaker_id,
                    )
                except (httpx.HTTPError, TypeError, ValueError):
                    pass
        except (httpx.HTTPError, ValueError):
            self._last_warmup = -float("inf")
            return SpeechHealth(
                available=False,
                engine_version=None,
                message="VOICEVOX Engineへ接続できません。起動状態と接続先を確認してください。",
            )

        if speaker_name:
            self._schedule_default_warmup()

        return SpeechHealth(
            available=True,
            engine_version=version,
            message="VOICEVOX Engineは利用可能です。",
            speaker_name=speaker_name,
            style_name=style_name,
            credit=f"VOICEVOX:{speaker_name}" if speaker_name else None,
        )

    def _schedule_default_warmup(self) -> None:
        if not self._prewarm_default or self._warmup_task and not self._warmup_task.done():
            return
        at = monotonic()
        if at - self._last_warmup < DEFAULT_SPEAKER_WARMUP_COOLDOWN_SECONDS:
            return
        self._last_warmup = at
        self._warmup_task = asyncio.create_task(self._initialize_default_speaker())

    async def _initialize_default_speaker(self) -> None:
        # Load the model, not an arbitrary conversation or even a sample WAV.
        # Older engines may not offer this optional endpoint.
        try:
            async with self._connection() as client:
                await client.post(
                    "/initialize_speaker", params={"speaker": self.speaker_id, "skip_reinit": "true"},
                    timeout=min(12., self._timeout),
                )
        except httpx.HTTPError:
            pass

    async def list_voices(self) -> VoiceCatalog:
        try:
            async with self._connection() as client:
                response = await client.get("/speakers")
                response.raise_for_status()
                payload = response.json()
            if not isinstance(payload, list):
                raise ValueError("Invalid voice catalog")
            voices: dict[int, VoiceOption] = {}
            for speaker in payload:
                if not isinstance(speaker, dict) or not isinstance(speaker.get("name"), str):
                    continue
                styles = speaker.get("styles")
                if not isinstance(styles, list):
                    continue
                for style in styles:
                    if not isinstance(style, dict) or style.get("type", "talk") != "talk":
                        continue
                    voice_id = style.get("id")
                    if type(voice_id) is not int or not 0 <= voice_id <= 100000:
                        continue
                    if not isinstance(style.get("name"), str):
                        continue
                    voices[voice_id] = VoiceOption(
                        id=voice_id, name=speaker["name"], style=style["name"], credit=f"VOICEVOX:{speaker['name']}",
                    )
            if not voices:
                raise ValueError("No installed speaking voices")
        except (httpx.HTTPError, ValueError, TypeError) as error:
            self._voices = None
            raise SpeechProviderError(
                503, "voice_catalog_unavailable", "声の一覧を取得できません。VOICEVOXを起動して再接続してください。",
            ) from error
        self._voices = list(voices.values())
        return VoiceCatalog(
            defaults=VoiceSettings(
                speaker_id=self.speaker_id, speed_scale=self._voice_profile.speed_scale,
                pitch_scale=self._voice_profile.pitch_scale, intonation_scale=self._voice_profile.intonation_scale,
            ),
            voices=self._voices,
        )

    async def synthesize(
        self, text: str, request_id: str, voice: VoiceSettings | None = None,
        *, rate_adjustment: SpeechRateAdjustment | None = None,
    ) -> SpeechSynthesisResult:
        if voice is not None:
            if self._voices is None:
                await self.list_voices()
            if not any(option.id == voice.speaker_id for option in self._voices or []):
                raise SpeechProviderError(
                    422, "unknown_voice", "選んだ声は利用できません。声の一覧を再接続してください。",
                )
        speaker_id = voice.speaker_id if voice else self.speaker_id
        profile_speed = self._voice_profile.speed_scale
        speed = voice.speed_scale if voice else profile_speed
        # An explicit speed slider wins over a persistent policy. A current-turn
        # request can adjust it temporarily; never mutate the profile or the slider.
        if rate_adjustment is not None and (
            rate_adjustment.source == "current" or math.isclose(speed, profile_speed, rel_tol=0, abs_tol=1e-6)
        ):
            speed = max(0.6, min(1.6, speed * rate_adjustment.percent / 100))
        warmup_wait_ms = 0.
        warmup = self._warmup_task
        if speaker_id == self.speaker_id and warmup is not None and not warmup.done():
            warmup_started = perf_counter()
            # A stopped utterance doesn't cancel a model load another request may need.
            await asyncio.shield(warmup)
            warmup_wait_ms = (perf_counter() - warmup_started) * 1000
        try:
            async with self._connection() as client:
                query_started = perf_counter()
                query_response = await client.post(
                    "/audio_query",
                    params={"text": prepare_speech_text(text), "speaker": speaker_id},
                    headers={"X-Client-Request-Id": request_id},
                )
                query_response.raise_for_status()
                audio_query = query_response.json()
                if not isinstance(audio_query, dict):
                    raise ValueError("VOICEVOX returned an invalid audio query.")
                audio_query["speedScale"] = speed
                audio_query["pitchScale"] = voice.pitch_scale if voice else self._voice_profile.pitch_scale
                audio_query["intonationScale"] = (
                    voice.intonation_scale if voice else self._voice_profile.intonation_scale
                )

                query_ms = (perf_counter() - query_started) * 1000
                synthesis_started = perf_counter()
                audio_response = await client.post(
                    "/synthesis",
                    params={"speaker": speaker_id},
                    json=audio_query,
                    headers={"Accept": "audio/wav", "X-Client-Request-Id": request_id},
                )
                audio_response.raise_for_status()
                synthesis_ms = (perf_counter() - synthesis_started) * 1000
        except httpx.TimeoutException as error:
            raise SpeechProviderError(
                504,
                "voicevox_timeout",
                "VOICEVOXの音声生成が時間内に完了しませんでした。",
            ) from error
        except httpx.ConnectError as error:
            raise SpeechProviderError(
                503,
                "voicevox_unreachable",
                "VOICEVOX Engineへ接続できません。起動してから再試行してください。",
            ) from error
        except httpx.HTTPStatusError as error:
            raise SpeechProviderError(
                502,
                "voicevox_error",
                "VOICEVOX Engineで音声を生成できませんでした。話者設定を確認してください。",
            ) from error
        except httpx.RequestError as error:
            raise SpeechProviderError(
                503,
                "voicevox_unreachable",
                "VOICEVOX Engineとの通信に失敗しました。",
            ) from error
        except (TypeError, ValueError) as error:
            raise SpeechProviderError(
                502,
                "invalid_voicevox_response",
                "VOICEVOX Engineから不正な応答が返りました。",
            ) from error

        audio = audio_response.content
        if len(audio) < 12 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
            raise SpeechProviderError(
                502,
                "invalid_voicevox_audio",
                "VOICEVOX Engineから有効なWAV音声が返りませんでした。",
            )
        timing_started = perf_counter()
        timing = build_voicevox_timing(audio_query, audio)
        return SpeechSynthesisResult(
            audio=audio, timing=timing,
            metrics=SpeechSynthesisMetrics(
                warmup_wait_ms, query_ms, synthesis_ms, (perf_counter() - timing_started) * 1000,
            ),
            rate_percent=round(speed * 100),
        )


def build_speech_provider(
    settings: Settings,
    profile: CharacterProfile = DEFAULT_CHARACTER_PROFILE,
) -> SpeechProvider:
    return VoicevoxSpeechProvider(settings, profile=profile, prewarm_default=True)


def speech_server_timing(metrics: SpeechSynthesisMetrics | None) -> str | None:
    if metrics is None:
        return None
    return (
        f"voice-warmup;dur={metrics.warmup_wait_ms:.1f}, voice-query;dur={metrics.query_ms:.1f}, "
        f"voice-synthesis;dur={metrics.synthesis_ms:.1f}, voice-timing;dur={metrics.timing_ms:.1f}"
    )


def _find_speaker_details(payload: object, speaker_id: int) -> tuple[str | None, str | None]:
    if not isinstance(payload, list):
        return None, None

    for speaker in payload:
        if not isinstance(speaker, dict):
            continue
        speaker_name = speaker.get("name")
        styles = speaker.get("styles")
        if not isinstance(speaker_name, str) or not isinstance(styles, list):
            continue
        for style in styles:
            if not isinstance(style, dict) or style.get("id") != speaker_id:
                continue
            style_name = style.get("name")
            return speaker_name, style_name if isinstance(style_name, str) else None
    return None, None


def build_voicevox_timing(audio_query: object, audio: bytes) -> SpeechTiming | None:
    """Convert VOICEVOX mora lengths into a bounded timeline scaled to the actual WAV."""

    duration_ms = _wav_duration_ms(audio)
    if duration_ms is None or not isinstance(audio_query, dict):
        return None

    phrases = audio_query.get("accent_phrases")
    if not isinstance(phrases, list):
        return SpeechTiming(duration_ms=duration_ms, phrase_boundaries_ms=(), visemes=())

    cursor_seconds = _non_negative_seconds(audio_query.get("prePhonemeLength"))
    raw_visemes: list[tuple[SpeechViseme, float, float]] = []
    raw_boundaries: list[float] = []
    for phrase_index, phrase in enumerate(phrases):
        if not isinstance(phrase, dict):
            continue
        moras = phrase.get("moras")
        if isinstance(moras, list):
            for mora in moras:
                if not isinstance(mora, dict):
                    continue
                segment_start = cursor_seconds
                cursor_seconds += _non_negative_seconds(mora.get("consonant_length"))
                cursor_seconds += _non_negative_seconds(mora.get("vowel_length"))
                viseme = _voicevox_vowel_to_viseme(mora.get("vowel"))
                if viseme and cursor_seconds > segment_start:
                    raw_visemes.append((viseme, segment_start, cursor_seconds))

        if phrase_index < len(phrases) - 1:
            raw_boundaries.append(cursor_seconds)
        pause_mora = phrase.get("pause_mora")
        if isinstance(pause_mora, dict):
            cursor_seconds += _non_negative_seconds(pause_mora.get("consonant_length"))
            cursor_seconds += _non_negative_seconds(pause_mora.get("vowel_length"))

    cursor_seconds += _non_negative_seconds(audio_query.get("postPhonemeLength"))
    if cursor_seconds <= 0:
        return SpeechTiming(duration_ms=duration_ms, phrase_boundaries_ms=(), visemes=())

    scale = duration_ms / (cursor_seconds * 1000)
    return SpeechTiming(
        duration_ms=duration_ms,
        phrase_boundaries_ms=_scaled_boundaries(raw_boundaries, scale, duration_ms),
        visemes=_scaled_visemes(raw_visemes, scale, duration_ms),
    )


def speech_timing_headers(timing: SpeechTiming | None) -> dict[str, str]:
    if timing is None:
        return {}
    headers = {
        "X-Speech-Timing-Version": "1",
        "X-Speech-Duration-Ms": str(timing.duration_ms),
    }
    if timing.phrase_boundaries_ms:
        headers["X-Speech-Phrase-Boundaries"] = ",".join(map(str, timing.phrase_boundaries_ms))
    if timing.visemes:
        headers["X-Speech-Visemes"] = ",".join(
            f"{segment.viseme}:{segment.start_ms}:{segment.duration_ms}" for segment in timing.visemes
        )
    return headers


def _wav_duration_ms(audio: bytes) -> int | None:
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav_file:
            frame_rate = wav_file.getframerate()
            if frame_rate <= 0:
                return None
            return max(1, round(wav_file.getnframes() / frame_rate * 1000))
    except (EOFError, wave.Error):
        return None


def _non_negative_seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    result = float(value)
    return result if math.isfinite(result) and result >= 0 else 0


def _voicevox_vowel_to_viseme(value: object) -> SpeechViseme | None:
    if not isinstance(value, str):
        return None
    normalized = value.casefold()
    if normalized == "a":
        return "a"
    if normalized == "i":
        return "i"
    if normalized == "u":
        return "u"
    if normalized == "e":
        return "e"
    if normalized == "o":
        return "o"
    return None


def _scaled_boundaries(values: list[float], scale: float, duration_ms: int) -> tuple[int, ...]:
    result: list[int] = []
    for value in values:
        boundary = round(value * 1000 * scale)
        if boundary < 150 or boundary > duration_ms - 150:
            continue
        if result and boundary - result[-1] < 80:
            continue
        result.append(boundary)
        if len(result) == MAX_PHRASE_BOUNDARIES:
            break
    return tuple(result)


def _scaled_visemes(
    values: list[tuple[SpeechViseme, float, float]],
    scale: float,
    duration_ms: int,
) -> tuple[SpeechVisemeSegment, ...]:
    segments: list[SpeechVisemeSegment] = []
    for viseme, raw_start, raw_end in values:
        start_ms = max(0, min(duration_ms - 1, round(raw_start * 1000 * scale)))
        end_ms = max(start_ms + 1, min(duration_ms, round(raw_end * 1000 * scale)))
        if segments and segments[-1].viseme == viseme and start_ms - (
            segments[-1].start_ms + segments[-1].duration_ms
        ) <= 30:
            previous = segments[-1]
            segments[-1] = SpeechVisemeSegment(
                viseme=viseme,
                start_ms=previous.start_ms,
                duration_ms=end_ms - previous.start_ms,
            )
        else:
            segments.append(SpeechVisemeSegment(viseme=viseme, start_ms=start_ms, duration_ms=end_ms - start_ms))
        if len(segments) > MAX_VISEME_SEGMENTS:
            return ()
    return tuple(segments)
