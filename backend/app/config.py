from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlparse

from app.character_profile import DEFAULT_CHARACTER_PROFILE

ProviderName = Literal["mock", "ollama", "openai"]
LOCAL_DIALOGUE_MODELS = frozenset({"qwen3.5:0.8b", "qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b"})
TranscriptionDevice = Literal["cpu", "cuda"]
PROACTIVE_DAILY_CALLS = (64, 1, 256)
PROACTIVE_DAILY_USD = (4.0, 0.05, 20.0)
PROACTIVE_MIN_INTERVAL_SECONDS = (90, 30, 900)


class ConfigurationError(ValueError):
    """Raised when an environment setting cannot be used safely."""


def _read_number(name: str, default: str, minimum: float, maximum: float) -> float:
    raw_value = os.getenv(name, default).strip()
    try:
        value = float(raw_value)
    except ValueError as error:
        raise ConfigurationError(f"{name} must be a number.") from error
    if not minimum <= value <= maximum:
        raise ConfigurationError(f"{name} must be between {minimum} and {maximum}.")
    return value


def _read_integer(name: str, bounds: tuple[int, int, int]) -> int:
    default, minimum, maximum = bounds
    value = _read_number(name, str(default), minimum, maximum)
    if not value.is_integer():
        raise ConfigurationError(f"{name} must be a whole number.")
    return int(value)


def _read_transcription_model_dir() -> str | None:
    value = os.getenv("TRANSCRIPTION_MODEL_DIR", "").strip()
    if not value:
        return None
    path = Path(value)
    try:
        complete = (
            path.is_absolute() and not value.startswith(("\\\\", "//"))
            and all((path / name).is_file() for name in ("model.bin", "config.json", "tokenizer.json"))
        )
    except OSError:
        complete = False
    if not complete:
        raise ConfigurationError("TRANSCRIPTION_MODEL_DIR requires an absolute local CTranslate2 model directory.")
    return str(path)


def _read_local_http_url(name: str, default: str) -> str:
    raw_value = os.getenv(name, default).strip().rstrip("/")
    parsed = urlparse(raw_value)
    try:
        _ = parsed.port
    except ValueError as error:
        raise ConfigurationError(f"{name} must contain a valid port.") from error
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ConfigurationError(f"{name} must be a local HTTP URL.")
    if parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ConfigurationError(
            f"{name} must not contain credentials, a path, a query, or a fragment."
        )
    return raw_value


def _flag(name: str) -> bool:
    raw = os.getenv(name, "0").strip()
    if raw not in {"0", "1"}:
        raise ConfigurationError(f"{name} must be 0 or 1.")
    return raw == "1"


PersonalCredentialState = Literal[
    "disabled", "key_missing", "project_key_required", "scope_missing", "scope_invalid", "configured",
]


def _personal_openai_scope() -> tuple[PersonalCredentialState, str | None, str | None, str | None]:
    if not _flag("ADAPTIVE_OPENAI_PERSONAL"):
        return "disabled", None, None, None
    key = os.getenv("ADAPTIVE_PERSONAL_OPENAI_API_KEY", "").strip()
    org = os.getenv("ADAPTIVE_PERSONAL_OPENAI_ORG_ID", "").strip()
    project = os.getenv("ADAPTIVE_PERSONAL_OPENAI_PROJECT_ID", "").strip()
    if not key:
        return "key_missing", None, None, None
    if not re.fullmatch(r"sk-proj-[A-Za-z0-9_-]{12,512}", key):
        return "project_key_required", None, None, None
    if not org or not project:
        return "scope_missing", None, None, None
    if not personal_scope_is_valid(org, project):
        return "scope_invalid", None, None, None
    return "configured", key, org, project


def personal_scope_is_valid(organization_id: str, project_id: str) -> bool:
    return bool(re.fullmatch(r"org-[A-Za-z0-9]{4,96}", organization_id)
                and re.fullmatch(r"proj_[A-Za-z0-9]{4,96}", project_id))


def personal_openai_key() -> str | None:
    return _personal_openai_scope()[1]


@dataclass(frozen=True, slots=True)
class Settings:
    provider: ProviderName = "mock"
    openai_api_key: str | None = field(default=None, repr=False)
    openai_organization_id: str | None = field(default=None, repr=False)
    openai_project_id: str | None = field(default=None, repr=False)
    openai_credential_state: PersonalCredentialState = "disabled"
    openai_model: str = "gpt-6.2-sol"
    ollama_dialogue_model: str = "qwen3.5:2b"
    ollama_dialogue_base_url: str = "http://127.0.0.1:11434"
    ollama_dialogue_timeout_seconds: float | None = None
    request_timeout_seconds: float = 30.0
    max_output_tokens: int = 240
    openai_max_retries: int = 1
    openai_semantic_direction: bool = True
    openai_dialogue_effort: Literal["none", "low", "medium", "high"] | None = None
    openai_tool_model: str = "gpt-6-luna"
    semantic_dialogue_max_output_tokens: int = 720
    openai_deep_model: str | None = None
    openai_deep_daily_calls: int = 2
    openai_deep_daily_usd: float = 1.00
    experience_consolidation_model: str | None = None
    proactive_openai_model: str | None = None
    proactive_daily_calls: int = PROACTIVE_DAILY_CALLS[0]
    proactive_daily_usd: float = PROACTIVE_DAILY_USD[0]
    proactive_min_interval_seconds: int = PROACTIVE_MIN_INTERVAL_SECONDS[0]
    memory_embedding_model: str | None = None
    memory_embedding_dimensions: int = 768
    memory_embedding_base_url: str = "http://127.0.0.1:11434"
    memory_embedding_timeout_seconds: float = 4.0
    memory_db_path: str | None = None
    vision_model: str | None = None
    vision_base_url: str = "http://127.0.0.1:11434"
    vision_timeout_seconds: float = 30.0
    openai_vision_enabled: bool = False
    reflection_model: str | None = None
    reflection_base_url: str = "http://127.0.0.1:11434"
    reflection_timeout_seconds: float = 24.0
    experience_reflection_model: str | None = None
    experience_reflection_effort: Literal["none", "low", "medium", "high"] | None = None
    experience_reflection_rebuild_model: str | None = None
    experience_reflection_rebuild_effort: Literal["none", "low", "medium", "high"] | None = None
    experience_reflection_verify_model: str | None = None
    experience_reflection_verify_effort: Literal["none", "low", "medium", "high"] | None = None
    experience_reflection_timeout_seconds: float = 75.0
    experience_reflection_daily_calls: int = 96
    experience_reflection_daily_usd: float = 15.0
    experience_reflection_min_interval_seconds: float = 4.0
    semantic_memory_cooldown_seconds: float = 12.0
    voicevox_base_url: str = "http://127.0.0.1:50021"
    voicevox_speaker_id: int = DEFAULT_CHARACTER_PROFILE.voice.speaker_id
    voicevox_timeout_seconds: float = 30.0
    transcription_model: str = "small"
    transcription_model_dir: str | None = field(default=None, repr=False)
    transcription_device: TranscriptionDevice = "cpu"
    transcription_compute_type: str = "int8"
    transcription_beam_size: int = 5

    @property
    def api_key_configured(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def ollama_dialogue_limit(self) -> float:
        """Absolute local provider deadline, including model availability/load."""
        local_timeout = self.ollama_dialogue_timeout_seconds
        return (
            max(6.0, min(self.request_timeout_seconds, 28.0))
            if local_timeout is None else max(6.0, min(local_timeout, 60.0))
        )

    @classmethod
    def from_env(cls) -> Settings:
        raw_provider = os.getenv("DIALOGUE_PROVIDER", "mock").strip().lower()
        if raw_provider not in {"mock", "ollama", "openai"}:
            raise ConfigurationError("DIALOGUE_PROVIDER must be 'mock', 'ollama', or 'openai'.")

        model = os.getenv("OPENAI_MODEL", "gpt-6.2-sol").strip()
        if not model:
            raise ConfigurationError("OPENAI_MODEL must not be empty.")
        local_model = os.getenv("OLLAMA_DIALOGUE_MODEL", "qwen3.5:2b").strip()
        if raw_provider == "ollama" and local_model not in LOCAL_DIALOGUE_MODELS:
            raise ConfigurationError("OLLAMA_DIALOGUE_MODEL must be one of the supported local Qwen3.5 tags.")

        timeout = _read_number("DIALOGUE_TIMEOUT_SECONDS", "30", 1, 120)
        max_output_tokens = int(_read_number("DIALOGUE_MAX_OUTPUT_TOKENS", "240", 32, 2000))
        voicevox_base_url = _read_local_http_url(
            "VOICEVOX_BASE_URL",
            "http://127.0.0.1:50021",
        )
        voicevox_speaker_id = int(
            _read_number(
                "VOICEVOX_SPEAKER_ID",
                str(DEFAULT_CHARACTER_PROFILE.voice.speaker_id),
                0,
                100000,
            )
        )
        voicevox_timeout = _read_number("VOICEVOX_TIMEOUT_SECONDS", "30", 1, 120)
        transcription_model = os.getenv("TRANSCRIPTION_MODEL", "small").strip()
        if transcription_model not in {"tiny", "base", "small", "medium", "large-v3", "turbo"}:
            raise ConfigurationError("TRANSCRIPTION_MODEL is not supported.")
        raw_transcription_device = os.getenv("TRANSCRIPTION_DEVICE", "cpu").strip().lower()
        if raw_transcription_device not in {"cpu", "cuda"}:
            raise ConfigurationError("TRANSCRIPTION_DEVICE must be either 'cpu' or 'cuda'.")
        transcription_compute_type = os.getenv(
            "TRANSCRIPTION_COMPUTE_TYPE", "int8_float16" if raw_transcription_device == "cuda" else "int8",
        ).strip().lower()
        allowed_compute = {"int8_float16", "float16"} if raw_transcription_device == "cuda" else {"int8"}
        if transcription_compute_type not in allowed_compute:
            raise ConfigurationError("TRANSCRIPTION_COMPUTE_TYPE must match TRANSCRIPTION_DEVICE.")
        transcription_beam_size = os.getenv("TRANSCRIPTION_BEAM_SIZE", "5").strip()
        if transcription_beam_size not in {"1", "3", "5"}:
            raise ConfigurationError("TRANSCRIPTION_BEAM_SIZE must be 1, 3, or 5.")
        credential_state, api_key, organization_id, project_id = _personal_openai_scope()
        semantic = os.getenv("OPENAI_SEMANTIC_DIRECTION", "1").strip()
        if semantic not in {"0", "1"}:
            raise ConfigurationError("OPENAI_SEMANTIC_DIRECTION must be 0 or 1.")
        deep_model = os.getenv("OPENAI_DEEP_MODEL", "").strip() or None
        if deep_model not in {None, "gpt-6.2-astra"}:
            raise ConfigurationError("OPENAI_DEEP_MODEL must be empty or gpt-6.2-astra.")
        consolidation_model = os.getenv("EXPERIENCE_CONSOLIDATION_MODEL", "").strip() or None
        if consolidation_model not in {None, "gpt-6-luna", "gpt-6.2-sol"}:
            raise ConfigurationError("EXPERIENCE_CONSOLIDATION_MODEL must be empty, gpt-6-luna, or gpt-6.2-sol.")
        proactive_model = os.getenv("PROACTIVE_OPENAI_MODEL", "").strip() or None
        if proactive_model not in {None, "gpt-6-luna", "gpt-6.2-sol"}:
            raise ConfigurationError("PROACTIVE_OPENAI_MODEL must be empty, gpt-6-luna, or gpt-6.2-sol.")

        def effort(name: str) -> Literal["none", "low", "medium", "high"] | None:
            value = os.getenv(name, "").strip()
            if value not in {"", "none", "low", "medium", "high"}:
                raise ConfigurationError(f"{name} must be none, low, medium, or high.")
            return cast(Literal["none", "low", "medium", "high"] | None, value or None)

        return cls(
            provider=cast(ProviderName, raw_provider),
            openai_api_key=api_key,
            openai_organization_id=organization_id,
            openai_project_id=project_id,
            openai_credential_state=credential_state,
            openai_model=model,
            ollama_dialogue_model=local_model,
            ollama_dialogue_base_url=_read_local_http_url("OLLAMA_DIALOGUE_BASE_URL", "http://127.0.0.1:11434"),
            ollama_dialogue_timeout_seconds=(
                _read_number("OLLAMA_DIALOGUE_TIMEOUT_SECONDS", "28", 6, 60)
                if raw_provider == "ollama" and os.getenv("OLLAMA_DIALOGUE_TIMEOUT_SECONDS", "").strip() else None
            ),
            request_timeout_seconds=timeout,
            max_output_tokens=max_output_tokens,
            openai_semantic_direction=semantic == "1",
            openai_dialogue_effort=effort("OPENAI_DIALOGUE_EFFORT"),
            openai_tool_model=os.getenv("OPENAI_TOOL_MODEL", "gpt-6-luna").strip() or "gpt-6-luna",
            semantic_dialogue_max_output_tokens=int(_read_number(
                "SEMANTIC_DIALOGUE_MAX_OUTPUT_TOKENS", "720", 256, 2000,
            )),
            openai_deep_model=deep_model,
            openai_deep_daily_calls=int(_read_number("OPENAI_DEEP_DAILY_CALLS", "2", 1, 12)),
            openai_deep_daily_usd=_read_number("OPENAI_DEEP_DAILY_USD", "1.0", 0.05, 20),
            experience_consolidation_model=consolidation_model,
            proactive_openai_model=proactive_model,
            proactive_daily_calls=_read_integer("PROACTIVE_DAILY_CALLS", PROACTIVE_DAILY_CALLS),
            proactive_daily_usd=_read_number(
                "PROACTIVE_DAILY_USD", str(PROACTIVE_DAILY_USD[0]), *PROACTIVE_DAILY_USD[1:],
            ),
            proactive_min_interval_seconds=_read_integer(
                "PROACTIVE_MIN_INTERVAL_SECONDS", PROACTIVE_MIN_INTERVAL_SECONDS,
            ),
            memory_embedding_model=os.getenv("MEMORY_EMBEDDING_MODEL", "").strip() or None,
            memory_embedding_dimensions=int(_read_number("MEMORY_EMBEDDING_DIMENSIONS", "768", 1, 4096)),
            memory_embedding_base_url=_read_local_http_url(
                "MEMORY_EMBEDDING_BASE_URL", "http://127.0.0.1:11434",
            ),
            memory_embedding_timeout_seconds=_read_number("MEMORY_EMBEDDING_TIMEOUT_SECONDS", "4", 1, 12),
            memory_db_path=os.getenv("MEMORY_DB_PATH", "").strip() or None,
            vision_model=os.getenv("VISION_MODEL", "").strip() or None,
            vision_base_url=_read_local_http_url("VISION_BASE_URL", "http://127.0.0.1:11434"),
            vision_timeout_seconds=_read_number("VISION_TIMEOUT_SECONDS", "30", 1, 90),
            openai_vision_enabled=_flag("APP_ENABLE_OPENAI_VISION"),
            reflection_model=os.getenv("REFLECTION_MODEL", "").strip() or None,
            reflection_base_url=_read_local_http_url("REFLECTION_BASE_URL", "http://127.0.0.1:11434"),
            reflection_timeout_seconds=_read_number("REFLECTION_TIMEOUT_SECONDS", "24", 2, 60),
            experience_reflection_model=os.getenv("EXPERIENCE_REFLECTION_MODEL", "").strip() or None,
            experience_reflection_effort=effort("EXPERIENCE_REFLECTION_EFFORT"),
            experience_reflection_rebuild_model=os.getenv("EXPERIENCE_REFLECTION_REBUILD_MODEL", "").strip() or None,
            experience_reflection_rebuild_effort=effort("EXPERIENCE_REFLECTION_REBUILD_EFFORT"),
            experience_reflection_verify_model=os.getenv("EXPERIENCE_REFLECTION_VERIFY_MODEL", "").strip() or None,
            experience_reflection_verify_effort=effort("EXPERIENCE_REFLECTION_VERIFY_EFFORT"),
            experience_reflection_timeout_seconds=_read_number("EXPERIENCE_REFLECTION_TIMEOUT_SECONDS", "75", 2, 120),
            experience_reflection_daily_calls=int(_read_number("EXPERIENCE_REFLECTION_DAILY_CALLS", "96", 1, 300)),
            experience_reflection_daily_usd=_read_number("EXPERIENCE_REFLECTION_DAILY_USD", "15", 0.01, 50),
            experience_reflection_min_interval_seconds=_read_number(
                "EXPERIENCE_REFLECTION_MIN_INTERVAL_SECONDS", "4", 0, 60,
            ),
            semantic_memory_cooldown_seconds=_read_number("SEMANTIC_MEMORY_COOLDOWN_SECONDS", "12", 0, 120),
            voicevox_base_url=voicevox_base_url,
            voicevox_speaker_id=voicevox_speaker_id,
            voicevox_timeout_seconds=voicevox_timeout,
            transcription_model=transcription_model,
            transcription_model_dir=_read_transcription_model_dir(),
            transcription_device=cast(TranscriptionDevice, raw_transcription_device),
            transcription_compute_type=transcription_compute_type,
            transcription_beam_size=int(transcription_beam_size),
        )
