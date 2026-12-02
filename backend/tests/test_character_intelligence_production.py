import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.turn_reflection import ReflectionDraft, ReflectionSnapshot
from app.vision import ObservedObject, VisualObservation, present_observation

SESSION = "synthetic-character-lab"
REVIEW = f"/api/dialogue/sessions/{SESSION}/reflection"
FEEDBACK = "普段は身振りを大きくしてほしいけど、真剣な相談のときは静かに聞いてほしい"


def make_turn(message: str, *, reflect: bool = True) -> dict[str, object]:
    return {
        "message": message, "session_id": SESSION, "reflect_after_turn": reflect, "use_persistent_memory": True,
    }


@pytest.mark.parametrize("stream", [False, True])
def test_committed_turn_review_enables_different_scene_policies(stream: bool) -> None:
    store = PersistentMemoryStore.in_memory()
    with TestClient(create_app(Settings(), persistent_memory_store=store)) as client:
        endpoint = "/api/dialogue/stream" if stream else "/api/dialogue"
        response = client.post(endpoint, json=make_turn(FEEDBACK))
        payload = json.loads(response.text.splitlines()[-1])["response"] if stream else response.json()
        assert payload["reflection_ready"]
        assert store.count() == 0
        request_id = payload["request_id"]
        review = client.post(REVIEW, json={"request_id": request_id, "performed": ["camera-nod"]})
        assert review.status_code == 200
        result = review.json()
        assert result["performed"] == ["camera-nod"]
        assert len(result["candidates"]) >= 1
        assert all(candidate["evidence"] in FEEDBACK for candidate in result["candidates"])
        assert store.count() == 0
        for index in range(len(result["candidates"])):
            approved = client.post(REVIEW + "/approve", json={"request_id": request_id, "index": index})
            assert approved.status_code == 200, approved.text
        assert client.post(REVIEW + "/approve", json={"request_id": request_id, "index": 0}).status_code == 409
        fresh = client.get("/api/adaptation/policies").json()
        assert fresh["general"]["motion"] == "more"
        assert fresh["consultation"]["motion"] == "less"
        assert fresh["consultation"]["backchannel"] == "less"
        stage = client.post("/api/dialogue", json=make_turn("発表の相談に乗ってもらえる？")).json()["stage_direction"]
        assert stage["intent"] == "serious"
        assert stage["policy"]["motion"] == "less"
        assert client.post(REVIEW, json={"request_id": request_id}).status_code == 409
        casual = client.post("/api/dialogue", json=make_turn("こんにちは。")).json()["stage_direction"]
        assert casual["intent"] == "greeting"
        assert casual["policy"]["motion"] == "more"
        for item in client.get("/api/memories").json()["items"]:
            response = client.patch(f"/api/memories/{item['id']}", json={
                "content": item["content"], "enabled": False, "expected_revision": item["revision"],
            })
            assert response.status_code == 200
        assert client.get("/api/adaptation/policies").json()["general"]["motion"] == "normal"


def test_non_opted_in_or_reset_turn_has_no_live_ticket() -> None:
    with TestClient(create_app(Settings(), persistent_memory_store=PersistentMemoryStore.in_memory())) as client:
        turn = client.post("/api/dialogue", json=make_turn(FEEDBACK, reflect=False)).json()
        assert not turn["reflection_ready"]
        assert client.post(REVIEW, json={"request_id": turn["request_id"]}).status_code == 409
        next_turn = client.post("/api/dialogue", json=make_turn(FEEDBACK)).json()
        assert next_turn["reflection_ready"]
        assert client.delete(f"/api/dialogue/sessions/{SESSION}").status_code == 200
        assert client.post(REVIEW, json={"request_id": next_turn["request_id"]}).status_code == 409


def test_approved_learning_explanation_is_bound_to_scene_and_current_request_wins() -> None:
    with TestClient(create_app(Settings(), persistent_memory_store=PersistentMemoryStore.in_memory())) as client:
        turn = client.post("/api/dialogue", json=make_turn("学習のときは説明を詳しくしてほしい")).json()
        ticket = {"request_id": turn["request_id"]}
        assert client.post(REVIEW, json=ticket).json()["candidates"]
        assert client.post(REVIEW + "/approve", json={**ticket, "index": 0}).status_code == 200
        learning = client.post("/api/dialogue", json=make_turn("この仕組みを教えて")).json()
        assert learning["stage_direction"]["intent"] == "explanation"
        assert learning["ai_context"]["effective_style"] == "detailed"
        casual = client.post("/api/dialogue", json=make_turn("こんばんは。")).json()
        assert casual["ai_context"]["effective_style"] == "balanced"
        shorter = client.post("/api/dialogue", json=make_turn("今回は仕組みを要点だけ短く教えて")).json()
        assert shorter["ai_context"]["effective_style"] == "concise"
        assert shorter["stage_direction"]["policy"]["sources"]["detail"] == "current"


def test_slow_reflection_is_invalidated_and_never_blocks_new_turn() -> None:
    async def check() -> None:
        started, cancelled = asyncio.Event(), asyncio.Event()

        class SlowLocal:
            async def extract(self, snapshot: ReflectionSnapshot) -> tuple[ReflectionDraft, ...]:
                started.set()
                try:
                    await asyncio.sleep(30)
                finally:
                    cancelled.set()
                return ()

        store = PersistentMemoryStore.in_memory()
        app = create_app(Settings(), persistent_memory_store=store, reflection_extractor=SlowLocal())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic") as client:
            first = (await client.post("/api/dialogue", json=make_turn(FEEDBACK))).json()
            job = asyncio.create_task(client.post(REVIEW, json={"request_id": first["request_id"]}))
            await asyncio.wait_for(started.wait(), 2)
            plain = await asyncio.wait_for(
                client.post("/api/dialogue", json=make_turn("こんにちは。", reflect=False)), 2,
            )
            assert plain.status_code == 200
            await asyncio.wait_for(cancelled.wait(), 2)
            assert (await job).status_code == 409
            assert store.count() == 0

    asyncio.run(check())


def test_visual_localization_keeps_structured_objects_and_replaces_mixed_output() -> None:
    result = present_observation(VisualObservation(
        description='["red mug", "green book"]', visibility="visible",
        objects=[ObservedObject(label="mug", color="red", position="right"),
                 ObservedObject(label="book", color="green", position="left")],
    ))
    assert result.description == "右に赤のマグカップ、左に緑の本が見えます。"
    assert result.objects[0].position == "right"
    assert not present_observation(result.model_copy(update={"visibility": "unclear"})).objects


def test_visual_context_handles_focus_beyond_a_caption_without_persisting_it() -> None:
    store = PersistentMemoryStore.in_memory()
    with TestClient(create_app(Settings(), persistent_memory_store=store)) as client:
        response = client.post("/api/dialogue", json={
            **make_turn("色は？", reflect=False),
            "visual_context": {
                "focus_index": 1, "follow_up": True, "target_id": "synthetic-target-001",
                "observation": {
                    "description": "二つある", "visibility": "visible",
                    "objects": [{"label": "カップ", "color": "青"}, {"label": "本", "color": "黄"}],
                },
            },
        }).json()
        assert response["reply"] == "本は黄に見えるよ。"
        assert not store.list()
