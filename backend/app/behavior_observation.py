"""Turn-local attribution: a client receipt is not an owner evaluation."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.adaptive_contract import Scene
from app.adaptive_policy import former_feedback, may_reflect, transient_feedback
from app.experience_evidence import ExperiencePresentation

BehaviorFacet = Literal["explanation", "speech_rate", "cadence", "motion"]
BehaviorDirection = Literal["less", "more", "keep", "unclear"]
_PAST = re.compile(r"さっき|今の|今しがた|直前|いまの|先ほど|いま聞いた|その(?:例|たとえ|説明|身振り|間合い)")
_REPORTED = re.compile(r"(?:他の人|友達|友人|彼女|彼|先生)(?:が|は|の)|と言って(?:た|いた|いる)|らしい|仮に|例えば")
_UNCERTAIN = re.compile(r"かも(?:しれない)?|(?:とは|と)思わな|(?:良|よ)くな(?:い|かった)|聞こえな")
_HEDGE = re.compile(r"かも(?:しれない|しれません)?|(?:という|な)?気が(?:します|する)")
_NEGATED_COMPARISON = re.compile(
    r"(?:すぎ|過ぎ)(?:ない|なかった|なく)|大げさ(?:じゃ|では|で)な|(?:なら|だったら)よかった"
)
_POSITIVE = re.compile(
    r"ちょうど(?:い|良)|分かりやす|わかりやす|理解(?:でき|しやす)|腑に落ち|助かった|よかった|良かった|馴染んだ"
    r"|(?:安心して|落ち着いて)(?:聞け|話せ|相談でき)"
)
_EXAMPLE = re.compile(r"具体例|たとえ(?:話)?|比喩|事例|身近な例|その例")
_CONCEPT = re.compile(r"原理|仕組み|全体像|定義")
_SUBSTANCE = re.compile(r"(?:出発点|最初|冒頭|先に|から入|から始め|から説明|おかげ|で理解|が分か)")
_EXPLANATION_NEGATIVE = re.compile(r"分かり(?:にく|づら)|わかり(?:にく|づら)|理解し(?:にく|づら)|混乱した")
_SPEED = re.compile(
    r"話速|早口|声(?:の)?(?:速|早|遅)|読み上げ|話す(?:ペース|速さ|速度)|話し方.{0,4}(?:速|遅)|(?:速|早|遅)すぎ"
)
_CADENCE = re.compile(r"間合い|文間|文と文|文の間|間隔|一呼吸")
_MOTION = re.compile(r"仕草|しぐさ|身振り|手振り|手ぶり|ジェスチャー|姿勢|(?:体|身体)の動き")
_MORE_SPEED = re.compile(r"少し速|もう少し(?:速|早)|遅すぎ|もう一段速|速い方が")
_LESS_SPEED = re.compile(r"ゆっくり.{0,4}(?:方|だと|のが)|速すぎ|早すぎ|早口すぎ|もう少し遅")
_MORE_GAP = re.compile(r"短すぎ|もう少し.{0,4}(?:空け|あけ|長)|長め.{0,4}(?:方|だと|のが)|間が足りな")
_LESS_GAP = re.compile(r"長すぎ|もう少し.{0,5}(?:詰め|短)|短め.{0,4}(?:方|だと|のが)|空きすぎ")
_LONG_PRIOR_CADENCE = re.compile(
    r"(?:さっき|先ほど|直前|今しがた|今|いま)(?:は|の)?[、，\s]*"
    r"(?:文間|文と文の間|文の間)(?:は|が)[、，\s]*(?:少し|ちょっと)?長かった(?:です|ね|よ)?[。！!]*"
)
_MORE_MOTION = re.compile(r"物足りな|少なすぎ|もっと.{0,6}(?:増|動|大き)|もう少し.{0,6}(?:増|大き)")
_LESS_MOTION = re.compile(r"大げさ|大きすぎ|多すぎ|気が散|控えめ.{0,6}(?:方|だと|のが)")

_EXAMPLE_OPEN = re.compile(
    r"たとえば|例えば|例(?:から|として|を考|で考)|と(?:想像|仮定)し|にたとえ|考えてみよう|思い浮かべ"
)
_CONCEPT_OPEN = re.compile(
    r"とは[、，,]|とは.{1,30}(?:こと|仕組み|指す)|と(?:いう|は).{0,20}(?:意味|仕組み)"
    r"|定義|原理|指します|ということ|全体像|"
    r"(?:全体|仕組み|構成|大枠)(?:は|を).{0,32}(?:分ける|から成|段階|層|要素)"
)
_OPENING_ACK = re.compile(
    r"(?:うん|もちろん|いいね|いいよ|了解|大丈夫|そうだね)"
    r"(?:[、，]\s*(?:一緒に)?(?:順番に|ひとつずつ|一つずつ|ゆっくり)?"
    r"(?:見てみ|見てい|考え|整理し)(?:よう|こう)(?:か|ね)?)?[。！!]*"
)


@dataclass(frozen=True, slots=True)
class FeedbackSignal:
    facet: BehaviorFacet
    direction: BehaviorDirection
    quote: str
    explanation_step: int | None = None
    tentative: bool = False


def explicit_behavior_feedback(message: str) -> FeedbackSignal | None:
    """Resolve only attributable, single-facet comparisons in an owner's own words."""
    text = message.strip()
    if (
        not 6 <= len(text) <= 240 or not _PAST.search(text) or _REPORTED.search(text)
        or not may_reflect(text) or transient_feedback(text) or former_feedback(text)
        or _UNCERTAIN.search(text) or _NEGATED_COMPARISON.search(text)
        or re.search(r"[「『」』]|(?:もし|としたら|ならば)|(?:今後|これから)の", text)
    ):
        return None
    return _one_feedback(text)


def _one_feedback(text: str, *, tentative: bool = False) -> FeedbackSignal | None:
    facets: list[tuple[BehaviorFacet, re.Pattern[str], re.Pattern[str], re.Pattern[str]]] = [
        ("speech_rate", _SPEED, _LESS_SPEED, _MORE_SPEED),
        ("cadence", _CADENCE, _LESS_GAP, _MORE_GAP),
        ("motion", _MOTION, _LESS_MOTION, _MORE_MOTION),
    ]
    named = sum(bool(noun.search(text)) for _, noun, _, _ in facets)
    if named + int(bool(_EXAMPLE.search(text) or _CONCEPT.search(text))) > 1:
        return None
    detected: list[FeedbackSignal] = []
    for facet, noun, less, more in facets:
        if not noun.search(text):
            continue
        lo, hi = bool(less.search(text)), bool(more.search(text))
        if facet == "cadence" and _LONG_PRIOR_CADENCE.fullmatch(text):
            lo = True
        if lo != hi or not lo and _POSITIVE.search(text):
            direction = "less" if lo else "more" if hi else "keep"
            detected.append(FeedbackSignal(facet, direction, text, tentative=tentative))
    positive, negative = bool(_POSITIVE.search(text)), bool(_EXPLANATION_NEGATIVE.search(text))
    if _SUBSTANCE.search(text) and positive != negative:
        example, concept = bool(_EXAMPLE.search(text)), bool(_CONCEPT.search(text))
        if example != concept:
            direction = "keep" if positive else "less" if example else "more"
            detected.append(FeedbackSignal("explanation", direction, text, 2 if example else 0, tentative))
    return detected[0] if len(detected) == 1 else None


_EVALUATION_BREAK = re.compile(
    r"[。！!；;\n]+|(?:でも|けど|一方)[、，\s]*|"
    r"[、，]\s*(?=(?:話速|読み上げ|文間|文と文|間合い|身振り|仕草|ジェスチャー|具体例|原理)"
    r"(?:は|が|を|、))"
)


def behavior_feedback_clauses(message: str) -> tuple[FeedbackSignal, ...]:
    """Split independent owner evaluations without inventing a past/action reference.

    A hedged clause can be a counterexample, never a vote for automatic adoption.
    Quotes, reported speech, hypothetical feedback and questions remain ineligible.
    """
    text = message.strip()
    if not 6 <= len(text) <= 400 or re.search(r"[？?]", text):
        return ()
    if _REPORTED.search(text) or not may_reflect(_HEDGE.sub("", text)) or transient_feedback(text):
        return ()
    signals: dict[BehaviorFacet, FeedbackSignal] = {}
    ambiguous: set[BehaviorFacet] = set()
    anchored = False
    for clause in _EVALUATION_BREAK.split(text)[:6]:
        clause = clause.strip()
        clean = _HEDGE.sub("", clause).strip()
        if (
            not (anchored or _PAST.search(clause)) or former_feedback(clause) or transient_feedback(clause)
            or _UNCERTAIN.search(clean) or _NEGATED_COMPARISON.search(clean)
            or re.search(r"今後|これから|次回|いつも", clause)
        ):
            continue
        signal = _one_feedback(clean, tentative=bool(_HEDGE.search(clause)))
        if signal is None:
            continue
        # An otherwise unanchored later clause may only refer back to a clause
        # whose attribution was accepted, not to any occurrence of "earlier".
        anchored = True
        current = signals.get(signal.facet)
        if current and (current.direction, current.explanation_step) != (signal.direction, signal.explanation_step):
            ambiguous.add(signal.facet)
        elif current is None or signal.tentative and not current.tentative:
            signals[signal.facet] = signal
    return tuple(signal for facet, signal in signals.items() if facet not in ambiguous)


def explanation_opening(reply: str) -> int | None:
    # Ignore only short acknowledgments. A short factual sentence or a later
    # example is not proof that the first opening was an example.
    sentences = tuple(s.strip(" \r\t#*_>") for s in re.split(r"(?<=[。！？!?])|\n", reply[:250]))
    first = next((part for part in filter(None, sentences[:6]) if not _OPENING_ACK.fullmatch(part)), "")
    example = _EXAMPLE_OPEN.search(first)
    concept = _CONCEPT_OPEN.search(first)
    if example and (concept is None or example.start() < concept.start()):
        return 2
    return 0 if concept else None


def delivered_step(
    scene: Scene, signal: FeedbackSignal, report: ExperiencePresentation, opening: int | None,
    *, require_confirmed_delivery: bool = False,
) -> int | None:
    """Map visible behavior to the existing discrete ladder, rejecting mismatched receipts."""
    if signal.facet == "explanation":
        return opening if report.text_displayed and opening == signal.explanation_step else None
    if signal.facet == "motion":
        if not report.motions_started:
            return None
        return next((step for step, value in enumerate(("less", "normal", "more"))
                     if f"{scene}:motion:{value}" in report.selected_policy), 1)
    observed = report.speech_delivery
    if observed.completed == 0 or observed.failed or observed.interrupted:
        return None
    if require_confirmed_delivery and (observed.pending or observed.unconfirmed):
        return None
    if signal.facet == "speech_rate":
        step = {92: 0, 100: 1, 108: 2}.get(report.selected_speed_percent or 0)
        if step is None:
            return None
        rates = {entry.rate_percent for entry in report.voice if entry.rate_percent is not None}
        # The original engine default is 0.96. An unmatched user-controlled rate is not a safe baseline.
        complete_detail = sum(entry.rate_percent is not None for entry in report.voice) == observed.completed
        return step if rates == {round(.96 * (92, 100, 108)[step])} and (
            complete_detail or not require_confirmed_delivery
        ) else None
    if observed.completed < 2:
        return None
    gap = report.selected_gap_ms
    waits = [entry.cadence_wait_ms for entry in report.voice if entry.cadence_wait_ms is not None]
    if gap == 0 and not waits:
        return 0
    return {180: 1, 360: 2}.get(gap or -1) if gap and waits and max(waits) >= gap - 35 else None
