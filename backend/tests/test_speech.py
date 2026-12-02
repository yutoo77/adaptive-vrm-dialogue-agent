import asyncio
import io
import json
import wave
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.speech import VoicevoxSpeechProvider, speech_server_timing


def _wav_bytes(duration_seconds: float = 1.0) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(24_000)
        wav_file.writeframes(b"\x00\x00" * round(24_000 * duration_seconds))
    return output.getvalue()


WAV_BYTES = _wav_bytes()
AUDIO_QUERY = {
    "prePhonemeLength": 0.1,
    "postPhonemeLength": 0.1,
    "accent_phrases": [
        {
            "moras": [
                {"consonant_length": 0.05, "vowel": "o", "vowel_length": 0.1},
                {"consonant_length": None, "vowel": "N", "vowel_length": 0.1},
                {"consonant_length": 0.05, "vowel": "i", "vowel_length": 0.1},
            ],
            "pause_mora": {"consonant_length": None, "vowel": "pau", "vowel_length": 0.3},
        },
        {
            "moras": [{"consonant_length": 0.05, "vowel": "a", "vowel_length": 0.05}],
            "pause_mora": None,
        },
    ],
}


def test_voicevox_provider_uses_audio_query_then_synthesis() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/version":
            return httpx.Response(200, json="0.25.2")
        if request.url.path == "/speakers":
            return httpx.Response(
                200,
                json=[{"name": "テスト話者", "styles": [{"name": "ノーマル", "id": 7}]}],
            )
        if request.url.path == "/audio_query":
            return httpx.Response(200, json=AUDIO_QUERY)
        if request.url.path == "/synthesis":
            return httpx.Response(200, content=WAV_BYTES, headers={"content-type": "audio/wav"})
        return httpx.Response(404)

    settings = Settings(voicevox_speaker_id=7)
    speech_provider = VoicevoxSpeechProvider(settings, transport=httpx.MockTransport(handler))
    client = TestClient(create_app(settings=settings, speech_provider=speech_provider))

    health = client.get("/api/speech/health")
    response = client.post("/api/speech", json={"text": "こんにちは"})

    assert health.json()["status"] == "ready"
    assert health.json()["engine_version"] == "0.25.2"
    assert health.json()["speaker_name"] == "テスト話者"
    assert health.json()["style_name"] == "ノーマル"
    assert health.json()["credit"] == "VOICEVOX:テスト話者"
    assert response.status_code == 200
    assert response.content == WAV_BYTES
    assert response.headers["x-speech-rate-percent"] == "96"
    assert response.headers["x-speech-timing-version"] == "1"
    assert response.headers["x-speech-duration-ms"] == "1000"
    assert response.headers["x-speech-phrase-boundaries"] == "500"
    assert response.headers["x-speech-visemes"] == "o:100:150,i:350:150,a:800:100"
    assert [request.url.path for request in requests] == [
        "/version",
        "/speakers",
        "/audio_query",
        "/synthesis",
    ]
    assert requests[2].url.params["text"] == "こんにちは"
    assert requests[2].url.params["speaker"] == "7"
    assert requests[3].url.params["speaker"] == "7"
    synthesis_query = json.loads(requests[3].content)
    assert synthesis_query["speedScale"] == 0.96
    assert synthesis_query["pitchScale"] == -0.01
    assert synthesis_query["intonationScale"] == 0.94


def test_turn_rate_uses_current_voice_without_overriding_explicit_speed_or_mutating_defaults() -> None:
    speeds = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/speakers":
            return httpx.Response(200, json=[{"name": "テスト話者", "styles": [{"name": "通常", "id": 14}]}])
        if request.url.path == "/audio_query":
            return httpx.Response(200, json=AUDIO_QUERY)
        assert request.url.path == "/synthesis" and request.url.params["speaker"] == "14"
        query = json.loads(request.content)
        assert query["pitchScale"] == -0.01 and query["intonationScale"] == 0.94
        speeds.append(query["speedScale"])
        return httpx.Response(200, content=WAV_BYTES)

    settings = Settings(voicevox_speaker_id=14)
    provider = VoicevoxSpeechProvider(settings, transport=httpx.MockTransport(handler))
    with TestClient(create_app(
        settings=settings, speech_provider=provider, persistent_memory_store=PersistentMemoryStore.in_memory(),
    )) as client:
        def speak(**options) -> str:
            response = client.post("/api/speech", json={"text": "読み上げテスト。", **options})
            assert response.status_code == 200 and response.content == WAV_BYTES
            return response.headers["x-speech-rate-percent"]

        approved = {"percent": 92, "source": "approved"}
        custom = {"speaker_id": 14, "speed_scale": 1.3, "pitch_scale": -0.01, "intonation_scale": 0.94}
        assert speak(rate_adjustment=approved) == "88"
        assert speak(voice=custom, rate_adjustment=approved) == "130"
        assert speak(voice=custom, rate_adjustment={"percent": 92, "source": "current"}) == "120"
        assert speak(
            voice={**custom, "speed_scale": 1.57}, rate_adjustment={"percent": 108, "source": "current"},
        ) == "160"
        assert speak() == "96"
        for invalid in (
            {"percent": 1000, "source": "approved"}, {"percent": 92, "source": "invented"}, {"percent": 92},
        ):
            response = client.post("/api/speech", json={"text": "対象外。", "rate_adjustment": invalid})
            assert response.status_code == 422
    assert [round(speed, 4) for speed in speeds] == [0.8832, 1.3, 1.196, 1.6, 0.96]


def test_voicevox_connection_failure_is_reported_without_response_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("private diagnostic", request=request)

    settings = Settings()
    speech_provider = VoicevoxSpeechProvider(settings, transport=httpx.MockTransport(handler))
    client = TestClient(create_app(settings=settings, speech_provider=speech_provider))

    health = client.get("/api/speech/health")
    response = client.post("/api/speech", json={"text": "テスト"})

    assert health.status_code == 200
    assert health.json()["status"] == "unavailable"
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "voicevox_unreachable"
    assert "private diagnostic" not in response.text


def test_voicevox_reuses_client_and_closes_it_at_application_shutdown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/version":
            return httpx.Response(200, json="0.25.2")
        if request.url.path == "/speakers":
            return httpx.Response(200, json=[])
        if request.url.path == "/audio_query":
            return httpx.Response(200, json=AUDIO_QUERY)
        return httpx.Response(200, content=WAV_BYTES)

    provider = VoicevoxSpeechProvider(Settings(), transport=httpx.MockTransport(handler))
    original_client = httpx.AsyncClient
    with patch("app.speech.httpx.AsyncClient", wraps=original_client) as constructor:
        with TestClient(create_app(
            settings=Settings(), speech_provider=provider,
            persistent_memory_store=PersistentMemoryStore(":memory:"),
        )) as client:
            assert client.get("/api/speech/health").json()["status"] == "ready"
            for _ in range(3):
                assert client.post("/api/speech", json={"text": "同じ声"}).content == WAV_BYTES
            constructor.assert_called_once()
            assert constructor.call_args.kwargs["trust_env"] is False
            pooled = provider._client
            assert pooled is not None and not pooled.is_closed
        assert pooled.is_closed
        assert provider._client is None


def test_voicevox_pool_recovers_after_a_connection_failure() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("temporary failure", request=request)
        if request.url.path == "/audio_query":
            return httpx.Response(200, json=AUDIO_QUERY)
        return httpx.Response(200, content=WAV_BYTES)

    provider = VoicevoxSpeechProvider(Settings(), transport=httpx.MockTransport(handler))
    with TestClient(create_app(
        settings=Settings(), speech_provider=provider,
        persistent_memory_store=PersistentMemoryStore(":memory:"),
    )) as client:
        assert client.post("/api/speech", json={"text": "一度失敗"}).status_code == 503
        assert client.post("/api/speech", json={"text": "再試行"}).content == WAV_BYTES


def test_default_voice_prepares_once_without_blocking_health_and_joins_first_synthesis() -> None:
    async def check() -> None:
        initialized = asyncio.Event()
        complete = asyncio.Event()
        paths: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path == "/version":
                return httpx.Response(200, json="0.25.2")
            if request.url.path == "/speakers":
                return httpx.Response(200, json=[{"name": "冥鳴ひまり", "styles": [{"name": "ノーマル", "id": 14}]}])
            if request.url.path == "/initialize_speaker":
                assert request.url.params == httpx.QueryParams({"speaker": "14", "skip_reinit": "true"})
                assert not request.content
                initialized.set()
                await complete.wait()
                return httpx.Response(204)
            if request.url.path == "/audio_query":
                assert complete.is_set()
                return httpx.Response(200, json=AUDIO_QUERY)
            return httpx.Response(200, content=WAV_BYTES)

        provider = VoicevoxSpeechProvider(Settings(), transport=httpx.MockTransport(handler), prewarm_default=True)
        try:
            assert (await provider.check_health()).available
            await asyncio.wait_for(initialized.wait(), timeout=1.)
            assert (await provider.check_health()).available
            audio = asyncio.create_task(provider.synthesize("テスト。", "req"))
            await asyncio.sleep(0)
            assert "/audio_query" not in paths
            complete.set()
            result = await asyncio.wait_for(audio, timeout=1.)
            assert paths.count("/initialize_speaker") == 1
            assert result.audio == WAV_BYTES and result.timing is not None
            header = speech_server_timing(result.metrics)
            assert header and "voice-query;dur=" in header and "voice-synthesis;dur=" in header
            assert "テスト" not in header
        finally:
            await provider.aclose()

    asyncio.run(check())
