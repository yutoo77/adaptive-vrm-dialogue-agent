from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.adaptive_contract import Scene
from app.behavior_observation import explicit_behavior_feedback
from app.behavior_reflection import BehaviorAction
from app.config import Settings
from app.context_builder import build_context
from app.conversation import DialogueContext
from app.experience_evidence import PresentationReport
from app.experience_reflection import ExperienceReflection
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore


@pytest.mark.parametrize("message", [
    "今の応答よかったよ。",
    "仮に今の話速がちょうど良いとしたら。",
    "友達は今の身振りがよかったと言っていた。",
    "今の話速は良くなかったかもしれない。",
    "今回は早口で話してほしい。",
    "さっきの説明のことは何も評価していない。",
    "今の具体例と話速が両方ちょうど良かった。",
    "今の話速は速すぎなかったからちょうどよかった。",
    "さっきの身振りは大げさじゃなくてよかった。",
    "さっきは文の間が長くなかった。",
    "さっき文の間が長かったかも。",
    "友達が文の間が長かったと言っていた。",
    "「さっきは文の間が長かった」と書いて。",
    "さっきは文の間が長かった？",
])
def test_feedback_without_unique_owner_attribution_is_not_evidence(message):
    assert explicit_behavior_feedback(message) is None


def capture(
    service: ExperienceReflection, session: str, feedback: str, *, scene: Scene = "consultation",
    rate: int = 100, acknowledged: bool = True,
) -> dict:
    manager = service.behavior
    manager.act(session, BehaviorAction(action="enable"))
    generation = service.capture_generation(session)
    turn = uuid4().hex
    reply = (
        "たとえば、小さな買い物を思い浮かべてみよう。"
        if scene == "learning" else "ひとつずつ整理して大丈夫です。今のお話を聞いています。"
    )
    service.record(
        session, turn, "話を聞いてもらえますか。", scene, generation=generation,
        assistant_reply=reply, selected_speed_percent=rate, selected_gap_ms=0,
    )
    if acknowledged:
        service.report_presentation(session, turn, PresentationReport(
            displayed=True, speech="started", segment=0, rate_percent=round(.96 * rate),
        ))
        service.report_presentation(session, turn, PresentationReport(speech="completed", segment=0))
    service.record(session, uuid4().hex, feedback, scene, generation=generation, assistant_reply="分かりました。")
    return manager._snapshot(session)


def action(service, session, command, target=None):
    return service.behavior.act(session, BehaviorAction(action=command, target_id=target))


@pytest.mark.parametrize(("delivery", "recorded"), [
    ("completed", True),
    ("none", False),
    ("first_segment_only", False),
    ("wrong_wait", False),
    ("interrupted", False),
])
def test_natural_cadence_feedback_requires_prior_delivery_and_is_not_saved(delivery, recorded):
    store = PersistentMemoryStore.in_memory()
    try:
        service = ExperienceReflection(store)
        session = "cadence-delivery-session-01"
        action(service, session, "enable")
        generation = service.capture_generation(session)
        first = uuid4().hex
        service.record(
            session, first, "選び方を一緒に考えてほしい。", "consultation",
            generation=generation, assistant_reply="一つずつ見ます。まず一案を考えます。", selected_gap_ms=360,
        )
        if delivery != "none":
            service.report_presentation(session, first, PresentationReport(displayed=True, speech="started", segment=0))
            service.report_presentation(session, first, PresentationReport(speech="completed", segment=0))
        if delivery not in {"none", "first_segment_only"}:
            service.report_presentation(session, first, PresentationReport(
                speech="started", segment=1, cadence_wait_ms=180 if delivery == "wrong_wait" else 360,
            ))
            service.report_presentation(session, first, PresentationReport(
                speech="stopped" if delivery == "interrupted" else "completed", segment=1,
            ))

        feedback = "さっきは文の間が長かった"
        signal = explicit_behavior_feedback(feedback)
        assert signal and (signal.facet, signal.direction) == ("cadence", "less")
        service.record(
            session, uuid4().hex, feedback, "general", generation=generation, assistant_reply="わかった。",
        )
        view = service.behavior._snapshot(session)
        assert len(view["observations"]) == int(recorded)
        if recorded:
            entry, = view["observations"]
            assert (entry["quote"], entry["facet"], entry["scene"]) == (feedback, "cadence", "consultation")
        assert not store.behavior.evidence()
        assert not store.active(include_behavior=True)
    finally:
        store.close()


def only_candidate(view):
    pending = [row for row in view["hypotheses"] if row["status"] == "pending"]
    assert len(pending) == 1, view["hypotheses"]
    return pending[0]


def test_new_session_policy_effect_update_rollback_and_stale_source_prevention(tmp_path):
    store = PersistentMemoryStore(tmp_path / "behavior.db")
    service = ExperienceReflection(store)
    try:
        for session in ("consultation-alpha", "consultation-bravo"):
            view = capture(service, session, "さっきの話速は遅すぎて、話の流れを追いにくかった。")
            receipt, = view["observations"]
            assert not store.behavior.evidence() or len(store.behavior.evidence()) == 1
            saved = action(service, session, "save_evidence", receipt["id"])
            assert all("quote" not in row for row in saved["evidence"])

        proposal = only_candidate(action(service, session, "reflect"))
        assert proposal["current"] == "既定" and proposal["proposed"] == "少し速め"
        assert len(proposal["support"]) == 2 and proposal["opposition"] == []
        first_view = action(service, session, "approve", proposal["id"])
        first = first_view["policies"][0]["id"]
        evidence1 = store.behavior.evidence()[0]
        assert store.list() == () and store.search("何を覚えて") == ()
        assert store.get(first).enabled
        assert len(store.active(include_behavior=True)) == 1

        app = create_app(Settings(provider="mock"), persistent_memory_store=store, continuous_reflection=service)
        with TestClient(app) as client:
            panel = client.get("/api/dialogue/sessions/next_dialogue_synthetic/behavior-reflection")
            assert panel.headers["cache-control"] == "no-store"
            for request_message, expected in (
                ("相談：展示の準備について困っています。", 108),
                ("雑談：花の写真について話しましょう。", None),
                ("相談：今回はゆっくり話して。", 92),
            ):
                response = client.post("/api/dialogue/stream", json={
                    "session_id": "next_dialogue_synthetic", "message": request_message, "adaptive_context": True,
                    "speech_rate_adaptation": True, "speech_cadence": True, "use_persistent_memory": True,
                })
                assert response.status_code == 200
                events = [json.loads(line) for line in response.text.splitlines()]
                speed = next((event.get("speed_percent") for event in events if event["type"] == "turn_pacing"), None)
                assert speed == expected

            for new_session in ("consultation-charlie", "consultation-delta"):
                view = capture(service, new_session, "今の話速、速すぎて聞き取りにくかった。", rate=108)
                record, = view["observations"]
                action(service, new_session, "save_evidence", record["id"])
            new = only_candidate(action(service, new_session, "reflect"))
            assert new["current"] == "少し速め" and new["proposed"] == "既定"
            second_view = action(service, new_session, "approve", new["id"])
            second = second_view["policies"][0]["id"]
            assert not store.get(first).enabled and store.get(second).enabled
            action(service, new_session, "rollback", second)
            assert store.get(first).enabled and not store.get(second).enabled
            action(service, new_session, "delete_evidence", evidence1.ref.id)
            assert not store.get(first).enabled and not store.get(second).enabled
            assert not [x for x in action(service, new_session, "reflect")["hypotheses"] if x["status"] == "pending"]
    finally:
        store.close()


def test_no_receipt_no_attribution_and_reenable_same_session_is_one_vote():
    with_store = PersistentMemoryStore.in_memory()
    service = ExperienceReflection(with_store)
    session = "learning-session-01"
    feedback = "さっき具体例から入ったおかげで理解できた。"
    try:
        assert capture(service, session, feedback, scene="learning", acknowledged=False)["observations"] == []
        for _ in range(2):
            view = capture(service, session, feedback, scene="learning")
            action(service, session, "save_evidence", view["observations"][0]["id"])
            action(service, session, "disable")
        assert len({row.session_key for row in with_store.behavior.evidence()}) == 1
        other = "learning-session-02"
        action(service, other, "enable")
        assert not any(row["status"] == "pending" for row in action(service, other, "reflect")["hypotheses"])
        view = capture(service, other, feedback, scene="learning")
        action(service, other, "save_evidence", view["observations"][0]["id"])
        candidate = only_candidate(action(service, other, "reflect"))
        assert candidate["proposed"] == "具体例から"
        before = action(service, other, "hold", candidate["id"])
        assert before["hypotheses"][0]["status"] == "held"
        # This is the only record from the second session, hence a required support.
        action(service, other, "delete_evidence", with_store.behavior.evidence()[-1].ref.id)
        with pytest.raises(ValueError, match="stale"):
            action(service, other, "approve", candidate["id"])
        assert not with_store.active(include_behavior=True)
    finally:
        with_store.close()


def test_learned_order_has_a_typed_opening_only_after_approval_and_yields_to_current_request():
    store = PersistentMemoryStore.in_memory()
    service = ExperienceReflection(store)
    usual = "学習：割合の求め方を短い三文で教えて。"

    def context(text: str, adapt=True):
        return build_context(
            DialogueContext(()), text, "balanced", adapt=adapt, guidance_memories=store.active(include_behavior=True),
        )

    try:
        for session in ("order-test-alpha", "order-test-bravo"):
            snapshot = capture(service, session, "さっき具体例から入ったおかげで理解できた。", scene="learning")
            action(service, session, "save_evidence", snapshot["observations"][0]["id"])
        candidate = only_candidate(action(service, session, "reflect"))
        assert context(usual).approved_opening is None
        action(service, session, "approve", candidate["id"])
        assert context(usual).approved_opening == "example_first"
        before = context("学習：例はなしで、定義だけ教えて。")
        assert before.approved_opening is None and before.acting_preferences is None
        assert context(usual, adapt=False).approved_opening is None
        assert context("雑談：家に好きな本を置いているよ。").approved_opening is None
    finally:
        store.close()


def test_pending_receipt_cannot_be_saved_after_policy_rollback_or_global_clear():
    store = PersistentMemoryStore.in_memory()
    service = ExperienceReflection(store)
    try:
        for session in ("consent-test-alpha", "consent-test-bravo"):
            snapshot = capture(service, session, "さっきの話速は遅すぎて、話の流れを追いにくかった。")
            action(service, session, "save_evidence", snapshot["observations"][0]["id"])
        candidate = only_candidate(action(service, session, "reflect"))
        policy = action(service, session, "approve", candidate["id"])["policies"][0]["id"]
        session = "consent-test-charlie"
        pending = capture(service, session, "今の話速は速すぎて、聞きづらかった。", rate=108)["observations"][0]
        action(service, session, "rollback", policy)
        # The number of saved observations did not change: this must still invalidate the old preview.
        with pytest.raises(ValueError, match="stale"):
            action(service, session, "save_evidence", pending["id"])
        fresh = capture(service, session, "今の話速は遅すぎて、聞きづらかった。")["observations"][-1]
        store.clear()  # A second process can clear the database without clearing this process's RAM.
        with pytest.raises(ValueError, match="stale"):
            action(service, session, "save_evidence", fresh["id"])
    finally:
        store.close()
