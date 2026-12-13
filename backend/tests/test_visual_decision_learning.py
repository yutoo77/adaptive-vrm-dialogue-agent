import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.persistent_memory import MemoryRevisionError, PersistentMemoryStore
from app.vision import ObservedObject, VisualObservation
from app.visual_decision_learning import LocalOllamaVisualDecision, VisualDecisionAssessment, VisualQuote

_IMAGE = bytes.fromhex("ffd8 ffc0000b 08 00c0 0100 01 011100 ffd9")
_SESSION = "synthetic-visual-decision"
_SCOPE = "00000000-0000-4000-8000-000000000001"
_OBSERVATION = "00000000-0000-4000-8000-000000000002"
_CHOSEN = "こっちの方が落ち着いた感じでいいね。これにしよう。"
_REASON = "窓のそばでも反射しにくいから、これがいいんだ。"
_ALTERNATIVE = "左のほうは窓のそばでも反射しにくいから候補に残してたよ。"
_QUESTION = "窓のそばでも反射しにくいから、っていうのはしずくの推測？"


class _FixtureVision:
    model = "fixture-observer"

    async def observe(self, image: bytes) -> VisualObservation:
        assert image == _IMAGE
        return VisualObservation(description="本文には個別の観測説明がある", visibility="visible", objects=[
            ObservedObject(label="札", color="白", position="left"),
            ObservedObject(label="札", color="紺", position="right"),
        ])


class _FixtureInterpreter:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.requests: list[dict[str, object]] = []
        self.called = asyncio.Event()
        self.release = asyncio.Event()

    async def assess(self, data: dict[str, object]) -> VisualDecisionAssessment:
        self.requests.append(data)
        self.called.set()
        if self.mode == "revoked":
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                await self.release.wait()
        owner_turns = data["owner_turns"]
        assert isinstance(owner_turns, list)
        if owner_turns[-1]["text"] in {_REASON, _ALTERNATIVE, _QUESTION}:
            return VisualDecisionAssessment(
                action="add_reason", statement=(
                    None if self.mode in {
                        "supplement", "implicit_other", "explicit_other", "omitted_other", "partial_question",
                    } else
                    VisualQuote(turn=0, text="これにしよう") if self.mode == "original_statement" else
                    VisualQuote(turn=len(owner_turns) - 1, text=_REASON)
                ),
                reference=VisualQuote(turn=1, text="左") if self.mode == "explicit_other" else None,
                reason=VisualQuote(
                    turn=len(owner_turns) - 1,
                    text=_CHOSEN if self.mode == "replayed_quote" else "窓のそばでも反射しにくいから",
                ),
                topic=None,
            )
        return VisualDecisionAssessment(
            action="wait" if self.mode == "tentative" else "commit",
            statement=(
                None if self.mode in {"focused_binary", "focus_question"}
                else VisualQuote(turn=0, text="これにしよう" if self.mode != "invented" else "これに決めよう")
            ),
            reason=None, topic=None, reference=(
                VisualQuote(turn=0, text={"color": "紺", "wrong_target": "左"}.get(self.mode, "右"))
                if self.mode in {"right", "color", "wrong_target", "implicit_other", "omitted_other"} else None
            ),
        )


@pytest.mark.parametrize(
    "mode", [
        "accepted", "right", "color", "focused_binary", "focus_question", "ambiguous",
        "invented", "forged", "wrong_target", "tentative", "revoked",
        "supplement", "original_statement", "implicit_other", "explicit_other", "omitted_other", "replayed_quote",
        "partial_question",
    ],
)
def test_actual_fastapi_share_scope_and_local_decision_writer(tmp_path: Path, mode: str) -> None:
    async def exercise() -> None:
        store = PersistentMemoryStore(tmp_path / "only-synthetic.sqlite3")
        interpreter = _FixtureInterpreter(mode)
        app = create_app(
            Settings(), persistent_memory_store=store, vision_provider=_FixtureVision(),
            visual_decision_interpreter=interpreter,
        )
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
        ) as client:
            observed = await client.post("/api/vision/observe", content=_IMAGE, headers={"Content-Type": "image/jpeg"})
            assert observed.is_success
            objects = observed.json()["objects"]
            if mode == "forged":
                objects[1]["color"] = "黄色"  # Not part of the server's signed observation.
            visual = {
                "observation_id": _OBSERVATION, "observation_source": "local",
                "receipt": observed.headers["X-Adaptive-Vision-Receipt"], "objects": objects,
                **({} if mode in {"ambiguous", "right", "color", "omitted_other"} else {
                    "selected_index": 0 if mode == "implicit_other" else 1,
                }),
            }

            async def say(message: str) -> None:
                result = await client.post("/api/dialogue/stream", json={
                    "session_id": _SESSION, "message": message, "auto_learn_memory": True,
                    "shared_learning_target": _SCOPE, "shared_learning_visual": visual,
                })
                assert result.is_success and '"type":"complete"' in result.text.replace(" ", "")

            utterance = {
                "right": "右にある候補、デスクの端ならこれにしよう。",
                "implicit_other": "右にある候補、デスクの端ならこれにしよう。",
                "omitted_other": "右にある候補、デスクの端ならこれにしよう。",
                "color": "紺の方が見やすいね。これにしよう。",
                "focus_question": "これにしたらどうなる？",
            }.get(mode, _CHOSEN)
            await say(utterance)
            if mode != "forged":
                async with asyncio.timeout(2):
                    await interpreter.called.wait()
                assert interpreter.requests[0].keys() == {
                    "candidates", "owner_turns", "has_selected_target", "choice_already_saved", "saved_has_reason",
                }
                assert interpreter.requests[0]["owner_turns"] == [{"turn": 0, "text": utterance}]
            if mode == "revoked":
                end = await client.delete(
                    f"/api/dialogue/sessions/{_SESSION}/semantic-memory?shared_learning_target={_SCOPE}",
                )
                assert end.status_code == 204
                interpreter.release.set()
                await say(_CHOSEN)
            await asyncio.sleep(.02)
            if mode not in {
                "accepted", "right", "color", "focused_binary", "supplement", "original_statement", "implicit_other",
                "explicit_other", "omitted_other", "replayed_quote", "partial_question",
            }:
                assert not store.list()
                assert len(interpreter.requests) == (0 if mode == "forged" else 1)
                return
            original, = store.list()
            assert "右の候補（観測上：紺・札）" in original.content
            assert original.automatic_evidence is not None
            assert original.automatic_evidence.decision_provenance == "local_visual_grounded"
            assert [signal.quote for signal in original.automatic_evidence.signals] == [
                utterance if mode == "focused_binary" else "これにしよう"
            ]
            if mode in {"implicit_other", "explicit_other", "omitted_other", "replayed_quote", "partial_question"}:
                # A model may quote a question as if it were the owner's own
                # explanation, reuse old evidence or cite the wrong option.
                interpreter.called.clear()
                if mode == "partial_question":
                    await say(_QUESTION)
                else:
                    await say(_ALTERNATIVE if mode in {"explicit_other", "omitted_other"} else _REASON)
                async with asyncio.timeout(2):
                    await interpreter.called.wait()
                unchanged, = store.list()
                assert (unchanged.revision, unchanged.content) == (original.revision, original.content)
                return
            if mode not in {"accepted", "supplement", "original_statement"}:
                return
            await say(_REASON)
            async with asyncio.timeout(2):
                while store.list()[0].revision == original.revision:
                    await asyncio.sleep(.02)
            updated, = store.list()
            assert updated.timeline.occurred_at == original.timeline.occurred_at
            assert "本人が確認した理由：窓のそばでも反射しにくいから" in updated.content
            assert updated.id == original.id and updated.revision == original.revision + 1
            assert updated.automatic_evidence is not None
            assert original.automatic_evidence.signals[0] in updated.automatic_evidence.signals
            assert any(s.request_id != original.automatic_evidence.signals[0].request_id
                       for s in updated.automatic_evidence.signals)

            enabled = store.update(
                updated.id, "記憶を本人が編集", timeline=MemoryTimeline(), expected_revision=updated.revision,
            )
            assert enabled is not None and enabled.automatic_evidence is not None
            assert enabled.automatic_evidence.decision_provenance == "local_visual_grounded"
            assert not enabled.automatic_evidence.signals
            other, _ = store.create("別の本人メモ")
            with pytest.raises(MemoryRevisionError):
                store.consolidation_sources((enabled.id, other.id))
            assert store.set_enabled(enabled.id, False) is not None
            restored = store.set_enabled(enabled.id, True)
            assert restored and restored.automatic_evidence == enabled.automatic_evidence

    asyncio.run(exercise())


@pytest.mark.parametrize("relation", ["理由", "該当なし"])
def test_local_reason_supplement_has_no_second_target_or_earlier_turn_authority(relation: str) -> None:
    async def exercise() -> None:
        def respond(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{
                    "name": "test:latest", "digest": "b" * 64, "size": 128_000_000,
                }]})
            payload = json.loads(req.content)
            assert set(payload["format"]["properties"]) == {"relation", "quote"}
            assert json.loads(payload["messages"][1]["content"]) == {
                "決定時の本人の言葉": _CHOSEN, "最新発言": _REASON,
            }
            answer = json.dumps({"relation": relation, "quote": "窓のそばでも反射しにくいから"})
            return httpx.Response(200, json={"message": {"content": answer}, "done_reason": "stop"})

        model = LocalOllamaVisualDecision("test", "http://127.0.0.1:11434", transport=httpx.MockTransport(respond))
        assessment = await model.assess({
            "owner_turns": [{"turn": 0, "text": "別件"}, {"turn": 1, "text": _REASON}],
            "choice_already_saved": True, "saved_has_reason": False, "saved_statement": _CHOSEN,
        })
        if relation == "理由":
            assert assessment is not None and assessment.action == "add_reason"
            assert assessment.reason == VisualQuote(turn=1, text="窓のそばでも反射しにくいから")
        else:
            assert assessment is None

    asyncio.run(exercise())


def test_loopback_transport_rejects_remote_models_before_passing_owner_text() -> None:
    async def exercise() -> None:
        def response(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api/tags"
            return httpx.Response(200, json={"models": [{
                "name": "test:latest", "digest": "a" * 64, "size": 4_000_000_000, "remote_host": "remote.invalid",
            }]})

        with pytest.raises(ValueError):
            LocalOllamaVisualDecision("test", "http://remote.invalid:11434")
        model = LocalOllamaVisualDecision("test", "http://127.0.0.1:11434", transport=httpx.MockTransport(response))
        assert await model.assess({"owner_turns": ["これは送ってはいけない。"]}) is None

    asyncio.run(exercise())
