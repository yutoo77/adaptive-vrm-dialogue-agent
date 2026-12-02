from __future__ import annotations

import json

import pytest

from app.conversation import DialogueContext
from app.speech_stage import SpeechStageCue, SpeechStageGate, TimedSemanticDialogueOutput


def _beat(index: int, tail: str, intent: str = "explanation", **direction: object) -> dict[str, object]:
    return {
        "segment_index": index,
        "tail": tail,
        "direction": {"intent": intent, "intensity": .4, "delivery": "steady", "focus": "partner", **direction},
    }


def _stage(*beats: dict[str, object], context: DialogueContext | None = None) -> SpeechStageGate:
    gate = SpeechStageGate(context or DialogueContext(()))
    for character in json.dumps({"beats": beats}, ensure_ascii=False):
        gate.observe(character)
    return gate


@pytest.mark.parametrize("chunk_size", [1, 2, 7, 500])
def test_beats_land_before_actual_spoken_boundaries_without_duplicating_text(chunk_size: int) -> None:
    first = "えっ、応募が2,130件もあったの？"
    second = "その中で選ばれたのは、積み上げてきた工夫が届いたんだね。"
    reply = f"{first}{second}今日はゆっくり休めるといいな。"
    gate = _stage(_beat(0, "件もあったの？", "surprise"), _beat(1, "工夫が届いたんだね。", "celebrate"))
    events = []
    for index in range(0, len(reply), chunk_size):
        events.extend(gate.emit(reply[index:index + chunk_size]))
    events.extend(gate.emit("", flush=True))
    assert "".join(value for value in events if isinstance(value, str)) == reply
    cues = [value for value in events if isinstance(value, SpeechStageCue)]
    assert [(cue.segment_index, cue.text, cue.direction.intent) for cue in cues] == [
        (0, first, "surprise"), (1, second, "celebrate"),
    ]
    for cue in cues:
        next_delta = events[events.index(cue) + 1]
        assert isinstance(next_delta, str) and next_delta.endswith(cue.text[-1:])


def test_nested_quotation_holds_stage_for_the_spoken_interval_not_its_interior_punctuation() -> None:
    first = "「2,130円！ でも『税込かな？ もう一度見よう』と迷ったよ」と聞いたんだね。"
    gate = _stage(_beat(0, "聞いたんだね。", "empathy"))
    fragments = ("「2,130円！", " でも『税込かな？", " もう一度見よう』と迷ったよ」", "と聞いたんだね。", "次は")
    before = [event for delta in fragments[:-1] for event in gate.emit(delta)]
    assert all(isinstance(event, str) for event in before)
    assert "".join(before) == first[:-1]
    events = gate.emit(fragments[-1])
    assert isinstance(events[0], SpeechStageCue) and events[0].text == first
    assert events[1:] == ("。", "次は")


@pytest.mark.parametrize("beats", [
    [],
    [_beat(0, "一致しない。")],
    [_beat(0, "準備はできた。"), _beat(0, "準備はできた。")],
    [_beat(1, "次の文です。"), _beat(0, "準備はできた。")],
    [_beat(0, "準備はできた。", intensity=99)],
])
def test_invalid_or_absent_beats_never_generate_replacement_actions(beats: list[dict[str, object]]) -> None:
    text = "準備はできた。次の文です。"
    gate = _stage(*beats)
    events = (*gate.emit(text), *gate.emit("", flush=True))
    assert all(isinstance(event, str) for event in events)
    assert "".join(events) == text


def test_long_sentence_cannot_shift_a_model_beat_onto_the_wrong_browser_interval() -> None:
    text = "説明と例です、" * 24 + "次の文ですよ。今度は違う話。"
    gate = _stage(_beat(0, "次の文ですよ。"), _beat(1, "今度は違う話。"))
    events = (*gate.emit(text), *gate.emit("", flush=True))
    assert all(isinstance(event, str) for event in events)
    assert "".join(events) == text


def test_consultation_keeps_quiet_variety_without_repeating_the_same_direction() -> None:
    first = "大切だったものだし、すぐ整理しなくていいよ。"
    second = "もし話せそうなら、何が気になるか一緒に考えよう。"
    context = DialogueContext((), purpose="consultation")
    for second_intent, expected in [("empathy", ["empathy"]), ("reflection", ["empathy", "reflection"])]:
        gate = _stage(
            _beat(0, "整理しなくていいよ。", "empathy", focus="shared", delivery="animated"),
            _beat(1, "一緒に考えよう。", second_intent),
            context=context,
        )
        cues = [event for event in gate.emit(first + second, flush=True) if isinstance(event, SpeechStageCue)]
        assert [cue.direction.intent for cue in cues] == expected
        assert all(cue.direction.intensity == .3 and cue.direction.delivery == "subdued"
                   and cue.direction.focus == "partner" for cue in cues)


def test_schema_keeps_bounded_metadata_ahead_of_the_single_reply() -> None:
    schema = TimedSemanticDialogueOutput.model_json_schema()
    assert list(schema["properties"]) == ["beats", "reply", "performance", "direction"]
    properties = schema["$defs"]["ModelSpeechBeat"]["properties"]
    assert "text" not in properties and properties["tail"]["maxLength"] == 16
    assert schema["properties"]["beats"]["maxItems"] == 2
