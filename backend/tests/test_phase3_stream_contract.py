import json
from hashlib import sha256

from fastapi.testclient import TestClient

from app.adaptive_contract import AdaptiveRule, ApprovedAdaptation, InteractionGuidance
from app.config import Settings
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore


def test_scene_and_speed_controls_are_a_pre_text_opt_in_not_inferred_from_reflection():
    store = PersistentMemoryStore.in_memory()
    content = "今後の技術説明では身振りは小さめに、文の間を半拍取り、ゆっくり話してほしい。"
    store.create(content, facet="preference", adaptation=ApprovedAdaptation(
        content_hash=sha256(content.encode()).hexdigest(), evidence=content, origin="experience_model",
        rules=(AdaptiveRule(scene="development", axis="motion", level="less"),),
        guidance=(InteractionGuidance(scene="development", mode="brief_pause"),
                  InteractionGuidance(scene="development", mode="slower_speech")),
    ))
    with TestClient(create_app(Settings(), persistent_memory_store=store)) as client:
        def send(index: int, **options):
            response = client.post("/api/dialogue/stream", json={
                "message": "技術説明：このプログラムの設計レビューをお願い。",
                "session_id": f"phase3-test-turn-{index}",
                "use_persistent_memory": True, "speech_cadence": True, **options,
            })
            assert response.is_success
            return [json.loads(line) for line in response.text.splitlines()]

        modern = send(1, adaptive_context=True, stage_policy_stream=True, speech_rate_adaptation=True)
        event_names = [item["type"] for item in modern]
        stage = modern[event_names.index("turn_stage_policy")]
        pacing = modern[event_names.index("turn_pacing")]
        assert event_names[:3] == ["start", "turn_stage_policy", "turn_pacing"]
        assert event_names.index("turn_pacing") < event_names.index("text_delta")
        assert stage["policy"]["motion"] == "less" and stage["policy"]["memory_ids"] == []
        assert pacing == {"type": "turn_pacing", "gap_ms": 180, "speed_percent": 92, "speed_source": "approved"}

        older = send(2, adaptive_context=True)
        assert all(row["type"] != "turn_stage_policy" for row in older)
        assert [row for row in older if row["type"] == "turn_pacing"] == [{"type": "turn_pacing", "gap_ms": 180}]

        review_only = send(3, experience_reflection=True, stage_policy_stream=True, speech_rate_adaptation=True)
        assert all(row["type"] not in {"turn_stage_policy", "turn_pacing"} for row in review_only)
        assert review_only[-1]["type"] == "complete"
        assert review_only[-1]["response"]["stage_direction"]["policy"] is None
