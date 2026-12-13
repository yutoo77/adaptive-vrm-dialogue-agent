from contextlib import closing

from fastapi.testclient import TestClient

from app.config import Settings
from app.context_builder import build_context
from app.conversation import ConversationMemoryStore
from app.living_policy import ProactiveCancel, ProactiveClaim, ProactiveObserved, ProactiveOptions, ProactivePolicy
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore

SESSION = "web_everyday_fixture"
OPTIONS = ProactiveOptions(enabled=True, everyday=True, local_minute=12 * 60, speak=True)


def test_social_opening_uses_explicit_local_opportunity_not_goal_or_external_model() -> None:
    policy = ProactivePolicy()
    for message, scene, turns, opts in (
        ("「ちょっと雑談しよう」と表示して", "casual", 2, OPTIONS),
        ("これ以上、雑談はしない", "casual", 2, OPTIONS),
        ("ちょっと雑談しよう", "casual", 1, OPTIONS),
        ("ちょっと雑談しよう", "consultation", 2, OPTIONS),
        ("ちょっと雑談しよう", "casual", 2, OPTIONS.model_copy(update={"paused": True})),
        ("ちょっと雑談しよう", "casual", 2, OPTIONS.model_copy(update={"local_minute": 23 * 60})),
    ):
        assert policy.decide(
            opts, message, scene, (), turns=turns, has_image=False, session_id=SESSION,
        ).action == "wait"
    offered = policy.decide(OPTIONS, "ちょっと雑談しよう", "casual", (), turns=2, has_image=False, session_id=SESSION)
    assert offered.reason == "everyday" and offered.preview and offered.memory_id is None
    assert offered.speech_offer and offered.display_offer and not offered.plan_offer
    assert policy.decide(
        OPTIONS, "ちょっと雑談しよう", "casual", (), turns=3, has_image=False, session_id=SESSION,
    ).reason == "cooldown"
    open_rest = ProactivePolicy().decide(
        OPTIONS, "ようやく一息つけた。", "general", (), turns=2, has_image=False, session_id=SESSION,
    )
    assert open_rest.reason == "everyday" and open_rest.preview != offered.preview


def test_claim_and_delivery_do_not_acknowledge_audio_and_interruption_discards_offer() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        policy = ProactivePolicy(cooldown_seconds=0)
        offered = policy.decide(
            OPTIONS, "ひと息つこう", "casual", (), turns=2, has_image=False, session_id=SESSION, now=0,
        )
        claim = ProactiveClaim(offer=offered.speech_offer, session_id=SESSION, options=OPTIONS)
        receipt = ProactiveObserved(**claim.model_dump(), modality="speech")
        assert not policy.observe(receipt, store, now=1)
        assert policy.claim(claim, store, now=2) == offered.preview
        assert not policy.observe(receipt, store, now=2)
        assert policy.deliver(claim, store, now=3)
        assert not policy.observe(receipt.model_copy(update={"session_id": "different_session"}), store, now=4)
        accepted = policy.observe(receipt, store, now=4)
        assert accepted and accepted.event and accepted.event.text == offered.preview
        assert not policy.observe(receipt, store, now=5)
        offered = policy.decide(
            OPTIONS, "ひと息つこう", "casual", (), turns=3, has_image=False, session_id=SESSION, now=126,
        )
        claim = ProactiveClaim(offer=offered.speech_offer, session_id=SESSION, options=OPTIONS)
        assert policy.claim(claim, store, now=127)
        assert policy.deliver(claim, store, now=128)
        policy.interfere()
        assert not policy.observe(ProactiveObserved(**claim.model_dump(), modality="speech"), store, now=129)


def test_an_already_delivered_memory_backed_voice_keeps_its_dependency() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        record, _ = store.create("青い栞の作業", facet="goal", timeline=MemoryTimeline(topic="栞"))
        policy = ProactivePolicy()
        offered = policy.decide(
            OPTIONS, "栞は一区切り", "casual", (record,), turns=2, has_image=False, session_id=SESSION, now=0,
        )
        claim = ProactiveClaim(offer=offered.speech_offer, session_id=SESSION, options=OPTIONS)
        assert policy.claim(claim, store, now=1)
        assert policy.deliver(claim, store, now=2)
        accepted = policy.observe(ProactiveObserved(**claim.model_dump(), modality="speech"), store, now=3)
        assert accepted and accepted.event
        history = ConversationMemoryStore()
        history.append_turn(SESSION, "栞は一区切り", "よかったね。")
        assert history.append_initiative(
            SESSION, accepted.event.delivery_id, accepted.event.text, accepted.event.dependencies,
        )
        assert any(row.source == "initiative" for row in history.context(
            SESSION, memory_versions={record.id: (record.revision, record.content_hash)},
        ).recent_messages)
        store.update(record.id, "緑の栞の作業", expected_revision=record.revision)
        assert not any(row.source == "initiative" for row in history.context(
            SESSION, memory_versions={row.id: (row.revision, row.content_hash) for row in store.active()},
        ).recent_messages)


def test_visible_social_question_enters_only_its_session_after_a_valid_receipt() -> None:
    history = ConversationMemoryStore()
    with closing(PersistentMemoryStore.in_memory()) as store, TestClient(create_app(
        settings=Settings(provider="mock"), persistent_memory_store=store, conversation_store=history,
    )) as client:
        def chat(message: str, sid: str = SESSION):
            reply = client.post("/api/dialogue", json={"session_id": sid, "message": message,
                                                      "proactive": OPTIONS.model_dump()})
            reply.raise_for_status()
            return reply.json()

        chat("こんにちは")
        offer = chat("ちょっと雑談しよう")["proactive"]
        assert offer["reason"] == "everyday"
        assert not any(row.source == "initiative" for row in history.context(SESSION).recent_messages)
        request = {"session_id": SESSION, "offer": offer["display_offer"], "modality": "display",
                   "options": OPTIONS.model_dump()}
        assert client.post("/api/proactive/heard", json=request).status_code == 204
        assert client.post("/api/proactive/heard", json=request).status_code == 409
        assert "心に残ったこと" not in chat("うん、星空かな", "other_session_unrelated")["reply"]
        assert "心に残ったこと" in chat("うん、星空かな")["reply"]
        assert "心に残ったこと" not in chat("うん、もういいよ")["reply"]
        chat("次の棚も見よう。")
        transcript = history.context(SESSION).recent_messages
        assert [row.source for row in transcript].count("initiative") == 1
        assert transcript[4].content == offer["preview"] and transcript[4].source == "initiative"
        assert not any(row.source == "initiative" for row in history.context("other_session_unrelated").recent_messages)
        assert history.reset(SESSION) == 5
        assert not history.context(SESSION).recent_messages
        assert not store.list()


def test_candidate_cancel_retries_without_spending_visible_cadence_and_two_receipts_share_one_event() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        policy = ProactivePolicy()
        def offer(at: float):
            return policy.decide(OPTIONS, "ちょっと雑談しよう", "casual", (), turns=2,
                                 has_image=False, session_id=SESSION, now=at)

        abandoned = offer(100)
        assert abandoned.display_offer
        policy.cancel(ProactiveCancel(offer=abandoned.display_offer, session_id=SESSION))
        assert offer(101).reason == "cooldown"  # Short churn guard, not the social interval.
        renewed = offer(109)
        assert renewed.display_offer and renewed.speech_offer
        assert policy.observe(ProactiveObserved(
            offer=abandoned.display_offer, session_id=SESSION, modality="display", options=OPTIONS,
        ), store, now=110) is None
        display = policy.observe(ProactiveObserved(
            offer=renewed.display_offer, session_id=SESSION, modality="display", options=OPTIONS,
        ), store, now=111)
        assert display and display.event
        voice = ProactiveClaim(offer=renewed.speech_offer, session_id=SESSION, options=OPTIONS)
        assert policy.claim(voice, store, now=112)
        assert policy.deliver(voice, store, now=113)
        speech = policy.observe(ProactiveObserved(**voice.model_dump(), modality="speech"), store, now=114)
        assert speech and speech.event is None
        assert offer(1310).reason == "cooldown"  # Relative to display at 111, not candidate at 109.
        assert offer(1312).action == "suggest"  # Relative to first delivery, not duplicate voice at 114.


def test_initiative_stays_in_budgeted_history_then_expires_with_its_turn() -> None:
    history = ConversationMemoryStore(max_turns=3)
    history.append_turn(SESSION, "揺れる盆栽を眺めていた。", "窓を開けたんだね。")
    assert history.append_initiative(SESSION, "receipt-one", "鉢の話をもう少し聞かせてもらおうかな。", ())
    assert not history.append_initiative(SESSION, "receipt-one", "遅れて届いた重複", ())
    immediate = build_context(history.context(SESSION), "うん", "balanced", adapt=True)
    assert immediate.immediate_initiative == "鉢の話をもう少し聞かせてもらおうかな。"
    history.append_turn(SESSION, "土を替える時期なんだ。", "そうなんだ。")
    history.append_turn(SESSION, "ベランダに戻ったよ。", "風も通りそうだね。")
    later = build_context(history.context(SESSION), "鉢について何を聞こうとしてたっけ？", "balanced", adapt=True)
    assert later.immediate_initiative is None
    assert [row.source for row in later.recent_messages].count("initiative") == 1
    history.append_turn(SESSION, "新しい話に移るね。", "うん、聞かせて。")
    assert not any(row.source == "initiative" for row in history.context(SESSION).recent_messages)
    assert "もう少し聞かせて" not in (history.summary(SESSION) or "")
