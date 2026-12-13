from __future__ import annotations

import asyncio

import pytest

from app.conversation import ConversationMessage
from app.living_policy import ProactiveClaim, ProactiveObserved
from app.proactive_planner import everyday_line
from app.speech import SpeechRateAdjustment
from tests.test_proactive_planning import OPTIONS, SESSION, _begin, _fixture

LINE = "こうしてとりとめなく話せる時間、わたしはけっこう好きだよ。"
OPTS = OPTIONS.model_copy(update={"everyday": True})


def test_generated_voice_without_a_memory_reaches_context_only_after_delivery():
    async def run():
        store, _, planner, budget, policy = _fixture(intent="continue_topic", index=None, spoken_line=LINE)
        request = _begin(policy, opts=OPTS, message="今日は予定を決めずに、のんびりしていたいな。", style="concise")
        assert policy.poll(request, store).action == "pending"
        await planner.entered.wait()
        result = policy.poll(request, store)
        assert result.verify_display and result.preview is None and result.speech_offer and result.display_offer
        assert planner.inputs[0].sources == () and planner.inputs[0].style == "concise"
        assert len(budget.reserved) == 1
        voice = ProactiveClaim(offer=result.speech_offer, session_id=SESSION, options=OPTS)
        assert policy.claim(voice, store) == LINE
        speech = ProactiveObserved(**voice.model_dump(), modality="speech")
        assert not policy.observe(speech, store)
        assert policy.deliver(voice, store)
        receipt = policy.observe(speech, store)
        assert receipt and receipt.event and receipt.event.text == LINE
        assert not policy.observe(speech, store)
        # A second generation with only punctuation changes is still a duplicate.
        planner.choice = planner.choice.model_copy(update={"spoken_line": LINE.rstrip("。")})
        again = _begin(policy, opts=OPTS)
        assert policy.poll(again, store).action == "pending"
        await asyncio.sleep(0)
        assert policy.poll(again, store).reason == "model_not_deliverable"
        await policy.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("withdraw", ["revision", "memory_opt_out", "external_opt_out", "other_client", None])
def test_generated_display_rechecks_versions_and_requires_paint_receipt(withdraw):
    async def run():
        store, item, planner, _, policy = _fixture(
            action="show", intent="continue_topic", spoken_line="灯籠模型の話、いいね。",
        )
        request = _begin(policy, item, opts=OPTS)
        assert policy.poll(request, store).action == "pending"
        await planner.entered.wait()
        result = policy.poll(request, store)
        assert result.display_offer and result.preview is None and result.verify_display
        claim = request.model_copy(update={"offer": result.display_offer})
        receipt = ProactiveObserved(**claim.model_dump(), modality="display")
        assert not policy.observe(receipt, store)
        if withdraw == "revision":
            store.update(item.id, "模型の計画は取り消しました。", expected_revision=item.revision)
        elif withdraw == "other_client":
            policy.interfere_other_client("desktop")
        elif withdraw:
            option = "use_memory" if withdraw == "memory_opt_out" else "model_planning"
            claim = claim.model_copy(update={"options": OPTS.model_copy(update={option: False})})
        presented = policy.present(claim, store)
        if withdraw is None:
            assert presented and presented.preview == "灯籠模型の話、いいね。"
            assert not policy.present(claim, store)
            accepted = policy.observe(receipt, store)
            assert accepted and accepted.event
            assert accepted.event.dependencies == ((item.id, item.revision, item.content_hash),)
        else:
            assert presented is None and not policy.observe(receipt, store)
        await policy.aclose()

    asyncio.run(run())


def test_quiet_gap_cannot_reserve_before_opening_and_opt_out_retires_it():
    async def run():
        store, _, planner, budget, policy = _fixture(action="wait", intent=None, index=None, spoken_line=None)
        idle = OPTS.model_copy(update={"quiet_gap": True})
        request = _begin(policy, opts=idle, now=100)
        pending = policy.poll(request, store, now=101)
        assert pending.quiet_gap and pending.retry_after_ms == 29_000 and not budget.reserved
        revoked = request.model_copy(update={"options": OPTS})
        assert policy.poll(revoked, store, now=129).reason == "quiet"
        assert policy.poll(request, store, now=130).reason == "stale"
        assert not planner.inputs and not budget.reserved
        next_idle = _begin(policy, opts=idle, now=170)
        assert policy.poll(next_idle, store, now=200).reason == "model_pending"
        await planner.entered.wait()
        assert planner.inputs[0].opportunity == "quiet_gap"
        assert policy.poll(next_idle, store, now=201).reason == "model_wait"
        assert len(budget.reserved) == 1
        await policy.aclose()

    asyncio.run(run())


def test_voice_rate_follows_bounded_guidance_and_cannot_outlive_its_memory():
    async def run():
        store, item, planner, _, policy = _fixture(intent="continue_topic", index=None, spoken_line=LINE)
        rate = SpeechRateAdjustment(percent=92, source="approved")
        request = _begin(policy, opts=OPTS, rate=rate,
                         transcript_dependencies=((item.id, item.revision, item.content_hash),))
        assert policy.poll(request, store).action == "pending"
        await planner.entered.wait()
        offer = policy.poll(request, store)
        claim = ProactiveClaim(offer=offer.speech_offer, session_id=SESSION, options=OPTS)
        assert policy.claim(claim, store) == LINE and policy.delivery_rate(claim.offer) == rate
        assert store.delete(item.id)
        assert not policy.deliver(claim, store)
        assert policy.observe(ProactiveObserved(**claim.model_dump(), modality="speech"), store) is None
        await policy.aclose()

    asyncio.run(run())


def test_everyday_line_is_natural_but_does_not_bypass_presentation_constraints():
    assert everyday_line(LINE, None) == LINE
    for text in ("押してごらん、そのボタン。", "ここを見てね https://example.org",
                 "昨日は18人だったね。", LINE + "\n二行目"):
        assert everyday_line(text, None) is None
    assert everyday_line(LINE, "別の話題") is None


def test_modern_consultation_reaches_the_model_with_only_eligible_history():
    async def run():
        store, item, planner, budget, policy = _fixture(action="wait", intent=None, index=None, blocked=True)
        dependency = (item.id, item.revision, item.content_hash)
        recent = (
            ConversationMessage("user", "これは共有許可の前だった。"),
            ConversationMessage("assistant", "前の応答。"),
            ConversationMessage("user", "参考にしたいのは使い勝手です。", initiative_shareable=True),
            ConversationMessage("assistant", "分かりやすさを優先しよう。", (dependency,), initiative_shareable=True),
            ConversationMessage("assistant", "前の自発内容。", source="initiative"),
            ConversationMessage("user", "今見せている絵は秘密の絵。", visual_scope="image", initiative_shareable=True),
            ConversationMessage("assistant", "色は黄色に見えるよ。", visual_scope="image", initiative_shareable=True),
            ConversationMessage("user", "候補は置いてひと呼吸入れたいな。", initiative_shareable=True),
            ConversationMessage("assistant", "許可されなかった文脈を反映した応答。"),
        )
        stopped = policy.decide(OPTS, "今は静かにして。", "consultation", (), has_image=False,
                                turns=2, session_id=SESSION, reply="うん。", recent=recent)
        assert stopped.reason == "quiet"
        request = _begin(
            policy, opts=OPTS, scene="consultation", message="この相談の続きを決めかねてる。", recent=recent,
        )
        assert policy.poll(request, store).action == "pending"
        await planner.entered.wait()
        wire = planner.inputs[0].to_wire()
        assert "この相談" in wire and "使い勝手" in wire and "ひと呼吸" in wire
        assert planner.inputs[0].recent_dialogue[-1].reply is None
        assert all(private not in wire for private in ("許可の前", "秘密の絵", "黄色", "自発内容", "許可されなかった"))
        assert len(budget.reserved) == 1
        store.update(item.id, "根拠はもう使わない。", expected_revision=item.revision)
        assert policy.poll(request, store).reason == "stale"
        await policy.aclose()
        store.close()

    asyncio.run(run())
