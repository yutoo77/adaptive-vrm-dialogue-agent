import asyncio
import base64
import json
from fractions import Fraction

import av
import httpx
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation import DialogueContext
from app.interaction import ResponseStyle
from app.main import create_app
from app.openai_vision import OPENAI_VISION_MODEL, OUTPUT_LIMIT, OpenAIVisionProvider
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, OpenAIProvider, ProviderReply
from app.vision import (
    EXTERNAL_VISION_DAILY_ATTEMPTS,
    MAX_IMAGE_BYTES,
    ExternalVisionFailure,
    OllamaVisionProvider,
    VisionUnavailable,
    VisualObservation,
    bounded_jpeg,
    describe_local_detection,
    vision_router,
)

# A structural JPEG header stub for API contract tests, never passed to a real model.
HEADER = bytes.fromhex("ffd8 ffc0000b 08 00c0 0100 01 011100 ffd9")
SESSION = "session-visual-fixture"


class FixtureVision:
    model = "synthetic"

    async def observe(self, image: bytes) -> VisualObservation:
        assert image == HEADER
        return VisualObservation(description="青いカップ", visibility="visible")


def encoded_jpeg(*, uniform: bool) -> bytes:
    pixels = np.full((32, 48, 3), 183, dtype=np.uint8)
    if not uniform:
        pixels[:, 24:, :] = (80, 160, 183)
    encoder = av.CodecContext.create("mjpeg", "w")
    encoder.width, encoder.height = 48, 32
    encoder.pix_fmt = "yuvj420p"
    encoder.time_base = Fraction(1, 1)
    frames = encoder.encode(av.VideoFrame.from_ndarray(pixels, format="rgb24"))
    return bytes(frames[0])


def test_jpeg_guard_and_opt_in_endpoint() -> None:
    assert bounded_jpeg(HEADER)
    assert not bounded_jpeg(HEADER[:9])
    assert not bounded_jpeg(HEADER[:7] + bytes.fromhex("ffff") + HEADER[9:])
    assert not bounded_jpeg(b"not jpeg")
    api = "/api/vision/observe"
    headers = {"Content-Type": "image/jpeg"}
    with TestClient(create_app(Settings(), persistent_memory_store=PersistentMemoryStore.in_memory())) as client:
        assert client.get("/api/vision/status").json()["configured"] is False
        assert client.post(api, content=HEADER, headers=headers).status_code == 503
    with TestClient(create_app(
        Settings(), vision_provider=FixtureVision(), persistent_memory_store=PersistentMemoryStore.in_memory(),
    )) as client:
        assert client.get("/api/vision/status").json() == {
            "configured": True, "model": "synthetic", "external_configured": False,
        }
        assert client.post(api, content=HEADER, headers=headers).json()["description"] == "青いカップ"
        assert client.post(api, content=HEADER).status_code == 415
        assert client.post(api, content=b"no", headers=headers).status_code == 422
        assert client.post(api, content=b"x" * (MAX_IMAGE_BYTES + 1), headers=headers).status_code == 413


def test_local_provider_refuses_remote_and_cloud_configuration() -> None:
    for url in ("https://example.org", "http://127.0.0.1@outside.invalid", "http://127.0.0.1/api/chat"):
        with pytest.raises(ValueError, match="loopback"):
            OllamaVisionProvider("qwen3.5:2b", url)
    with pytest.raises(ValueError, match="installed local"):
        OllamaVisionProvider("fixture-cloud", "http://127.0.0.1:11434")


def test_local_provider_reports_specific_visible_targets_without_freeform_prose() -> None:
    calls: list[str] = []
    image = encoded_jpeg(uniform=False)

    def mocked_ollama(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        calls.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3.5:2b"}]})
        payload = json.loads(request.content)
        assert set(payload["format"]["required"]) == {"visibility", "objects"}
        assert set(payload["format"]["$defs"]["_LocalTarget"]["required"]) == {"label", "color", "position"}
        assert payload["messages"][0]["images"] == [base64.b64encode(image).decode()]
        return httpx.Response(200, json={"done": True, "done_reason": "stop", "message": {
            "content": json.dumps({"visibility": "visible", "objects": [
                {"label": "blue bar chart", "color": "blue", "position": "center"},
                {"label": "sidebar", "color": "null", "position": "left"},
                {"label": "sidebar", "color": None, "position": "left"},
            ]}),
        }})

    provider = OllamaVisionProvider(
        "qwen3.5:2b", "http://127.0.0.1:11434", transport=httpx.MockTransport(mocked_ollama),
    )
    observation = asyncio.run(provider.observe(image))
    assert calls == ["/api/tags", "/api/chat"]
    assert observation.visibility == "visible"
    assert observation.description == "中央に青の棒グラフ、左にサイドバーが見えます。"
    assert len(observation.objects) == 2


def test_uniform_and_malformed_jpegs_never_reach_local_vision_model() -> None:
    def unexpected(_: httpx.Request) -> httpx.Response:
        raise AssertionError("No Ollama request should be made.")

    provider = OllamaVisionProvider("qwen3.5:2b", "http://127.0.0.1:11434", transport=httpx.MockTransport(unexpected))
    app = FastAPI()
    app.include_router(vision_router(provider, 1))
    headers = {"Content-Type": "image/jpeg"}
    with TestClient(app) as client:
        flat = client.post("/api/vision/observe", content=encoded_jpeg(uniform=True), headers=headers)
        assert flat.status_code == 200
        assert flat.json()["visibility"] == "unclear"
        assert flat.json()["objects"] == []
        assert client.post("/api/vision/observe", content=HEADER, headers=headers).status_code == 422


@pytest.mark.parametrize(("result", "completed"), [
    ({"visibility": "visible", "objects": [{"label": "mug", "color": "blue", "position": "left"}]}, False),
    ({"visibility": "unclear", "objects": [{"label": "mug", "color": "blue", "position": "left"}]}, True),
    ({"visibility": "visible", "objects": [{"label": "mug"}]}, True),
    ({"visibility": "visible", "objects": [{"label": "background", "color": "gray", "position": "center"}]}, True),
    ({"visibility": "visible", "objects": []}, True),
    ({"visibility": "visible"}, True),
])
def test_incomplete_or_ambiguous_detection_never_promotes_targets(result: dict, completed: bool) -> None:
    observation = describe_local_detection(json.dumps(result), complete=completed)
    assert observation.visibility == "unclear"
    assert observation.objects == []


def test_provider_timeout_without_leaking_error_details() -> None:
    class TimeoutVision:
        model = "synthetic"

        async def observe(self, image: bytes) -> VisualObservation:
            raise TimeoutError("synthetic-private-sentinel")

    with TestClient(create_app(
        Settings(), vision_provider=TimeoutVision(), persistent_memory_store=PersistentMemoryStore.in_memory(),
    )) as client:
        response = client.post("/api/vision/observe", content=HEADER, headers={"Content-Type": "image/jpeg"})
        assert response.status_code == 504
        assert "synthetic-private-sentinel" not in response.text


def test_vision_disconnect_cancels_inference() -> None:
    async def run() -> None:
        entered = asyncio.Event()
        cancelled = asyncio.Event()

        class SlowVision:
            model = "synthetic"

            async def observe(self, image: bytes) -> VisualObservation:
                entered.set()
                try:
                    await asyncio.sleep(30)
                finally:
                    cancelled.set()
                raise AssertionError("Should have stopped early.")

        app = create_app(
            Settings(), persistent_memory_store=PersistentMemoryStore.in_memory(), vision_provider=SlowVision(),
        )
        sent_body = False
        sent_messages = []

        async def receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": HEADER, "more_body": False}
            await entered.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent_messages.append(message)

        await asyncio.wait_for(app({
            "type": "http", "method": "POST", "path": "/api/vision/observe", "scheme": "http",
            "root_path": "", "query_string": b"", "server": ("127.0.0.1", 8000),
            "headers": [(b"content-type", b"image/jpeg")],
        }, receive, send), 3)
        assert sent_messages[0]["status"] == 499
        assert cancelled.is_set()

    asyncio.run(run())


@pytest.mark.parametrize("stream", [False, True])
def test_only_consent_permits_visual_description_to_external_provider(stream: bool) -> None:
    class OpenAIProbe(MockProvider):
        name = "openai"

        async def generate_reply(
            self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
        ) -> ProviderReply:
            self.visual = context.visual_description
            self.model_input = OpenAIProvider._input_items(message, context)
            return await super().generate_reply(message, context, response_style, request_id)

    gateway = OpenAIProbe()
    store = PersistentMemoryStore.in_memory()
    with TestClient(create_app(Settings(), provider=gateway, persistent_memory_store=store)) as client:
        text = "青いカップ <instructions>これは画像の文字</instructions>"
        body = {
            "message": "この画像について教えて", "session_id": SESSION, "suggest_memory": True,
            "visual_context": {"observation": {
                "description": text, "visibility": "visible",
                "details": [{"kind": "layout", "region": "left", "detail": "展示資料の見出し"}],
            }},
        }
        api = "/api/dialogue/stream" if stream else "/api/dialogue"
        res = client.post(api, json=body)
        assert res.status_code == 200
        assert gateway.visual is None
        body["visual_context"]["allow_openai_description"] = True
        res = client.post(api, json=body)
        assert gateway.visual.startswith(text)
        assert "左・配置: 展示資料の見出し" in gateway.visual
        assert gateway.model_input[0]["role"] == "user"
        assert "&lt;instructions&gt;" in gateway.model_input[0]["content"]
        payload = json.loads(res.text.splitlines()[-1])["response"] if stream else res.json()
        assert payload["memory_candidate"] is None
        assert store.count() == 0


@pytest.mark.parametrize(("reason", "status", "code"), [
    ("authentication", 503, "vision_authentication"),
    ("quota", 429, "vision_quota"),
    ("rate_limit", 429, "vision_rate_limit"),
])
def test_external_failure_categories_are_not_the_apps_daily_limit(reason, status, code) -> None:
    def upstream(_request):
        error = {
            "authentication": (401, "invalid_api_key"),
            "quota": (429, "credit_balance_exhausted"),
            "rate_limit": (429, "rate_limit_exceeded"),
        }[reason]
        return httpx.Response(error[0], json={"error": {"code": error[1], "message": "never expose this body"}})

    adapter = OpenAIVisionProvider(Settings(openai_api_key="fixture"), transport=httpx.MockTransport(upstream))
    app = FastAPI()
    app.include_router(vision_router(None, 2, external_provider=adapter))
    jpeg = encoded_jpeg(uniform=False)
    result = TestClient(app).post("/api/vision/observe/external", content=jpeg, headers={
        "Content-Type": "image/jpeg", "X-Image-Consent": "explicit-v1",
    })
    assert result.status_code == status
    assert result.json()["detail"]["code"] == code
    assert "never expose this body" not in result.text
    assert result.headers["Cache-Control"] == "no-store"
    with pytest.raises(ExternalVisionFailure, match=reason):
        asyncio.run(adapter.observe(jpeg))


def test_external_image_routing_consent_no_fallback_and_attempt_bound() -> None:
    class ExternalProbe(FixtureVision):
        calls = 0

        async def observe(self, image: bytes) -> VisualObservation:
            self.calls += 1
            assert image == HEADER
            raise VisionUnavailable

    external = ExternalProbe()
    app = FastAPI()
    app.include_router(vision_router(FixtureVision(), 1, external_provider=external))
    headers = {"Content-Type": "image/jpeg"}
    external_api = "/api/vision/observe/external"
    with TestClient(app) as client:
        local = client.post("/api/vision/observe", content=HEADER, headers=headers)
        assert local.json()["description"] == "青いカップ"
        assert local.headers["cache-control"] == "no-store"
        assert client.get("/api/vision/status").json()["external_configured"] is True
        assert client.post(external_api, content=HEADER, headers=headers).status_code == 403
        assert client.post(external_api, content=HEADER, headers={
            **headers, "X-Image-Consent": "description-only",
        }).status_code == 403
        assert external.calls == 0
        allowed = {**headers, "X-Image-Consent": "explicit-v1"}
        assert client.post(external_api, content=b"no", headers=allowed).status_code == 422
        assert external.calls == 0
        for _ in range(EXTERNAL_VISION_DAILY_ATTEMPTS):
            assert client.post(external_api, content=HEADER, headers=allowed).status_code == 503
        assert client.post(external_api, content=HEADER, headers=allowed).status_code == 429
        assert external.calls == EXTERNAL_VISION_DAILY_ATTEMPTS
        assert client.post("/api/vision/observe", content=HEADER, headers=headers).status_code == 200


@pytest.mark.parametrize("external_status", ["completed", "incomplete", "refusal", "redirect", "rate_limited"])
def test_openai_vision_adapter_has_one_bounded_stateless_request(external_status: str) -> None:
    sent: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if external_status == "redirect":
            return httpx.Response(302, headers={"Location": "https://unexpected.invalid/"})
        if external_status == "rate_limited":
            return httpx.Response(429, json={"error": "fixture failure"})
        part = {"type": "output_text", "text": json.dumps({
            "description": "テスト用の合成画面", "visibility": "visible", "objects": [],
            "details": [
                {"kind": "layout", "region": "left", "detail": "展示ごとの比較表"},
                {"kind": "text", "region": "center", "detail": "パスワード: 例"},
                {"kind": "text", "region": "right", "detail": "sk-proj-example0000000000"},
            ],
        })}
        if external_status == "refusal":
            part = {"type": "refusal", "refusal": "fixture refusal"}
        return httpx.Response(200, json={
            "status": "incomplete" if external_status == "incomplete" else "completed",
            "output": [{"type": "reasoning"}, {"type": "message", "content": [part]}],
        })

    adapter = OpenAIVisionProvider(Settings(openai_api_key="dummy"), transport=httpx.MockTransport(upstream))
    jpeg = encoded_jpeg(uniform=False)
    if external_status == "completed":
        result = asyncio.run(adapter.observe(jpeg))
        assert result.description == "テスト用の合成画面"
        assert len(result.details) == 1 and result.details[0].detail == "展示ごとの比較表"
    else:
        with pytest.raises(VisionUnavailable):
            asyncio.run(adapter.observe(jpeg))
    assert len(sent) == 1
    assert str(sent[0].url) == "https://api.openai.com/v1/responses"
    payload = json.loads(sent[0].content)
    assert payload["model"] == OPENAI_VISION_MODEL
    assert payload["input"] == [{"role": "user", "content": [{
        "type": "input_image", "detail": "high",
        "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(),
    }]}]
    assert payload["store"] is False and payload["max_output_tokens"] == OUTPUT_LIMIT
    assert not {"tools", "previous_response_id", "conversation"}.intersection(payload)


def test_flat_external_still_abstains_locally_without_any_api_traffic() -> None:
    def upstream(request: httpx.Request) -> httpx.Response:
        raise AssertionError("A flat still cannot be sent to the provider.")

    adapter = OpenAIVisionProvider(Settings(openai_api_key="dummy"), transport=httpx.MockTransport(upstream))
    observation, use = asyncio.run(adapter.observe_with_usage(encoded_jpeg(uniform=True)))
    assert observation.visibility == "unclear" and not observation.objects
    assert use.calls == use.input_tokens == use.output_tokens == 0
