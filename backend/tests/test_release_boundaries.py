"""Completed provider work is still provisional while NDJSON packets wait for delivery."""

import asyncio
import json
from contextlib import closing
from dataclasses import replace

import httpx
import pytest
from test_intelligence_hypotheses import FIRST, SECOND, _draft, _turn
from test_shared_experience_dialogue_consent import _NOW, _PURPOSE, _QUESTION, _seed

from app.config import Settings
from app.conversation import ConversationMemoryStore
from app.main import create_app
from app.openai_semantic_memory import SemanticMemoryExtraction
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, ProviderStreamCompleted, ProviderTextDelta
from app.semantic_memory import SemanticMemoryWriter


def _fixture(store, source):
    if source == "shared":
        return _seed(store), _QUESTION
    if source == "hypothesis":
        first, second = _turn(1, FIRST), _turn(2, SECOND)
        draft = _draft(first).model_copy(update={"evidence": (*_draft(first).evidence, *_draft(second).evidence)})
        row, = SemanticMemoryWriter(store).apply((first, second), (), (draft,), (0,)).saved
        return row, "数の比較を分かりやすく説明して。"
    row, _ = store.create("北庭コンサートの集合場所は木製の東門です。", facet="project")
    return row, "北庭コンサートの集合場所はどこだったか覚えてる？"


@pytest.mark.parametrize("source,change,delivered", [
    ("fact", "edit", 1),
    ("fact", "other_writer", 2),
    ("hypothesis", "delete", 1),
    ("hypothesis", "revoke", 2),
    ("shared", "revoke", 1),
    ("shared", "disable", 2),
    ("shared", "delete", 2),
])
def test_invalidating_a_queued_completion_blocks_commit_and_learning(tmp_path, source, change, delivered):
    async def exercise(store):
        session = "synthetic-ndjson-backpressure"
        row, message = _fixture(store, source)
        history = ConversationMemoryStore()
        chunks = ("いっしょに考えよう。", "続きの説明だよ。")
        complete, paused, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()
        dispatched, sent, learned = [], [], []

        class Provider(MockProvider):
            name = "openai"  # Exercise outbound policy, never a network provider.

            async def stream_reply(self, message, context, response_style, request_id):
                dispatched.append(context)
                result = await super().generate_reply(message, context, response_style, request_id)
                for chunk in chunks:
                    yield ProviderTextDelta(chunk)
                yield ProviderStreamCompleted(replace(result, text="".join(chunks)))
                complete.set()

        class Extractor:
            model = "gpt-6-luna"

            async def extract(self, window):
                learned.append(window)
                return SemanticMemoryExtraction(drafts=())

        app = create_app(Settings(), provider=Provider(), conversation_store=history,
                         persistent_memory_store=store, semantic_extractor=Extractor())

        async def backpressure(scope, receive, send):
            async def controlled_send(packet):
                await send(packet)
                if scope["path"] != "/api/dialogue/stream" or not packet.get("body"):
                    return
                event = json.loads(packet["body"])
                if event["type"] == "text_delta":
                    sent.append(event["delta"])
                    if len(sent) == delivered:
                        paused.set()
                        await resume.wait()

            await app(scope, receive, controlled_send)

        async with app.router.lifespan_context(app), httpx.AsyncClient(
            base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=backpressure),
        ) as client:
            async def consent(purpose, allowed):
                path = "/api/learning-consents"
                current = (await client.get(path)).raise_for_status().json()[purpose]
                result = await client.patch(path, json={
                    "purpose": purpose, "allowed": allowed, "expected_revision": current["revision"],
                })
                value = result.raise_for_status().json()[purpose]
                assert value["allowed"] is allowed
                return value["revision"]

            revision = await consent("memory", True)
            if source == "shared":
                await consent(_PURPOSE, True)
            body = {"session_id": session, "message": message, "adaptive_context": True,
                    "auto_learn_memory": True, "auto_memory_external": True, "memory_consent_revision": revision}
            task = asyncio.create_task(client.post("/api/dialogue/stream", json=body))
            try:
                async with asyncio.timeout(5):
                    await asyncio.gather(complete.wait(), paused.wait())
                    context, = dispatched
                    if source == "hypothesis":
                        assert context.tentative_hint == row.content
                    else:
                        assert [item.id for item in context.relevant_memories] == [row.id]
                    assert not history.history(session)
                    if change == "revoke":
                        await consent(_PURPOSE if source == "shared" else "memory", False)
                    elif change == "other_writer":
                        # No in-process cancellation notification. Recheck the actual SQLite version.
                        with closing(PersistentMemoryStore(store.database_path)) as writer:
                            assert writer.delete(row.id, expected_revision=row.revision)
                    elif change == "delete":
                        path = f"/api/memories/{row.id}?expected_revision={row.revision}"
                        (await client.delete(path)).raise_for_status()
                    else:
                        (await client.patch(f"/api/memories/{row.id}", json={
                            "content": row.content.replace("東門", "南門"), "expected_revision": row.revision,
                            "enabled": change != "disable",
                        })).raise_for_status()
            finally:
                resume.set()
                response = await asyncio.wait_for(task, timeout=5)

            packets = [json.loads(line) for line in response.raise_for_status().text.splitlines()]
            assert [event["type"] for event in packets] == ["start", *(["text_delta"] * delivered), "error"]
            assert sent == list(chunks[:delivered])
            assert packets[-1]["error"]["code"] == "dialogue_cancelled"
            assert not history.history(session)
            status = await client.get(f"/api/dialogue/sessions/{session}/semantic-memory")
            assert status.raise_for_status().json()["status"] == "idle"
            assert not learned

    with closing(PersistentMemoryStore(tmp_path / "synthetic.sqlite3", clock=lambda: _NOW)) as store:
        asyncio.run(exercise(store))
