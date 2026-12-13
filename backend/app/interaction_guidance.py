from __future__ import annotations

import re
from dataclasses import dataclass

from app.adaptive_contract import (
    GUIDANCE_FACETS,
    GuidanceFacet,
    GuidanceMode,
    InteractionGuidance,
    Scene,
)
from app.adaptive_policy import (
    former_feedback,
    infer_scene,
    may_reflect,
    ongoing_preference,
    preference_priority,
    transient_feedback,
)
from app.interaction import ResponseStyle
from app.persistent_memory import PersistentMemory

_SPLIT = re.compile(r"[。！？!?；;\r\n]+|けれども?|けど|ただし|[、，]\s*(?=(?:今回|今日|今夜)(?:は|だけ|に限))")
_DIRECT = re.compile(
    r"ほしい|欲しい|好き|好み|助か|落ち着|お願い|教えて|話して|聞いて|答えて|返して|考えたい"
    r"|説明して|解説して|読み上げて|戻して|落として|上げて|(?:空け|あけ|置い|おい|残し|詰め|つめ)て"
    r"|して(?:ください|くれる|もらえ)|方が(?:いい|聞きやすい)"
)
_DENIAL = re.compile(r"いらない|てほしくない|しないで|(?:じゃ|では)ない|ではなく|じゃなく|苦手")
_SCENE_SCOPE = re.compile(
    r"(?:相談|学習|勉強|授業|雑談|開発(?:相談)?|実装|技術(?:説明|議論|設計|相談))"
    r"(?:(?:の?|する)(?:とき|時)|の場面|中|に|では|なら)"
)
_GENERAL_SCOPE = re.compile(r"普段|日頃|いつも")
_RATE_SCOPE_NAMES = (
    r"技術(?:説明|相談|議論|設計)|開発(?:相談)?|実装|授業|学習|勉強|相談|雑談|説明"
)
_RATE_SCOPE_HEAD = (
    rf"(?:今後(?:は|の)?|これから(?:は|の)?)?[\s、，]*(?P<scope>{_RATE_SCOPE_NAMES})"
    r"(?:のとき(?:は)?|では|は|なら)[\s]*"
)
_RATE_SCOPE_HINT = re.compile(rf"(?:(?<=^)|(?<=[、，])){_RATE_SCOPE_HEAD}")
_SCOPED_RATE = re.compile(
    rf"{_RATE_SCOPE_HEAD}(?P<pace>(?:少し|もう少し)?(?:ゆっくり|遅めに?|速めに?|速く)"
    r"|(?:普段|通常|いつも)(?:どおり|通り)(?:に|で)?|普通に|ふつうに)"
    r"\s*(?P<voice>話して|話す|読み上げて|読み上げる)?"
    r"(?:ほしい|欲しい|ください|(?:で)?お願い(?:します)?|ね)?"
)
_FUTURE_SCOPE = re.compile(
    rf"今後|次回(?:から|も|は)|これから(?:は|も)|これから(?:の)?\s*{_SCENE_SCOPE.pattern}|次の(?:会話|相談|説明)から"
)
_SPOKEN_CADENCE = re.compile(r"声|発話|文間|文と文|文の間|話し方|話[しすせ]|読み上げ")
_SPEECH_RATE = re.compile(
    r"話速|話す(?:速さ|速度|ペース|スピード)|(?:声|発話|読み上げ)の(?:速さ|速度|ペース|スピード)"
    r"|(?:ゆっくり|速く|早く|ふつうに|普通に).{0,4}(?:話[しす]|読み上げ)"
)
_REPLY_WITHOUT_PAUSE = re.compile(
    r"間(?:を|は).{0,8}(?:空けず|あけず|置かず|おかず).{0,8}(?:答えて|返して)"
)
_RUSHED_REPLY = re.compile(r"(?:急ぎで|急いで|時間がない(?:ので|から)?).{0,8}(?:答えて|返して|教えて)")
_SHORT_CURRENT_RUSH = re.compile(
    r"(?:(?:相談|技術相談|学習|勉強|開発|実装|デバッグ|雑談)\s*[:：]\s*)?"
    r"(?:今回は|今回だけ(?:は)?)[、，\s]*(?:急いで|急ぎで)(?:ね|お願い(?:します)?)?"
)
_NEGATED_RUSH = re.compile(
    r"(?:急いで|急ぎで)[^。！？!?]{0,20}(?:必要(?:は|が)?ない|なくて(?:いい|大丈夫)|"
    r"(?:とは|と)(?:言|い)って(?:い)?ない|(?:とは|と)(?:頼|たの)んで(?:い)?ない)"
)
_BRIEF_PAUSE = re.compile(
    r"半拍.{0,5}(?:空け|あけ|置|おい)|(?:文間|文と文の間|間).{0,5}(?:ほんの少し|短く)だけ(?:残|空け|あけ|置)"
    r"|(?:文間|文と文の間|文の間)(?:は|を).{0,4}(?:短めに|短く|ほんの少し|少し)"
    r"(?:空けて|あけて|置いて|おいて|残して)"
)
_EXTRA_PAUSE = re.compile(r"(?:余計|余分)な間(?:を|は)(?:入れず|入れないで|置かず|置かないで)")
_SPOKEN_EXTRA_PAUSE = re.compile(
    rf"(?:文間|文と文の間|文の間|発話の間)(?:に|には|は)?[、，\s]*{_EXTRA_PAUSE.pattern}"
)
_VOICE_FACETS = frozenset({"cadence", "speech_rate"})

_MODES: dict[GuidanceMode, re.Pattern[str]] = {
    "example_first": re.compile(
        r"(?:具体例|身近な例|たとえ|(?<![一実作事用])例)(?:を|が)?(?:から|を先|先に|から先)|(?:まず|先に).{0,8}具体例"
    ),
    "concept_first": re.compile(
        r"(?:原理|仕組み|全体像)(?:を|が)?(?:から|を先|先に|から先)|(?:まず|先に).{0,8}(?:原理|仕組み|全体像)"
    ),
    "small_steps": re.compile(r"(?:一歩ずつ|一つずつ|小さな手順|段階ごと|順番に|ステップごと).{0,12}(?:説明|教|話|整)"),
    "friendly": re.compile(r"親しみやす|くだけた(?:話|言葉|口調)|気軽な(?:話し方|口調)"),
    "reserved": re.compile(r"丁寧な(?:距離|話し方|口調|言い方)|距離感を保|落ち着いた(?:口調|話し方)"),
    "listen_first": re.compile(r"(?:まず|先に|最後まで).{0,14}(?:話を)?聞|(?:受け止め|共感).{0,7}(?:を|が)?先"),
    "compare_options": re.compile(r"(?:選択肢|案).{0,13}(?:比べ|比較|整理)|(?:長所|良い点).{0,10}(?:短所|弱い点)"),
    "unhurried": re.compile(
        r"(?:間(?:を|は)|文と文の間).{0,8}(?:空け(?!ない|なく|ず)|あけ(?!ない|なく|ず)|置い|おい|長め)|一呼吸置"
    ),
    "brief_pause": _BRIEF_PAUSE,
    "no_extra_pause": re.compile(
        r"(?:間(?:を|は)|文と文の間).{0,8}(?:詰め|つめ|空けず|あけず|置かず|おかず)|間を空けないで"
        rf"|{_SPOKEN_EXTRA_PAUSE.pattern}"
    ),
    "slower_speech": re.compile(r"ゆっくり|遅め|速度.{0,5}(?:落と|下げ)|早口.{0,4}(?:やめ|控え)"),
    "faster_speech": re.compile(r"(?:早く|速く)(?:話|読み上げ)|速め|速度.{0,5}(?:上げ|速く)"),
    "normal_speech": re.compile(r"(?:普通|通常|標準|元|もと)(?:の速さ|の速度|に戻)|(?:普通に|ふつうに)(?:話|読み上げ)"),
}
_TOPIC_HINT: dict[GuidanceFacet, re.Pattern[str]] = {
    "explanation": re.compile(r"例|説明|教え|仕組み|手順|順番|入り口|理解"),
    "distance": re.compile(r"言い方|言葉|話し方|口調|距離|丁寧|くだけ|接し"),
    "support": re.compile(r"話|助言|アドバイス|聞|考え|選択肢|決め|受け止め"),
    "cadence": re.compile(r"文間|文と文|文の間|間を|間は|間隔|間合い|一呼吸|余韻"),
    "speech_rate": _SPEECH_RATE,
}
GUIDANCE_LABELS: dict[GuidanceMode, str] = {
    "example_first": "身近な具体例から入り、必要なら短く原則につなげる",
    "concept_first": "まず全体像か原則を短く示し、必要な具体例につなげる",
    "small_steps": "一度に詰め込まず、小さな手順に分けて説明する",
    "friendly": "しずくらしい柔らかさの範囲で、少し親しみやすい話し方をする",
    "reserved": "しずくらしい柔らかさを保ちつつ、踏み込みすぎず丁寧に話す",
    "listen_first": "まず話の要点を受け止め、求められていない助言は急がない",
    "compare_options": "判断を代行せず、必要なら少数の選択肢と違いを整理する",
    "unhurried": "話す文と文の間にひと呼吸置く",
    "brief_pause": "話す文と文の間に短い間を置く",
    "no_extra_pause": "話す文と文の間に追加の間を入れない",
    "slower_speech": "この場面では普段の声より少しゆっくり話す",
    "faster_speech": "この場面では普段の声より少し速めに話す",
    "normal_speech": "個別の話速補正を使わない",
}
UNHURRIED_GAP_MS = 360
BRIEF_GAP_MS = 180
_SPEECH_GAP: dict[GuidanceMode, int] = {"unhurried": UNHURRIED_GAP_MS, "brief_pause": BRIEF_GAP_MS, "no_extra_pause": 0}
_SPEECH_SPEED: dict[GuidanceMode, int] = {"slower_speech": 92, "faster_speech": 108, "normal_speech": 100}


@dataclass(frozen=True, slots=True)
class GuidanceSpan:
    start: int
    end: int
    items: tuple[InteractionGuidance, ...]
    conflicts: frozenset[GuidanceFacet] = frozenset()
    uses_prior_scene: bool = False


@dataclass(frozen=True, slots=True)
class GuidanceResolution:
    items: tuple[InteractionGuidance, ...]
    records: tuple[PersistentMemory, ...]
    current_facets: frozenset[GuidanceFacet]


def _paired_rate_spans(
    text: str, offset: int, prior_explanation_scene: Scene | None,
) -> tuple[GuidanceSpan, ...] | None:
    named = tuple(_RATE_SCOPE_HINT.finditer(text))
    if len(named) < 2 or len({item["scope"] for item in named}) < 2:
        return None
    if len(named) != 2 or former_feedback(text) or transient_feedback(text) or _DENIAL.search(text):
        return ()
    boundary = named[1].start()
    first = text[:boundary - 1].rstrip()
    second = text[boundary:].strip()
    clauses = (_SCOPED_RATE.fullmatch(first), _SCOPED_RATE.fullmatch(second))
    if not all(clauses):
        return ()
    assert clauses[0] is not None and clauses[1] is not None
    results = []
    for clause, position in zip(clauses, (offset, offset + len(text) - len(second)), strict=True):
        scope, pace = clause["scope"], clause["pace"]
        scene = (
            prior_explanation_scene if prior_explanation_scene in {"learning", "development"} else None
        ) if scope == "説明" else infer_scene(scope)
        if pace.startswith(("普段", "通常", "いつも", "普通", "ふつう")):
            mode: GuidanceMode = "normal_speech"
        else:
            # Do not turn "勉強はゆっくり" into a preference for playback.
            if clause["voice"] is None and scope not in {"説明", "技術説明"}:
                return ()
            mode = "slower_speech" if "ゆっくり" in pace or "遅め" in pace else "faster_speech"
        if scene is not None:
            item = InteractionGuidance(scene=scene, mode=mode)
            results.append(GuidanceSpan(position, position + len(clause[0]), (item,), uses_prior_scene=scope == "説明"))
    return tuple(results) if len({span.items[0].scene for span in results}) == len(results) else ()


def has_paired_speech_rate_scope(text: str) -> bool:
    return len(text) <= 500 and bool(_paired_rate_spans(text.strip().rstrip("。！？!?").rstrip(), 0, None))


def extract_guidance_spans(
    message: str, *, current: bool = False, prior_explanation_scene: Scene | None = None,
) -> tuple[GuidanceSpan, ...]:
    if not may_reflect(message) or len(message) > 1000:
        return ()
    blocks = []
    last = 0
    for boundary in (*_SPLIT.finditer(message), None):
        stop = boundary.start() if boundary is not None else len(message)
        raw = message[last:stop]
        start = last + len(raw) - len(raw.lstrip())
        last = boundary.end() if boundary is not None else stop
        text = raw.strip()
        if len(text) <= 500 and (paired := _paired_rate_spans(text, start, prior_explanation_scene)) is not None:
            if not current:  # A contrast between scenes offers review, not an immediate mode change.
                blocks.extend(paired)
            continue
        short_rush = current and _SHORT_CURRENT_RUSH.fullmatch(text) is not None
        if (
            not 2 <= len(text) <= 500 or not (_DIRECT.search(text) or short_rush) or _DENIAL.search(text)
            or former_feedback(text) or (not current and transient_feedback(text))
        ):
            continue
        scope = _SCENE_SCOPE.search(text)
        scoped = infer_scene(scope[0]) if scope else "general"
        spoken_cadence = _SPOKEN_CADENCE.search(text) or (current and _REPLY_WITHOUT_PAUSE.search(text))
        current_audio = current and (not _FUTURE_SCOPE.search(text) or transient_feedback(text))
        extra_is_not_speech = _EXTRA_PAUSE.search(text) and not _SPOKEN_EXTRA_PAUSE.search(text)
        modes: list[GuidanceMode] = []
        for mode, cue in _MODES.items():
            facet = GUIDANCE_FACETS[mode]
            if facet in _VOICE_FACETS and current and not current_audio:
                continue
            if facet == "cadence" and (not spoken_cadence or extra_is_not_speech):
                continue
            if facet == "speech_rate" and not _SPEECH_RATE.search(text):
                continue
            if cue.search(text):
                modes.append(mode)
        if (
            current_audio and (short_rush or _RUSHED_REPLY.search(text) and not _NEGATED_RUSH.search(text))
            and "no_extra_pause" not in modes
        ):
            # Response urgency asks for no deliberate wait; it says nothing about speech rate.
            modes.append("no_extra_pause")
        if "brief_pause" in modes and "unhurried" in modes:
            modes.remove("unhurried")  # The explicit half-pause is more specific than "間を空けて".
        conflicts = frozenset(
            GUIDANCE_FACETS[mode] for mode in modes
            if sum(GUIDANCE_FACETS[other] == GUIDANCE_FACETS[mode] for other in modes) > 1
        )
        items = tuple(
            InteractionGuidance(scene=scoped, mode=mode)
            for mode in modes if GUIDANCE_FACETS[mode] not in conflicts
        )
        if items or (current and conflicts):
            blocks.append(GuidanceSpan(start, start + len(text), items, conflicts if current else frozenset()))
    return tuple(blocks)


def can_ground_guidance(rule: InteractionGuidance, evidence: tuple[str, ...]) -> bool:
    """Shape/intent guard for model proposals, not natural-language entailment."""
    if rule.scene == "general" and any(_SCENE_SCOPE.search(quote) for quote in evidence) and not any(
        _GENERAL_SCOPE.search(quote) for quote in evidence
    ):
        return False
    if evidence:
        latest = tuple(
            item for span in extract_guidance_spans(evidence[-1]) for item in span.items
            if item.facet == rule.facet and item.scene == rule.scene
        )
        if latest and rule not in latest:
            return False
    for quote in evidence:
        paired = _paired_rate_spans(quote.strip().rstrip("。！？!?").rstrip(), 0, None)
        if rule.facet == "speech_rate" and paired is not None:
            if any(rule in span.items for span in paired):
                return True
            continue  # Partial or crossed scene evidence must not fall back to an unscoped match.
        if not _DIRECT.search(quote) or _DENIAL.search(quote) or not _TOPIC_HINT[rule.facet].search(quote):
            continue
        if rule.facet == "cadence":
            if not _SPOKEN_CADENCE.search(quote):
                continue
            if _EXTRA_PAUSE.search(quote) and not _SPOKEN_EXTRA_PAUSE.search(quote):
                continue  # The gap must apply to speech, not to a described task.
        scope = _SCENE_SCOPE.search(quote)
        if scope and rule.scene != infer_scene(scope[0]):
            continue
        if not scope and _GENERAL_SCOPE.search(quote) and rule.scene != "general":
            continue
        exact = tuple(item for span in extract_guidance_spans(quote) for item in span.items if item.facet == rule.facet)
        if exact and rule not in exact:
            continue
        if (rule.facet == "speech_rate" or rule.mode == "brief_pause") and rule not in exact:
            continue  # Do not infer a new local audio parameter from an ambiguous direction.
        return True
    return False


def cadence_gap_ms(items: tuple[InteractionGuidance, ...]) -> int:
    """No waits for missing, revoked, conflicting, or explicitly brisk cadence."""
    return next((_SPEECH_GAP[item.mode] for item in items if item.facet == "cadence"), 0)


def speech_speed_percent(items: tuple[InteractionGuidance, ...]) -> int:
    return next((_SPEECH_SPEED[item.mode] for item in items if item.facet == "speech_rate"), 100)


def stored_guidance(memory: PersistentMemory) -> tuple[InteractionGuidance, ...]:
    return memory.adaptation.guidance if (
        memory.enabled and (memory.kind, memory.facet) == ("semantic", "preference")
        and memory.adaptation is not None and memory.adaptation.content_hash == memory.content_hash
    ) else ()


def ongoing_guidance_spans(message: str) -> tuple[GuidanceSpan, ...]:
    spans = tuple(
        span for span in extract_guidance_spans(message)
        if ongoing_preference(message[span.start:span.end])
    )
    if spans or not (may_reflect(message) and ongoing_preference(message)):
        return spans
    # Only the owner's affirmative replacement is applied ("今後は例からじゃなく、原理から説明して").
    # Never infer a replacement by reversing a negation with no new value.
    contrast = re.fullmatch(
        r"(?P<old>[^。！？!?]{2,100}?)(?:じゃなく(?:て)?|ではなく(?:て)?)[、，\s]*(?P<new>[^。！？!?]{2,100})[。！!]?",
        message.strip(),
    )
    if contrast is None:
        return ()
    old, new = contrast["old"], contrast["new"]
    scope = _SCENE_SCOPE.search(old)
    if _SCENE_SCOPE.search(new):
        return ()
    old_modes = {mode for mode, cue in _MODES.items() if cue.search(old)}
    typed = extract_guidance_spans((scope[0] if scope else "今後は") + new)
    items = tuple(item for span in typed for item in span.items)
    if len(items) == 1 and len(old_modes) == 1:
        old_mode = next(iter(old_modes))
        if GUIDANCE_FACETS[old_mode] == items[0].facet and old_mode != items[0].mode:
            return (GuidanceSpan(0, len(message), items),)
    return ()


def guidance_for_dialogue(
    memories: tuple[PersistentMemory, ...], scene: Scene, message: str, style: ResponseStyle,
    *, durable_current: bool = False,
) -> GuidanceResolution:
    candidates: dict[GuidanceFacet, list[tuple[int, InteractionGuidance, PersistentMemory | None]]] = {}
    for memory in memories:
        for guidance in stored_guidance(memory):
            if guidance.scene in {"general", scene} and not (guidance.facet == "explanation" and style != "balanced"):
                rank = preference_priority(memory, guidance.scene, scene)
                candidates.setdefault(guidance.facet, []).append((rank, guidance, memory))
    if durable_current:
        for span in ongoing_guidance_spans(message):
            for guidance in span.items:
                if guidance.scene in {"general", scene} and not (
                    guidance.facet == "explanation" and style != "balanced"
                ):
                    candidates.setdefault(guidance.facet, []).append((8, guidance, None))
    direct_conflicts: set[GuidanceFacet] = set()
    for span in extract_guidance_spans(message, current=True):
        direct_conflicts.update(span.conflicts)
        for guidance in span.items:
            if guidance.scene in {"general", scene}:
                if guidance.facet == "explanation" and style == "concise":
                    continue
                candidates.setdefault(guidance.facet, []).append((9, guidance, None))
    chosen: list[InteractionGuidance] = []
    current_facets: set[GuidanceFacet] = set()
    references: dict[str, PersistentMemory] = {}
    for facet in ("explanation", "distance", "support", "cadence", "speech_rate"):
        if facet in direct_conflicts:
            continue
        eligible = candidates.get(facet, ())
        best = max((rank for rank, _, _ in eligible), default=0)
        winners = tuple((guidance, memory) for rank, guidance, memory in eligible if rank == best)
        if not winners or len({guidance.mode for guidance, _ in winners}) != 1:
            continue
        chosen.append(winners[0][0])
        if best >= 8:
            current_facets.add(facet)
        references.update({memory.id: memory for _, memory in winners if memory is not None})
    return GuidanceResolution(tuple(chosen), tuple(references.values()), frozenset(current_facets))
