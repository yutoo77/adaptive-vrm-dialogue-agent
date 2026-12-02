from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.conversation import DialogueContext
from app.performance import PerformancePlan
from app.scene_direction import SemanticDirection, StageDelivery, StageFocus, StageIntent

MAX_CUES = 3
MAX_BEATS = 2
_PREFIX = re.compile(r'^\s*\{\s*"beats"\s*:\s*')
_END = re.compile(r'[。！？!?\n]+[」』）)】\]〉》”’]*')
_QUOTE_PAIRS = dict(zip("「『（(【[〈《“‘", "」』）)】]〉》”’", strict=True))


class IntervalDirection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: StageIntent
    intensity: float = Field(ge=0, le=.55)
    delivery: StageDelivery
    focus: StageFocus


class ModelSpeechBeat(BaseModel):
    """Compact private model metadata. The public cue carries the observed full text."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    segment_index: int = Field(ge=0, lt=MAX_CUES)
    tail: str = Field(min_length=4, max_length=16)
    direction: IntervalDirection


_BEATS = TypeAdapter(list[ModelSpeechBeat])


class SpeechStageCue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["stage_cue"] = "stage_cue"
    segment_index: int = Field(ge=0, lt=MAX_CUES)
    text: str = Field(min_length=1, max_length=110)
    direction: IntervalDirection


class TimedSemanticDialogueOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The API emits keys in schema order. Only a completed array can become a cue source.
    beats: list[ModelSpeechBeat] = Field(max_length=MAX_BEATS)
    reply: str = Field(min_length=1, max_length=1000)
    performance: PerformancePlan
    direction: SemanticDirection


TIMED_STAGE_INSTRUCTIONS = """\
beatsは、先頭3文のうち演技に意味のある箇所だけ、最大2件を文の順番で。普通の返答なら空で構いません。
segment_indexは0から数えます。括弧の途中では区切りません。tailは該当文の末尾4〜16文字を、句点や閉じ括弧までreplyと完全に同じ文字で。文全体や先頭は不要です。
最初の一文には、具体的な受け止めや提案を一息で言える長さ（日本語で30字程度の目安）で入れます。説明の細部や列挙は次の文に回し、記号だけに読み上げを任せません。意味が欠けるなら文を切らず、相づちだけも先行させません。
静かな相談にはempathy/subdued、試行錯誤にはreflection、原理を伝える重要な文にはexplanation。褒めるだけでなく、何がうれしいかが分かる文でcelebrate。
意外な事実を受け止めるsurpriseと成果を喜ぶcelebrateは区別します。両方が自然なら別々の文に添え、その後の普通の説明には同じ演技を続けません。
例えば「通知と締切は分けて記録しよう。通知は始める合図だから、締切とは別の日でもいいよ。」なら、文0の提案にだけexplanation（tailは「分けて記録しよう。」）を添えられます。内容に合わない例文の模倣はしません。
控えめな反応はintensityを低めにし、同じ種類を繰り返さず、独立した二文に意味の違いがあるときだけ2件にします。深刻な相談では喜びや弾む声より静かに聴きます。
performance/directionは全体の穏やかな基調、beatsは該当の文だけの変化です。beatsがなくても通じる本文にし、演技の記号は読み上げません。"""


class SpeechStageGate:
    """A complete validated array is not enough: each cue must match the closed spoken interval."""

    def __init__(self, context: DialogueContext) -> None:
        self._context = context
        self._raw_prefix = ""
        self._cues: dict[int, ModelSpeechBeat] | None = None
        self._last_direction: IntervalDirection | None = None
        self._pending = ""
        self._emitted = 0
        self._index = 0

    def observe(self, delta: str) -> None:
        if self._cues is not None:
            return
        self._raw_prefix += delta
        match = _PREFIX.match(self._raw_prefix)
        if not match or match.end() == len(self._raw_prefix):
            if len(self._raw_prefix) > 5000:
                self._cues = {}
            return
        try:
            payload, _ = json.JSONDecoder().raw_decode(self._raw_prefix[match.end():])
        except json.JSONDecodeError:
            if len(self._raw_prefix) > 5000:
                self._cues = {}
            return
        try:
            cues = _BEATS.validate_python(payload)
            indices = [item.segment_index for item in cues]
            self._cues = {item.segment_index: item for item in cues} if (
                indices == sorted(set(indices)) and len(cues) <= MAX_BEATS
            ) else {}
        except ValidationError:
            self._cues = {}
        self._raw_prefix = ""

    def emit(self, delta: str, *, flush: bool = False) -> tuple[SpeechStageCue | str, ...]:
        if self._cues is None:
            # Output arrived before any complete leading metadata: do not delay the standard path.
            self._cues = {}
        if not self._cues or self._index >= MAX_CUES:
            value = self._pending[self._emitted:] + delta
            self._pending = ""
            self._emitted = 0
            return (value,) if value else ()
        self._pending += delta
        output: list[SpeechStageCue | str] = []
        while self._pending and self._index < MAX_CUES:
            end = _spoken_boundary(self._pending)
            # Hold only the speech boundary, not the words already safe to display.
            # Look ahead so a following closing quote stays in the same spoken segment.
            if end is None or (end[1] == len(self._pending) and not flush):
                if _utf16_length(self._pending.lstrip()) > 120 or flush:
                    self._cues = {}
                else:
                    visible_until = len(self._pending) if end is None else end[0]
                    if visible_until > self._emitted:
                        output.append(self._pending[self._emitted:visible_until])
                        self._emitted = visible_until
                break
            text, self._pending = self._pending[:end[1]], self._pending[end[1]:]
            spoken = text.strip()
            cue = self._cues.pop(self._index, None)
            if _utf16_length(text.lstrip()) > 120:
                # The browser may already have used a soft boundary. No more reliable indices.
                self._cues = {}
            elif cue is not None and len(spoken) <= 110 and spoken.endswith(cue.tail):
                direction = self._bounded_direction(cue.direction)
                if direction != self._last_direction:
                    output.append(SpeechStageCue(segment_index=cue.segment_index, text=spoken, direction=direction))
                    self._last_direction = direction
            tail = text[self._emitted:]
            self._emitted = 0
            if tail:
                output.append(tail)
            self._index += bool(text.strip())
            if not self._cues:
                break
        if self._pending and (not self._cues or self._index >= MAX_CUES or flush):
            tail = self._pending[self._emitted:]
            if tail:
                output.append(tail)
            self._pending = ""
            self._emitted = 0
        return tuple(output)

    def _bounded_direction(self, direction: IntervalDirection) -> IntervalDirection:
        if self._context.purpose == "consultation" or self._context.declared_state == "tired":
            direction = direction.model_copy(update={
                "intent": direction.intent if direction.intent in {"empathy", "reflection", "serious"} else "serious",
                "delivery": "subdued", "intensity": min(.3, direction.intensity),
            })
        if direction.focus == "shared" and not self._context.visual_description:
            direction = direction.model_copy(update={"focus": "partner"})
        return direction


def _utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def _spoken_boundary(value: str) -> tuple[int, int] | None:
    """Match browser hard boundaries only, including nested Japanese quotes."""
    pending: list[str] = []
    start = 0
    for match in _END.finditer(value):
        # Whitespace alone is not a browser segment either.
        for symbol in value[start:match.end()]:
            if closer := _QUOTE_PAIRS.get(symbol):
                pending.append(closer)
            elif pending and symbol == pending[-1]:
                pending.pop()
        if not pending and value[:match.end()].strip():
            return match.start(), match.end()
        start = match.end()
    return None
