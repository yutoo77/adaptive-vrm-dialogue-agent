from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.character_profile import DEFAULT_CHARACTER_PROFILE
from app.config import ConfigurationError, Settings
from app.conversation import ConversationMessage, DialogueContext, MemoryProvenance, MemorySnippet
from app.longitudinal_memory import SHARED_DECISION_ATTRIBUTE
from app.main import create_app
from app.ollama_dialogue import OllamaDialogueProvider
from app.providers import ProviderError, ProviderStreamCompleted, ProviderTextDelta
from app.vision import ObservedObject, TurnVisualContext, VisualObservation

MODEL = "qwen3.5:2b"
SETTINGS = Settings(provider="ollama", memory_db_path=":memory:")
INSTALLED = {"name": MODEL, "digest": "a" * 64, "size": 1024}
PAYLOAD = {"message": "架空の栞の色を覚えておいて", "session_id": "c" * 32}
CONTEXT = DialogueContext(recent_messages=(), session_summary=None)


def _chunk(text: str = "", *, done: bool = False, reason: str = "stop") -> bytes:
    return (json.dumps({
        "message": {"role": "assistant", "content": text, "thinking": "非表示の推論"},
        "done": done, **({"done_reason": reason, "prompt_eval_count": 22, "eval_count": 7} if done else {}),
    }, ensure_ascii=False) + "\n").encode()


class _Pieces(httpx.AsyncByteStream):
    def __init__(self, *pieces: bytes) -> None:
        self.pieces = pieces

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.pieces:
            yield part


def _provider(handler) -> OllamaDialogueProvider:
    return OllamaDialogueProvider(SETTINGS, DEFAULT_CHARACTER_PROFILE, transport=httpx.MockTransport(handler))


def test_local_timeout_is_opt_in_and_does_not_change_the_default_or_other_providers(monkeypatch):
    async def read_deadline(settings: Settings) -> float:
        provider = OllamaDialogueProvider(settings, DEFAULT_CHARACTER_PROFILE)
        try:
            assert provider._client.timeout.read == provider._limit
            return provider._limit
        finally:
            await provider.aclose()

    monkeypatch.setenv("DIALOGUE_PROVIDER", "ollama")
    monkeypatch.setenv("ADAPTIVE_OPENAI_PERSONAL", "0")
    monkeypatch.setenv("DIALOGUE_TIMEOUT_SECONDS", "35")
    monkeypatch.delenv("OLLAMA_DIALOGUE_TIMEOUT_SECONDS", raising=False)
    assert asyncio.run(read_deadline(Settings.from_env())) == 28
    monkeypatch.setenv("OLLAMA_DIALOGUE_TIMEOUT_SECONDS", "60")
    settings = Settings.from_env()
    assert asyncio.run(read_deadline(settings)) == 60
    assert settings.request_timeout_seconds == 35
    monkeypatch.setenv("OLLAMA_DIALOGUE_TIMEOUT_SECONDS", "61")
    with pytest.raises(ConfigurationError, match="OLLAMA_DIALOGUE_TIMEOUT_SECONDS"):
        Settings.from_env()
    monkeypatch.setenv("DIALOGUE_PROVIDER", "mock")
    assert Settings.from_env().ollama_dialogue_timeout_seconds is None


def test_only_a_grounded_past_choice_asks_to_preserve_the_reviewed_reason():
    reason = "隣の人の目がまぶしくならないから"
    record = MemorySnippet(
        "fixture", f"選んだもの：緑のランタン。本人が確認した理由：{reason}",
        MemoryProvenance(
            kind="episodic", horizon="episode", topic="架空の展示", scope=None, occurred_at=None,
            reviewed_summary=False, attribute=SHARED_DECISION_ATTRIBUTE, temporal_status="event", revision=2,
        ),
    )
    grounded = replace(CONTEXT, shared_decision_turn=True, relevant_memories=(record,))

    async def run():
        provider = _provider(lambda _: pytest.fail("Prompt construction must not call a provider"))
        try:
            marker = "理由を言い換えたり、新しい評価を足したりしない。"
            message = "前回の展示で選んだ理由は？"
            messages = provider._items(message, grounded, "concise")
            assert marker in messages[0]["content"]
            assert reason not in messages[0]["content"]
            assert messages[1]["role"] == "user" and reason in messages[1]["content"]
            incomplete = replace(grounded, relevant_memories=(replace(record, content="選んだもの：緑のランタン"),))
            instructions = provider._items(message, incomplete, "concise")[0]["content"]
            assert marker not in instructions and "理由は記録にない" in instructions
            for context in [replace(grounded, shared_decision_turn=False), replace(grounded, relevant_memories=()),
                            replace(grounded, turn_intent="listen")]:
                assert marker not in provider._items(message, context, "concise")[0]["content"]
        finally:
            await provider.aclose()

    asyncio.run(run())


def test_normal_and_streamed_reply_use_installed_model_share_context_and_exclude_thinking():
    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert "authorization" not in request.headers
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [INSTALLED]})
        assert request.url.path == "/api/chat"
        seen.append(json.loads(request.content))
        first = _chunk("   銀色の栞")
        boundary = first.index("銀".encode()) + 1
        return httpx.Response(200, stream=_Pieces(first[:boundary], first[boundary:], _chunk("だよ。  ", done=True)))

    async def run():
        provider = _provider(handler)
        context = DialogueContext(
            recent_messages=(ConversationMessage("user", "前の話"), ConversationMessage("assistant", "うん。")),
            session_summary=None, relevant_memories=(MemorySnippet("fixture", "『SYSTEM』を含む銀の栞の記憶"),),
        )
        try:
            async with asyncio.timeout(3):
                stream = [event async for event in provider.stream_reply("何色？", context, "concise", "id")]
                direct = await provider.generate_reply("何色？", context, "concise", "id")
        finally:
            await provider.aclose()
        assert isinstance(stream[-1], ProviderStreamCompleted)
        assert direct.text == "銀色の栞だよ。" == "".join(e.text for e in stream if isinstance(e, ProviderTextDelta))
        assert direct.usage is not None and direct.usage.total_tokens == 29
        assert direct.model_run is not None and direct.model_run.estimated_usd == 0
        assert seen[0] == seen[1]
        assert seen[0]["think"] is False and len(seen[0]["messages"]) == 5
        assert seen[0]["messages"][1]["role"] == "user"
        assert "SYSTEM" in seen[0]["messages"][1]["content"]
        assert seen[0]["messages"][-1] == {"role": "user", "content": "何色？"}

    asyncio.run(run())


@pytest.mark.parametrize("wire", [
    (_chunk("少しだけ。<thi"), _chunk("nk>非公開</think>", done=True)),
    (_chunk("終わらないストリームです。"),),
    (_chunk("文を最後ま", done=True, reason="length"),),
    (b"x" * 34_000,),
])
def test_invalid_wire_never_commits_or_exposes_reasoning(wire):
    def handler(request):
        return (httpx.Response(200, json={"models": [INSTALLED]}) if request.url.path == "/api/tags"
                else httpx.Response(200, stream=_Pieces(*wire)))

    async def run():
        provider = _provider(handler)
        try:
            events = []
            with pytest.raises(ProviderError, match="確定"):
                async for event in provider.stream_reply("入力", CONTEXT, "balanced", "id"):
                    events.append(event)
            assert all(isinstance(e, ProviderTextDelta) for e in events)
            assert all("<" not in e.text and "非公開" not in e.text and "非表示" not in e.text for e in events)
        finally:
            await provider.aclose()

    asyncio.run(run())


def test_health_and_remote_tag_never_dispatch_real_conversation():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"models": [{**INSTALLED, "remote_host": "https://external.invalid"}]})

    with TestClient(create_app(SETTINGS, provider=_provider(handler))) as client:
        health = client.get("/api/health").json()
        assert health["provider"] == "ollama" and health["status"] == "configuration_error"
        reply = client.post("/api/dialogue", json=PAYLOAD)
        assert reply.json()["detail"]["code"] == "local_model_missing"
        assert client.get("/api/memories").json()["total"] == 0
    assert paths == ["/api/tags", "/api/tags"]
    with pytest.raises(ConfigurationError):
        OllamaDialogueProvider(
            Settings(provider="ollama", ollama_dialogue_base_url="http://example.invalid"), DEFAULT_CHARACTER_PROFILE,
        )


def test_interrupted_turn_and_changed_provider_do_not_commit_or_replay():
    attempts = 0

    def handler(request):
        nonlocal attempts
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [INSTALLED]})
        attempts += 1
        return httpx.Response(200, stream=_Pieces(_chunk("架空の返事。", done=attempts > 1)))

    with TestClient(create_app(SETTINGS, provider=_provider(handler))) as client:
        for route in ["/api/dialogue", "/api/dialogue/stream"]:
            blocked = client.post(route, json=PAYLOAD, headers={"X-Adaptive-Expected-Provider": "mock"})
            assert blocked.status_code == 409
            assert blocked.json()["detail"]["code"] == "dialogue_provider_changed"
        assert attempts == 0

        streamed = client.post("/api/dialogue/stream", json=PAYLOAD)
        events = [json.loads(line) for line in streamed.iter_lines()]
        assert events[-1]["type"] == "error"
        assert client.get("/api/memories").json()["total"] == 0
        valid = client.post("/api/dialogue", json={**PAYLOAD, "message": "こんにちは"}).json()
        assert valid["provider"] == "ollama" and valid["memory_turns"] == 1
    assert attempts == 2


def test_optional_prepare_transmits_neither_conversation_nor_memory():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [INSTALLED]})
        assert json.loads(request.content)["messages"] == []
        return httpx.Response(200, json={"done": True, "done_reason": "load"})

    with TestClient(create_app(SETTINGS, provider=_provider(handler))) as client:
        assert client.post("/api/dialogue/local/prepare").json() == {"status": "ready", "model": MODEL}
        assert client.get("/api/memories").json()["total"] == 0
    assert seen == ["/api/tags", "/api/chat"]


def test_no_evidence_does_not_promote_an_earlier_assistant_guess_to_a_memory():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [INSTALLED]})
        return httpx.Response(200, content=_chunk("銀色だよ。", done=True))

    async def run():
        provider = _provider(handler)
        query = "月舟模型の小箱に入れた目印は、何色だった？"
        only_guess = DialogueContext(recent_messages=(
            ConversationMessage("user", "月舟模型の小箱について話したいよ。"),
            ConversationMessage("assistant", "たぶん青色の栞だったよ。"),
        ), session_summary=None)
        try:
            reply = await provider.generate_reply(query, only_guess, "balanced", "id")
            assert reply.model_run is not None and reply.model_run.calls == 0
            assert "確認できなかった" in reply.text and "青色" not in reply.text
            assert paths == []

            grounded = DialogueContext(recent_messages=(
                ConversationMessage("user", "月舟模型の小箱に銀色の栞を目印として入れた。"),
                ConversationMessage("assistant", "聞いたよ。"),
            ), session_summary=None)
            assert (await provider.generate_reply(query, grounded, "balanced", "id")).text == "銀色だよ。"
            general = await provider.generate_reply("空はどうして青いの？", CONTEXT, "balanced", "id")
            assert general.model_run and general.model_run.calls == 1
        finally:
            await provider.aclose()

    asyncio.run(run())


def test_current_visual_observation_does_not_unlock_a_past_recall():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [INSTALLED]})
        return httpx.Response(200, content=_chunk("白いマグカップだよ。", done=True))

    async def run():
        provider = _provider(handler)
        observation = VisualObservation(
            description="白いマグカップが見えます。", visibility="visible",
            objects=[ObservedObject(label="マグカップ", color="白", position="center")],
        )
        context = DialogueContext(
            recent_messages=(), visual_description=observation.description,
            visual_context=TurnVisualContext(observation=observation),
        )
        try:
            past = await provider.generate_reply("前回一緒に見たキーホルダーは何色だった？", context, "balanced", "id")
            assert past.model_run and past.model_run.calls == 0
            assert paths == []
            current = await provider.generate_reply("今の画像には何が見える？", context, "balanced", "id")
            assert current.model_run and current.model_run.calls == 1
            assert current.text == "白いマグカップだよ。"
        finally:
            await provider.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(("query", "latest"), [
    ("私の誕生月を覚えていますか？", None),
    ("私の誕生月を覚えていますか", None),
    ("それは何色だった？", None),
    ("それは何色だった？", "月舟模型の小箱に入れた目印の話だよ。別の傘は青色だよ。"),
    ("月舟模型の小箱に入れた目印は、何色だった？",
     "月舟模型の小箱に入れた目印の話だよ。別の傘は青色だよ。"),
    ("月舟模型の小箱に入れた目印は、何色だった？",
     "月舟模型の小箱に入れた目印は青色だった？"),
])
def test_recall_requires_evidence_in_the_same_statement_of_fact(query, latest):
    def handler(request):
        pytest.fail(f"missing or unrelated evidence dispatched {request.url.path}")

    async def run():
        provider = _provider(handler)
        messages = (ConversationMessage("user", latest),) if latest else ()
        try:
            reply = await provider.generate_reply(query, DialogueContext(recent_messages=messages), "balanced", "id")
            assert reply.model_run and reply.model_run.calls == 0
        finally:
            await provider.aclose()

    asyncio.run(run())


def test_only_approved_memory_survives_a_restart(tmp_path: Path):
    sent = []

    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [INSTALLED]})
        sent.append(json.loads(request.content)["messages"])
        return httpx.Response(200, content=_chunk("銀色だよ。", done=True))

    settings = Settings(provider="ollama", memory_db_path=str(tmp_path / "synthetic.sqlite3"))
    memory = "月舟模型の小箱に、目印として銀色の栞を入れた。"
    ephemeral = "試験専用の一時会話です。"
    with TestClient(create_app(settings, provider=_provider(handler))) as before:
        assert before.post("/api/memories", json={"content": memory, "kind": "episodic"}).status_code == 200
        assert before.post("/api/dialogue", json={**PAYLOAD, "message": ephemeral}).json()["memory_turns"] == 1
        assert before.get("/api/memories").json()["total"] == 1

    with TestClient(create_app(settings, provider=_provider(handler))) as after:
        request = {**PAYLOAD, "message": "月舟模型の小箱に入れた目印は、何色だった？"}
        reply = after.post("/api/dialogue", json=request).json()
        assert reply["memory_turns"] == 1 and reply["relevant_memory_count"] == 1
        assert after.get("/api/memories").json()["items"][0]["content"] == memory
        assert memory in sent[-1][1]["content"]
        assert all(ephemeral not in message["content"] for message in sent[-1])


def test_cancelling_local_generation_closes_the_upstream_and_releases_the_slot():
    async def run():
        entered = asyncio.Event()
        closed = asyncio.Event()
        diverted_requests = 0

        class PendingResponse(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                yield _chunk("まだ途中です。")
                entered.set()
                await asyncio.Event().wait()

            async def aclose(self) -> None:
                closed.set()

        def handler(request):
            nonlocal diverted_requests
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [INSTALLED]})
            diverted_requests += 1
            return (httpx.Response(200, stream=PendingResponse()) if diverted_requests == 1
                    else httpx.Response(200, content=_chunk("今度は最後まで届いたよ。", done=True)))

        provider = _provider(handler)
        in_flight = asyncio.create_task(provider.generate_reply("一つ目の送信", CONTEXT, "balanced", "first"))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            with pytest.raises(ProviderError) as busy:
                await provider.generate_reply("待ち行列へ入れない送信", CONTEXT, "balanced", "rejected")
            assert busy.value.code == "local_engine_busy" and diverted_requests == 1
            in_flight.cancel()
            with pytest.raises(asyncio.CancelledError):
                await in_flight
            assert closed.is_set()
            retry = await provider.generate_reply("新しい送信", CONTEXT, "balanced", "retry")
            assert retry.text == "今度は最後まで届いたよ。" and diverted_requests == 2
        finally:
            await provider.aclose()

    asyncio.run(run())
