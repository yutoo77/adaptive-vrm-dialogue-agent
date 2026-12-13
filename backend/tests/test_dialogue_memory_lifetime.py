import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.conversation import ConversationMemoryStore
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, ProviderStreamCompleted, ProviderTextDelta

SESSION = "synthetic-memory-in-flight"
TOPIC = "北庭コンサート"
ORIGINAL = "北庭コンサートの集合場所は木製の東門です。"
CORRECTED = "北庭コンサートの集合場所はレンガの南門です。"
MESSAGE = "北庭コンサートの集合場所はどこだったか覚えてる？"


@pytest.mark.parametrize("stream,mutation", [
    (False, "edit"), (True, "disable"), (True, "delete"), (True, "unrelated"),
    (True, "history"),
])
def test_only_used_memory_versions_cancel_in_flight_dialogue(tmp_path, stream, mutation):
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        blocked = True
        seen = []

        class WaitingProvider(MockProvider):
            async def generate_reply(self, message, context, response_style, request_id):
                seen.append(context)
                if blocked:
                    entered.set()
                    await release.wait()
                return await super().generate_reply(message, context, response_style, request_id)

            async def stream_reply(self, message, context, response_style, request_id):
                seen.append(context)
                yield ProviderTextDelta("集合場所は、")
                if blocked:
                    entered.set()
                    await release.wait()
                reply = await super().generate_reply(message, context, response_style, request_id)
                yield ProviderTextDelta("ここからが残りの返答です。")
                yield ProviderStreamCompleted(reply)

        store = PersistentMemoryStore(tmp_path / "synthetic.sqlite3")
        history = ConversationMemoryStore()
        used, _ = store.create(ORIGINAL, facet="project")
        unrelated, _ = store.create("砂丘文庫で借りた小説は黄色い表紙です。", facet="project")
        body = {"session_id": SESSION, "message": MESSAGE, "use_persistent_memory": True}
        if mutation == "history":
            history.append_turn(SESSION, "前の計画について確認したい", ORIGINAL, (
                (used.id, used.revision, used.content_hash),
            ))
            body["message"] = "その続きも、ゆっくり説明して。"
        app = create_app(
            Settings(), provider=WaitingProvider(), persistent_memory_store=store, conversation_store=history,
        )
        path = "/api/dialogue/stream" if stream else "/api/dialogue"
        try:
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app),
            ) as client:
                pending = asyncio.create_task(client.post(path, json=body))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    if mutation == "history":
                        assert not seen[0].relevant_memories and seen[0].history_dependencies
                    else:
                        assert [snippet.id for snippet in seen[0].relevant_memories] == [used.id]
                    target = unrelated if mutation == "unrelated" else used
                    if mutation in {"delete", "history", "unrelated"}:
                        response = await client.delete(f"/api/memories/{target.id}?expected_revision={target.revision}")
                    else:
                        response = await client.patch(f"/api/memories/{target.id}", json={
                            "content": CORRECTED if mutation == "edit" else target.content,
                            "expected_revision": target.revision, "enabled": mutation != "disable",
                        })
                    response.raise_for_status()
                    if mutation == "unrelated":
                        release.set()
                    result = await asyncio.wait_for(asyncio.shield(pending), timeout=2)
                    if mutation == "unrelated":
                        assert json.loads(result.text.splitlines()[-1])["type"] == "complete"
                        assert len(history.history(SESSION)) == 2
                        return
                    if stream:
                        events = [json.loads(line) for line in result.text.splitlines()]
                        assert events[-1]["error"]["code"] == "dialogue_cancelled"
                        assert all(event["type"] != "complete" for event in events)
                        assert "ここからが残りの返答です。" not in result.text
                    else:
                        assert result.status_code == 409 and result.json()["detail"]["code"] == "dialogue_cancelled"
                    assert len(history.history(SESSION)) == (2 if mutation == "history" else 0)

                    blocked = False
                    assert (await client.post("/api/dialogue", json=body)).status_code == 200
                    assert ORIGINAL not in str(seen[-1])
                finally:
                    release.set()
                    await asyncio.gather(pending, return_exceptions=True)
        finally:
            store.close()

    asyncio.run(exercise())
