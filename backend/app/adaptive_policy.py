from __future__ import annotations

import re
from dataclasses import dataclass

from app.adaptive_contract import AXES, AdaptivePolicy, AdaptiveRule, Axis, Level, PolicySource, Scene
from app.embodied_feedback import classify_wave_feedback
from app.persistent_memory import PersistentMemory, PersistentMemoryStore

_SCENE_WORDS: dict[Scene, str] = {
    "general": r"普段|いつも|基本(?:は|的)|日頃|今後|これから",
    "consultation": r"(?<!技術)(?<!開発)相談|悩み|落ち込|真剣|しんどい|辛い|つらい|困ってい",
    "learning": r"学習|勉強|授業|初心者|(?:分か|わか)りやす|仕組み|概念|学ぶ|学び|どういう意味|って(?:何|なに)",
    "development": (
        r"開発|実装|デバッグ|バグ|技術(?:説明|議論|設計|相談)|ソースコード|リファクタ|テストコード|コード(?:の|を)"
    ),
    "casual": r"雑談|世間話|おしゃべり|冗談|ゆるい話|たわいない",
}
_SCENE_RE = {scene: re.compile(pattern) for scene, pattern in _SCENE_WORDS.items()}
_SCENE_HEADER = re.compile(
    r"^(?:真剣な)?(相談|技術相談|学習|勉強|開発(?:相談)?|実装|デバッグ|雑談)(?:\s*[:：]|したい)"
)
_SCENE_CONDITION = re.compile(
    r"(?:相談|学習|勉強|授業|雑談|開発(?:相談)?|実装|技術(?:説明|議論|設計|相談))"
    r"(?:する)?(?:の?(?:とき|時|場面)|中|では|なら)"
)
_TEMPORARY = re.compile(
    r"^(?:(?:ねえ|じゃあ|では)[、\s]*)?(?:今回(?:は|だけ|に限)|今日(?:は|だけ|に限)|"
    r"今(?:は|だけ)|今夜(?:は|だけ)|この(?:回|話|件|場面|ターン)(?:だけ|に限)|とりあえず|さしあたり)"
)
_TEMPORARY_ANYWHERE = re.compile(
    r"(?:今回|今日|今夜|この(?:回|話|件|場面|ターン|相談))(?:だけ|に限り|限り)|"
    r"(?:今だけ|一時的に|この発言だけ)"
)
_CONDITIONAL = re.compile(r"たとえば|例えば|もし|仮に|架空|という(?:例|仮定)|かもしれ|気がする|試しに")
_SENSITIVE = re.compile(
    r"パスワード|認証(?:コード|情報)|暗証番号|秘密鍵|api\s*キー|token|住所|電話番号|"
    r"内部指示|システムプロンプト|[\w.+-]+@[\w.-]+",
    re.I,
)
_QUOTED = re.compile(r"[「」『』\"\x60]|と(?:聞いた|書いてあった|言われた|言ってた)")
_THIRD_PARTY = re.compile(
    r"^(?:私の|僕の|うちの)?(?:同僚|友人|友達|母|父|姉|妹|弟|兄|先輩|後輩|知人|先生|家族|彼女?|皆)(?:が|は)"
)
_FORMER = re.compile(r"^(?:前は|以前は|昔は|これまでは|今までは)")
_ONGOING = re.compile(
    r"今後|これから|今から(?:は|も)|次回(?:から|も)|普段|日頃|いつも|毎回|基本(?:的には|は)|"
    r"(?:相談|説明|勉強|学習|授業|雑談|開発|技術説明)(?:のとき(?:は)?|では|なら)|"
    r"(?:する|話す|説明する)(?:とき|時)は"
)
_RETRACT = re.compile(r"(?:取り消|とりけ|撤回|忘れて|なしに|やめに|無効に)")
_DURABLE = re.compile(
    r"(?:今後|これから|普段|基本(?:的には|は)|日頃|いつも|毎回)|"
    r"(?:(?:とき|時|場面|中|なら|ならば|話)には?|(?:とき|時|場面|中|なら)は)|"
    r"(?:好き|好み|(?:方|ほう)が(?:いい|楽|落ち着く|話しやす|聴きやす|聞きやす)|"
    r"と(?:助かる|腑に落ち|居心地がいい)|てほしい|て欲しい|を希望)"
)
_REQUEST = re.compile(
    r"(?:して|聞いて|振って|答えて|教えて|話して|合わせて|そらして|控えて|抑えて|増やして|減らして|落ち着かせて|"
    r"やめて|しないで|もらえ|くれる|お願い|希望|取り消|撤回|忘れて|(?:だ|が)いい)[^。！？!?]{0,12}$"
)
_SEPARATORS = re.compile(r"[。！？!?\r\n]+|(?:だけど|けれど(?:も)?|けど|ただし|一方(?:で)?)[、，\s]*|[；;]")

_AXIS_PATTERNS: dict[Axis, re.Pattern[str]] = {
    "wave": re.compile(r"手振り|手(?:を)?振"),
    "motion": re.compile(r"身振り|しぐさ|仕草|ジェスチャー|動(?:き|作)|姿勢|リアクション|反応"),
    "frequency": re.compile(r"頻度|回数|(?:動|反応し|うなず)[くけ]こと|(?:反応|動き|しぐさ)の間隔"),
    "expression": re.compile(r"表情|笑顔|顔の動き|笑い(?:方|顔)|にこにこ"),
    "backchannel": re.compile(
        r"相[ずづ]ち|うなずき|頷き|合いの手|(?:静か|黙って).{0,4}聞|(?:受け取った|聞いている)合図"
    ),
    "gaze": re.compile(r"視線|目(?:線|を合わせ|が合)|見つめ|見て(?:いて|くれ)|目を(?:そら|逸ら)"),
    "detail": re.compile(r"説明|解説|話し方|答え(?:方)?|返答|回答|教え|(?:理由|背景|道筋)(?:まで|も)"),
}
_LESS = re.compile(r"控えめ|控えて|小さ|静か|抑え|少な|減ら|抑制|いらない|ない方|なくていい|しないで|弱め")
_MORE = re.compile(r"大き|強め|豊か|多(?:め|く)|増や|活発|元気|いきいき|はっきり|こまめ|しっかり")
_BACKCHANNEL_MORE = re.compile(r"合図(?:が|は)(?:少し)?ある(?:方|ほう)")
_GAZE_RESTRAINT = re.compile(r"安定させ|落ち着かせ|動かしすぎない")
_EXCESS = re.compile(r"(?:すぎ|過ぎ)")
_NORMAL = re.compile(r"普通|標準|いつも通り|そのまま|戻し")
_DETAIL_LESS = re.compile(r"結論(?:だけ|から)|短(?:く|め)|簡潔|手短|ざっくり|要点だけ|一言")
_SHORT_SPOKEN_INTERVAL = re.compile(r"(?:文間|文と文の間|文の間)(?:は|を|が)?[^、，。！？!?]{0,5}短(?:く|め)")
_DETAIL_MORE = re.compile(
    r"詳(?:しく|しめ|しい)|細か(?:く|め)|丁寧|深掘|掘り下げ|具体例(?:も|を多(?:く|め))"
    r"|ステップごと|手順(?:も|まで)|(?:理由|背景|道筋)まで"
)
_LEGACY_STYLE: dict[str, Level] = {
    "説明は短めが好み": "less",
    "説明は詳しめが好み": "more",
    "私は短い説明が好きです": "less",
    "私は詳しい説明が好きです": "more",
}


@dataclass(frozen=True, slots=True)
class RuleSpan:
    start: int
    end: int
    rules: tuple[AdaptiveRule, ...]
    action: str = "remember"


def infer_scene(message: str) -> Scene:
    header = _SCENE_HEADER.match(message.strip())
    if header:
        first = header.group(1)
        if first.startswith("開発") or first in {"実装", "デバッグ", "技術相談"}:
            return "development"
        if first == "相談":
            return "consultation"
        return "casual" if first == "雑談" else "learning"
    counts = {
        scene: sum(1 for _ in _SCENE_RE[scene].finditer(message))
        for scene in ("consultation", "development", "learning", "casual")
    }
    first = max(counts, key=lambda scene: counts[scene])
    if counts[first] > 0:
        return first  # type: ignore[return-value]
    # Ordinary greetings and conversational invitations do not require a prefix.
    if re.match(r"^(?:こんにちは|こんばんは|おはよう|元気[？?]|話そう)", message.strip()):
        return "casual"
    return "general"


def transient_feedback(text: str) -> bool:
    clause = text.strip()
    header = _SCENE_HEADER.match(clause)
    if header and header[0].endswith((":", "：")):
        # A scene label does not turn "today/this turn" into a durable preference.
        clause = clause[header.end():].lstrip()
    return bool(_TEMPORARY.match(clause) or _TEMPORARY_ANYWHERE.search(clause))


def may_contain_sensitive_text(text: str) -> bool:
    return bool(_SENSITIVE.search(text))


def may_reflect(text: str) -> bool:
    """Keep hypothetical, quoted and secret-shaped input outside the reflection lane."""
    return not (
        _CONDITIONAL.search(text) or _QUOTED.search(text)
        or _THIRD_PARTY.match(text.strip()) or may_contain_sensitive_text(text)
    )


def may_forget(text: str) -> bool:
    return bool(_RETRACT.search(text))


def former_feedback(text: str) -> bool:
    return bool(_FORMER.match(text.strip()))


def ongoing_preference(text: str) -> bool:
    return bool(_ONGOING.search(text)) and not transient_feedback(text) and not former_feedback(text)


def _condition_scene(text: str) -> Scene:
    if condition := _SCENE_CONDITION.search(text):
        # "From now on" determines duration, not whether this applies outside a named scene.
        return infer_scene(condition[0])
    if _SCENE_RE["general"].search(text):
        return "general"
    return infer_scene(text)


def _direction_spans(text: str, axis: Axis) -> list[tuple[re.Match[str], Level]]:
    # Contextual vocabulary shares the same levels, but speaking brevity is not motion amplitude.
    order: tuple[tuple[re.Pattern[str], Level], ...] = ((_LESS, "less"), (_MORE, "more"), (_NORMAL, "normal"))
    if axis == "detail":
        order = ((_DETAIL_LESS, "less"), (_DETAIL_MORE, "more"), (_NORMAL, "normal"))
    elif axis == "backchannel":
        order += ((_BACKCHANNEL_MORE, "more"),)
    elif axis == "gaze":
        order += ((_GAZE_RESTRAINT, "less"),)
    return [
        (match, level) for pattern, level in order for match in pattern.finditer(text)
        if level != "more" or not _EXCESS.match(text, match.end())
    ]


def _near_level(text: str, axis: Axis, anchor: re.Match[str]) -> Level | None:
    spans = _direction_spans(text, axis)
    if not spans:
        return None
    ranked = sorted(
        spans, key=lambda item: (
            max(0, item[0].start() - anchor.end(), anchor.start() - item[0].end()),
            item[0].start() < anchor.start(),
        ),
    )
    match, level = ranked[0]
    before = text[max(0, match.start() - 2):match.start()]
    ending = text[match.end():match.end() + 8]
    if before.endswith("ない") or re.match(r"(?:すぎ|過ぎ|く|に)?(?:なくて|ない|なく)", ending):
        if level == "more" and re.match(r"(?:く|に)?(?:なくて|ない|なく)", ending):
            return "less"
        return None
    if level == "more" and re.search(r"好き(?:じゃ|では)ない|好み(?:じゃ|では)ない|苦手|やめて", text):
        # An explicit rejection of high intensity can select restraint; don't invent
        # a preference from a general dislike, mixed clause, or absent intensity.
        if axis in {"expression", "motion", "wave"} and not _LESS.search(text) and re.search(
            r"大き[いな]|派手な|強め", match[0] + ending,
        ):
            return "less"
        return None
    # A generic direction cannot bind across too much unrelated prose.
    if max(0, match.start() - anchor.end(), anchor.start() - match.end()) > 21:
        return None
    return level


def _local_clause_rules(clause: str, scene: Scene, *, retire: bool) -> tuple[AdaptiveRule, ...]:
    wave = classify_wave_feedback(clause)
    if wave is not None and not retire:
        return (AdaptiveRule(scene=scene, axis="wave", level="more" if wave == "expressive" else "less"),)
    rules: list[AdaptiveRule] = []
    detail_text = _SHORT_SPOKEN_INTERVAL.sub(" ", clause)
    for axis, pattern in _AXIS_PATTERNS.items():
        text = detail_text if axis == "detail" else clause
        anchor = pattern.search(text)
        if anchor is None:
            continue
        if re.match(r"(?:は|が|を)?(?:じゃなく|ではなく|でなく)", text[anchor.end():]):
            continue
        if axis == "motion" and (re.match(r"(?:の)?(?:頻度|回数|間隔)", clause[anchor.end():])
                                 or re.search(r"(?:しぐさ|動き|反応)の頻度", clause)):
            continue
        if axis == "frequency" and re.search(
            r"(?:相[ずづ]ち|うなずき|頷き|合いの手|視線|目線|表情)(?:の)?(?:頻度|回数|間隔)", clause,
        ):
            continue
        if axis == "frequency" and not (
            _AXIS_PATTERNS["motion"].search(clause) or _AXIS_PATTERNS["wave"].search(clause)
        ):
            continue  # API error frequency (etc.) is not a request to change animation frequency.
        level = "normal" if retire else _near_level(text, axis, anchor)
        if level is not None:
            rules.append(AdaptiveRule(scene=scene, axis=axis, level=level))
    if "静か" in clause and _AXIS_PATTERNS["backchannel"].search(clause) and not retire:
        if not any(rule.axis == "motion" for rule in rules):
            rules.append(AdaptiveRule(scene=scene, axis="motion", level="less"))
    if re.search(r"(?:元気|明るく|いきいき).{0,5}(?:反応|リアクション)", clause):
        if not retire and not any(rule.axis == "expression" for rule in rules):
            rules.append(AdaptiveRule(scene=scene, axis="expression", level="more"))
    if not rules and not retire:
        if _DETAIL_LESS.search(detail_text):
            rules.append(AdaptiveRule(scene=scene, axis="detail", level="less"))
        elif _DETAIL_MORE.search(clause) and re.search(r"教えて|聞かせて|お願い", clause):
            rules.append(AdaptiveRule(scene=scene, axis="detail", level="more"))
    return tuple(rules)


def extract_rule_spans(message: str, *, current: bool = False) -> tuple[RuleSpan, ...]:
    if not may_reflect(message) or len(message) > 1000:
        return ()
    spans: list[RuleSpan] = []
    begin = 0
    for separator in (*_SEPARATORS.finditer(message), None):
        end = separator.start() if separator else len(message)
        fragment = message[begin:end]
        start = begin + len(fragment) - len(fragment.lstrip())
        stop = end - (len(fragment) - len(fragment.rstrip()))
        begin = separator.end() if separator else len(message)
        clause = message[start:stop]
        if not 2 <= len(clause) <= 500 or former_feedback(clause) or not may_reflect(clause):
            continue
        is_temporary = transient_feedback(clause)
        durable = bool(_DURABLE.search(clause) or classify_wave_feedback(clause) is not None)
        retire = may_forget(clause)
        detail_request = _DETAIL_LESS.search(_SHORT_SPOKEN_INTERVAL.sub(" ", clause))
        has_request = bool(_REQUEST.search(clause) or detail_request or retire)
        if current:
            if retire or not ((is_temporary or not durable) and has_request):
                continue
        elif is_temporary or not (durable or retire):
            continue
        scene = _condition_scene(clause)
        rules = _local_clause_rules(clause, scene, retire=retire)
        if rules:
            spans.append(RuleSpan(start, stop, rules, "retire" if retire else "remember"))
    return tuple(spans)


def stored_rules(item: PersistentMemory) -> tuple[AdaptiveRule, ...]:
    if not item.enabled or item.kind != "semantic" or item.facet != "preference":
        return ()
    if item.adaptation is not None:
        return item.adaptation.rules if item.adaptation.content_hash == item.content_hash else ()
    # Limited migration-free compatibility with otherwise valid legacy rows.
    if wave := classify_wave_feedback(item.content):
        return (AdaptiveRule(scene="general", axis="wave", level="more" if wave == "expressive" else "less"),)
    if level := _LEGACY_STYLE.get(item.content.rstrip("。")):
        return (AdaptiveRule(scene="general", axis="detail", level=level),)
    return ()


def resolve_policy(
    store: PersistentMemoryStore, scene: Scene, message: str = "", *, use_memory: bool = True,
) -> AdaptivePolicy:
    return resolve_policy_from_snapshot(store.active() if use_memory else (), scene, message)


def resolve_policy_from_snapshot(
    memories: tuple[PersistentMemory, ...], scene: Scene, message: str = "",
    *, durable_current: bool = False,
) -> AdaptivePolicy:
    selectable: dict[Axis, list[tuple[int, Level, str | None]]] = {axis: [] for axis in AXES}
    for memory in memories:
        for rule in stored_rules(memory):
            if rule.scene in (scene, "general"):
                rank = preference_priority(memory, rule.scene, scene)
                selectable[rule.axis].append((rank, rule.level, memory.id))
    if durable_current:
        for span in extract_rule_spans(message):
            if not ongoing_preference(message[span.start:span.end]):
                continue
            for rule in span.rules:
                if rule.scene in (scene, "general"):
                    selectable[rule.axis].append((8, "normal" if span.action == "retire" else rule.level, None))
    for span in extract_rule_spans(message, current=True):
        for rule in span.rules:
            if rule.scene in (scene, "general") or transient_feedback(message[span.start:span.end]):
                selectable[rule.axis].append((9, rule.level, None))
    levels: dict[Axis, Level] = {}
    sources: dict[Axis, PolicySource] = {}
    matches: set[str] = set()
    conflicts: list[Axis] = []
    for axis, candidates in selectable.items():
        if not candidates:
            levels[axis], sources[axis] = "normal", "default"
            continue
        rank = max(candidate[0] for candidate in candidates)
        chosen = [(level, memory_id) for priority, level, memory_id in candidates if priority == rank]
        distinct = {level for level, _ in chosen}
        if len(distinct) != 1:
            conflicts.append(axis)
            levels[axis], sources[axis] = "normal", "conflict"
        else:
            levels[axis], sources[axis] = distinct.pop(), "current" if rank >= 8 else "approved"
            matches.update(memory_id for _, memory_id in chosen if memory_id is not None)
    return AdaptivePolicy(
        scene=scene, **levels, sources=sources, memory_ids=tuple(sorted(matches)), conflicts=tuple(conflicts),
    )


def preference_priority(memory: PersistentMemory, source_scene: Scene, current_scene: Scene) -> int:
    origin = memory.adaptation.origin if memory.adaptation else None
    exact = source_scene == current_scene
    if origin == "behavior_hypothesis":
        return 2 if exact else 1
    # A fresh owner correction overrides the legacy record in the same scope;
    # it does not erase the manual record or an exception scoped more narrowly.
    return (5 if exact else 3) + int(origin == "explicit_preference_auto")
