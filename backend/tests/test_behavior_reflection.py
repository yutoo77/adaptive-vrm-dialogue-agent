from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.adaptive_contract import Scene
from app.behavior_learning import MAX_BEHAVIOR_EVIDENCE, BehaviorEvidence, BehaviorTarget
from app.behavior_observation import behavior_feedback_clauses, explicit_behavior_feedback
from app.behavior_reflection import BehaviorAction
from app.behavior_store import SavedBehaviorPolicy
from app.config import Settings
from app.context_builder import build_context
from app.conversation import DialogueContext
from app.experience_evidence import PresentationReport
from app.experience_reflection import ExperienceReflection
from app.longitudinal_memory import MemorySourceRef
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
    rate: int = 100, acknowledged: bool = True, automatic: bool = False, pending: bool = False,
) -> dict:
    manager = service.behavior
    if automatic:
        manager.set_automatic(session, True)
    else:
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
        allow_review=not automatic,
    )
    if acknowledged:
        service.report_presentation(session, turn, PresentationReport(
            displayed=True, speech="started", segment=0, rate_percent=round(.96 * rate),
        ))
        service.report_presentation(session, turn, PresentationReport(speech="completed", segment=0))
        if pending:
            service.report_presentation(session, turn, PresentationReport(
                speech="started", segment=1, rate_percent=round(.96 * rate),
            ))
    service.record(
        session, uuid4().hex, feedback, scene, generation=generation, assistant_reply="分かりました。",
        allow_review=not automatic,
    )
    return manager._snapshot(session)


def test_mixed_natural_evaluation_keeps_axes_separate_and_marks_a_hedge():
    signals = behavior_feedback_clauses(
        "今の具体例から入ってくれた説明が分かりやすかった。話速はちょっと速すぎたかも。"
    )
    assert [(item.facet, item.direction, item.tentative) for item in signals] == [
        ("explanation", "keep", False), ("speech_rate", "less", True),
    ]
    assert not behavior_feedback_clauses("先ほど友達は身振りがちょうどよいと言っていた。")
    assert not behavior_feedback_clauses("今の話速は速すぎなかった。")
    assert not behavior_feedback_clauses("今の話速は速すぎた。早すぎると思った？")
    assert not behavior_feedback_clauses("今の話速は速すぎた。でも話速は遅すぎた。")


def test_auto_adaptation_requires_independent_delivered_feedback_and_can_be_withdrawn(tmp_path):
    path = tmp_path / "everyday-behavior.db"
    feedback = "さっきの話速、ちょっと速すぎた。"
    with_store = PersistentMemoryStore(path)
    try:
        service = ExperienceReflection(with_store)
        for session, delivered, pending in (
            ("auto-01", False, False), ("auto-02", True, True),
            ("auto-03", True, False),
        ):
            view = capture(service, session, feedback, acknowledged=delivered, automatic=True, pending=pending)
            assert not view["policies"] and not view["observations"] and view["automatic"]
            assert not service._sessions[session].turns
            assert service.latest(session) is None
        # A distinct completed delivery in the same session is a separate
        # experience, even when the owner describes both in the same words.
        view = capture(service, "auto-03", feedback, automatic=True)
        only, = view["policies"]
        assert only["automatic"] and only["enabled"] and only["value"] == "少しゆっくり"
        assert all("quote" not in receipt for receipt in view["evidence"])
    finally:
        with_store.close()

    store = PersistentMemoryStore(path)
    try:
        def context(text):
            return build_context(
                DialogueContext(()), text, "balanced", adapt=True,
                guidance_memories=store.active(include_behavior=True),
            )

        assert context("相談：選び方について一緒に考えたい。").speech_speed_percent == 92
        assert context("雑談：昨日見た花について話そう。").speech_speed_percent == 100
        assert context("相談：今回は速く話して。").speech_speed_percent == 108
        service = ExperienceReflection(store)
        session = "auto-05"
        service.behavior.set_automatic(session, True)
        generation = service.capture_generation(session)
        service.record(
            session, uuid4().hex, "相談の話速の学習を取り消して。", "general", generation=generation,
            allow_review=False,
        )
        assert context("相談：選び方について一緒に考えたい。").speech_speed_percent == 100
        with pytest.raises(ValueError, match="stale"):
            store.behavior.rollback(only["id"])
        assert not any(row["enabled"] for row in capture(
            service, "auto-06", feedback, automatic=True,
        )["policies"])
    finally:
        store.close()


def test_tentative_opposition_holds_an_automatic_adjustment():
    store = PersistentMemoryStore.in_memory()
    try:
        service = ExperienceReflection(store)
        for session, feedback in (
            ("hedge-1", "さっきの話速、ちょっと遅すぎたかもしれない。"),
            ("hedge-2", "さっきの話速、ちょっと速すぎた。"),
            ("hedge-3", "さっきの話速、ちょっと速すぎた。"),
        ):
            snapshot = capture(service, session, feedback, automatic=True)
            assert not snapshot["policies"]
        evidence = store.behavior.evidence()
        assert [row.strength for row in evidence] == ["tentative", "clear", "clear"]
        assert [row.direction for row in evidence] == ["more", "less", "less"]
    finally:
        store.close()


def test_current_policy_cannot_be_hidden_behind_inactive_history(monkeypatch):
    store = PersistentMemoryStore.in_memory()
    try:
        target = BehaviorTarget(scene="learning", axis="speech_rate")
        active = SavedBehaviorPolicy("a"*32, target, 0, None, True, True, True)
        inactive = tuple(
            SavedBehaviorPolicy(f"{index:032x}", target, 1, None, False, False, True)
            for index in range(26)
        )
        monkeypatch.setattr(store.behavior, "policies", lambda: (*inactive, active))
        snapshot = ExperienceReflection(store).behavior._snapshot("owner-synthetic")
        assert len(snapshot["policies"]) == 24
        visible = snapshot["policies"][0]
        assert visible["id"] == active.id and visible["enabled"] and visible["revisable"]
        assert snapshot["policies"][1]["id"] == inactive[0].id
    finally:
        store.close()


def test_auto_receipts_apply_multiple_facets_without_a_review_click():
    store = PersistentMemoryStore.in_memory()
    try:
        service = ExperienceReflection(store)
        for session in ("examples-alpha", "examples-bravo"):
            snapshot = capture(service, session, (
                "今の具体例から入ってくれた説明が分かりやすかった。話速は速すぎた。"
            ), scene="learning", automatic=True)
        assert {(row["facet"], row["value"]) for row in snapshot["policies"] if row["enabled"]} == {
            ("explanation", "具体例から"), ("speech_rate", "少しゆっくり"),
        }
        context = build_context(
            DialogueContext(()), "学習：割合の求め方を教えて。", "balanced", adapt=True,
            guidance_memories=store.active(include_behavior=True),
        )
        assert context.approved_opening == "example_first"
        assert context.speech_speed_percent == 92
    finally:
        store.close()


def test_behavior_capacity_can_retire_only_old_automatic_evidence():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    store = PersistentMemoryStore(":memory:", clock=lambda: now)
    try:
        target = BehaviorTarget(scene="learning", axis="speech_rate")
        ref_ids = [uuid4().hex for _ in range(MAX_BEHAVIOR_EVIDENCE + 1)]

        def row(index):
            identifier = ref_ids[index]
            return BehaviorEvidence(
                ref=MemorySourceRef(id=identifier, revision=1, content_hash="a" * 64),
                session_key=identifier, target=target, direction="less", observed_step=1,
                automatic=index > 0,
            )

        epoch = store.behavior.epoch(target)
        for index in range(MAX_BEHAVIOR_EVIDENCE):
            assert store.behavior.save(row(index), epoch=epoch)
        last = row(MAX_BEHAVIOR_EVIDENCE)
        with pytest.raises(ValueError, match="behavior_evidence_limit"):
            store.behavior.save(last, epoch=epoch)
        now += timedelta(days=91)
        assert store.behavior.save(last, epoch=epoch)
        assert store.behavior.evidence(recent=True) == (last,)
        retained = {item.ref.id for item in store.behavior.evidence()}
        assert ref_ids[0] in retained and ref_ids[1] not in retained
        assert len(retained) == MAX_BEHAVIOR_EVIDENCE
    finally:
        store.close()


def test_b_only_receipt_cannot_enter_wider_review_and_pause_rejects_late_ack():
    store = PersistentMemoryStore.in_memory()
    try:
        service = ExperienceReflection(store)
        session = "private-b-window"
        service.behavior.set_automatic(session, True)
        generation = service.capture_generation(session)
        turn = uuid4().hex
        assert not service.record(
            session, turn, "忘れてはいけない合成例", "learning", generation=generation, allow_review=False,
        )
        assert service.report_presentation(session, turn, PresentationReport(displayed=True))
        action(service, session, "pause_automatic")
        assert not service.report_presentation(session, turn, PresentationReport(displayed=True))
        assert not service.record(session, uuid4().hex, "後から始めた振り返り", "learning", generation=generation)
        assert [turn.message for turn in service._sessions[session].turns] == ["後から始めた振り返り"]
    finally:
        store.close()


def test_web_b_opt_in_learns_from_confirmed_api_delivery_without_opening_a_review():
    store = PersistentMemoryStore.in_memory()
    try:
        app = create_app(Settings(provider="mock"), persistent_memory_store=store)
        with TestClient(app) as client:
            def turn(session, message):
                response = client.post("/api/dialogue/stream", json={
                    "session_id": session, "message": message, "auto_learn_behavior": True,
                    "use_persistent_memory": True, "speech_cadence": True, "speech_rate_adaptation": True,
                })
                response.raise_for_status()
                events = [json.loads(line) for line in response.text.splitlines()]
                assert events[-1]["type"] == "complete"
                return events

            for session in ("everyday-behavior-alpha", "everyday-behavior-bravo"):
                answer = turn(session, "相談：展示の順序を一緒に考えたい。")[-1]["response"]
                assert answer["experience_ready"] is False
                endpoint = f"/api/dialogue/sessions/{session}/experience-reflection"
                presentation = f"{endpoint}/{answer['request_id']}/presentation"
                client.post(
                    presentation, json={"speech": "started", "segment": 0, "rate_percent": 96},
                ).raise_for_status()
                client.post(presentation, json={"speech": "completed", "segment": 0}).raise_for_status()
                assert client.post(endpoint, json={"request_id": answer["request_id"]}).status_code == 409
                result = turn(session, "さっきの話速、ちょっと速すぎた。")[-1]["response"]
                assert result["experience_ready"] is False

            applied = turn("everyday-behavior-charlie", "相談：展示の準備に迷っています。")
            assert [event.get("speed_percent") for event in applied if event["type"] == "turn_pacing"] == [92]
    finally:
        store.close()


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
        assert first_view["policies"][0]["previous_value"] is None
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
            assert second_view["policies"][0]["previous_value"] == "少し速め"
            restored = action(service, new_session, "rollback", second)
            assert restored["policies"][0]["value"] == second_view["policies"][0]["previous_value"]
            assert all(row["previous_value"] is None for row in restored["policies"])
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
