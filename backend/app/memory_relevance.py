"""Independent, conservative admission and sparse relevance for owner-approved memory."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.persistent_memory import normalize_for_retrieval

if TYPE_CHECKING:
    from app.living_policy import MemoryQuery
    from app.persistent_memory import PersistentMemory


_DIRECT_RECALL = re.compile(
    r"(?:今(?:まで)?|私について|保存した)?"
    r"(?:何を覚えて(?:る|いる|いますか|います|るの)?|(?:長期)?記憶(?:の)?一覧|覚えていること(?:の)?一覧)"
    r"(?:を?(?:見せて|見せてください|教えて|教えてください))?"
)
_RECORD_RECALL_TAIL = re.compile(
    r"(?:何|なに|なん)(?:と|を)(?:登録|記録|保存)"
    r"(?:して(?:い)?[たる]|した|しました|していま(?:す|した))"
    r"(?:の?か|ん?だっけ|っけ|の)?"
    r"(?:[、,\s]*(?:覚えて(?:いる|る)(?:かな|の|か)?|教えて(?:ください)?))?[。!?]*$"
)
_HOW_TO = re.compile(
    r"どう(?:すれば|や(?:る|って)|作れば|設定すれば)|"
    r"(?:作り方|使い方|直し方|方法|やり方)(?:は|を教えて|って|[?？]|$)"
)
_RECALL_CONTEXT = re.compile(r"以前|前回|この前|前に|覚えて|思い出|私[がのは]|僕[がのは]|過去|さっき|続き")
_MULTI = re.compile(r"比較|両方|それぞれ|全部|一覧|違い|共通|まとめて")
_DECISION_REQUEST = re.compile(
    r"(?:決めた|選んだ|採用した|合意した|使った)(?:材料|素材|部材|方法|手順|やり方|案|工夫|方式|道具|方針)"
    r"|(?:以前|前回|当時)の(?:決定|判断|方針|採用品)"
)
_COMBINE_INPUTS = re.compile(r"踏ま|組み合わせ|両立|照合|に沿って|を満た")
_CONSTRAINT_WORD = r"(?:制約|制限|条件|上限|枠内|以内)"
_CONSTRAINT_RE = re.compile(_CONSTRAINT_WORD)
_REVIEW_INPUTS = re.compile(r"(?:と|および|それぞれ)[^。！？!?\n]{0,24}(?:工夫|方法|手順|方針)")
_REVIEW_ACTION = re.compile(r"確認|見直|確かめ|振り返|整理")
_DECISION_EVIDENCE = re.compile(r"(?:選んだ|決めた|採用した|合意した|方針とした|を使った|(?:方法|案|こと)にした)")
_UNCONFIRMED_DECISION = re.compile(r"^(?:わけでは|とは(?:限|言)|かも|かどうか|と思う|という仮定|という案)")
_DECISION_FILLERS = re.compile(r"利用者が直前まで話したこと|会話中の対象|以前|当時|あのとき|一緒に|しずくと")
_CONSTRAINT_ALIASES = (
    (frozenset({"電源", "給電", "電力", "電池"}), r"電源|給電|電力|電池|バッテリー"),
    (frozenset({"予算", "費用", "コスト"}), r"予算|費用|コスト|金額"),
)
_GENERIC_COLOR_FIELDS = frozenset({"配色", "色合い", "色味", "カラー", "色"})
_COLOR_FIELD = re.compile(r"(?:(.+?)(?:の)?)?(?:配色|色合い|色味|カラー|色)$")
_COLOR_RECALL = (
    r"(?:の(?:(?:現在|今|いま|現行|最新版|以前|当時|前回)(?:時点)?(?:で)?の)?"
    r"(?:配色|色合い|色味|カラー|色)|(?:は|が|を|だけ)[^。！？!?、\n]{0,8}(?:何色|どんな色))"
)
_COMPONENT_PREFIX = re.compile(r"[一-龯々ァ-ヺーa-z0-9_]")
_SCOPE = {
    "雑談": "casual", "相談": "consultation", "学習": "learning", "開発": "development",
    "casual": "casual", "consultation": "consultation", "learning": "learning", "development": "development",
}
_WORD = re.compile(r"[ァ-ヺー]{2,24}|[一-龯々]{2,16}|[a-z][a-z0-9_+-]{1,24}", re.IGNORECASE)
_TAG_TOKEN = re.compile(r"[a-z][a-z0-9_+-]*$", re.IGNORECASE)
_TOPIC_PARTICLE = re.compile(r"[」』]?(?:は|の|を|が|について|と比べ)")
_NAMED_PLACE = re.compile(
    r"[一-龯々ァ-ヺー]{2,18}(?:資料館|展示館|美術館|博物館|図書館|水族館|公園|工房|会館|ホール|駅)"
    r"(?=の|は|から|へ)"
)
_ATTRS = frozenset({
    "場所", "会場", "経路", "道順", "開園時間", "営業時間", "開始時刻", "時間", "期間",
    "日時", "配色", "色", "色合い", "料金", "値段", "価格", "所要時間", "開催場所", "期限", "定価",
})


def is_inventory_request(normalized_query: str) -> bool:
    return bool(_DIRECT_RECALL.fullmatch(normalized_query))


@dataclass(frozen=True, slots=True)
class _Facet:
    ask: re.Pattern[str]
    evidence: tuple[re.Pattern[str], ...]
    omit_clock: bool
    kind: str


def _facet(ask: str, *evidence: str, omit_clock: bool = False, kind: str = "") -> _Facet:
    return _Facet(re.compile(ask), tuple(re.compile(item, re.IGNORECASE) for item in evidence), omit_clock, kind)


_CLOCK = r"(?<!\d)(?:[01]?\d|2[0-3])[:：][0-5]\d(?!\d)|[0-9一二三四五六七八九十]{1,3}時(?!間)|正午|午前中|夕方"
_CLOCK_WITH_MINUTES = re.compile(
    r"[0-9一二三四五六七八九十]{1,3}\s*時(?!間)(?:\s*[0-9一二三四五六七八九十]{1,3}\s*分|半)?"
)
_FACETS = (
    _facet(
        r"(?:開園|開館|営業|開店|閉園|閉館|閉店)(?:時間|時刻|は何時)|何時.{0,6}(?:開く|閉まる)",
        r"開園|開館|営業|開店|閉園|閉館|閉店|(?:開|閉)[くきけま]", _CLOCK,
    ),
    _facet(
        r"何(?:分|時間|秒)(?:間)?(?:ある|かか|ぐらい|ほど|だ|経|遅|早|続|です|[？?]|$)|"
        r"所要時間|(?:どのくらい|どれくらい).{0,9}時間|時間は(?:どれほど|どのくらい)",
        r"(?:[0-9一二三四五六七八九十百]+(?:\.\d+)?\s*(?:分間?|時間|秒間?)|半日|半時間|数分|数時間)",
        omit_clock=True,
    ),
    _facet(r"何時(?!間)|開始時刻|終了時刻", _CLOCK),
    _facet(
        r"いくら(?:です|だ|に|[?？]|$)|価格|値段|料金は|(?:参加費|入場料|受講料)(?:は|を|[?？]|$)|何円",
        r"(?:\d[\d,.]*|[一二三四五六七八九十百千万]+)円|無料|¥\d",
    ),
    _facet(
        r"何色|色合いは|の色[はがを]",
        r"(?:赤|青|白|黒|黄|緑|橙|紫|紺|藍|茶|桃|灰|金|銀)(?:色|い|[。、をにの]|$)|"
        r"真っ(?:赤|青|白|黒)|深緑|黄色|ピンク|オレンジ|グレー|ベージュ|ネイビー|シアン|マゼンタ|#[a-f0-9]{6}|"
        # A specifically labeled color value need not be in the usual palette.
        r"(?:色(?:味|合い|設定)?|配色)(?:は|を|が|[:：])\s*(?!特色|景色|顔色|彩色|配色)"
        r"(?:[一-龯々]{1,6}|[ァ-ヺー]{2,12})色(?=$|[\s、。!！?？をでにだと])",
        kind="color",
    ),
    _facet(
        r"(?:開催|実施|集合|作業|定例|会議|展示)(?:の)?(?:場所|会場)|会場はどこ",
        r"(?:会場|開催場所|集合場所)は|(?:室|館|ラボ|ホール|駅(?:前)?|広場|公園|校|町|スタジオ)(?:で|にて|に集合|[。！!])",
    ),
    _facet(
        r"行き方|道順|アクセス方法|どう行けば",
        r"徒歩|乗り換え|乗換|右折|左折|出口|順路|経路線|から.{1,18}(?:を通|経由|行く)",
    ),
)


def _canonical(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().strip()


def canonical_scope(value: str | None) -> str | None:
    if value is None:
        return None
    key = " ".join(_canonical(value).split())
    return _SCOPE.get(key, key) or None


def _contains(text: str, key: str) -> bool:
    """Keep English identifier snippets from matching inside unrelated identifiers."""
    return next(_mentions(text, key), None) is not None


def _mentions(text: str, key: str) -> Iterator[re.Match[str]]:
    literal = re.escape(key)
    if _TAG_TOKEN.fullmatch(key):
        literal = rf"(?<![a-z0-9_+-]){literal}(?![a-z0-9_+-])"
    return re.finditer(literal, text)


@dataclass(frozen=True, slots=True)
class EvidenceQuery:
    facets: tuple[_Facet, ...]
    topics: tuple[str, ...]
    subjects: tuple[str, ...]
    scene: str | None
    bypass: bool = False
    known_topics: tuple[str, ...] = ()
    lookalike_topics: tuple[str, ...] = ()

    @classmethod
    def classify(
        cls, literal: str, expanded: str, records: tuple[PersistentMemory, ...], plan: MemoryQuery | None,
        *, topic_catalog: tuple[str, ...] = (),
    ) -> EvidenceQuery:
        direct = _canonical(literal)
        text = _canonical(expanded)
        record_texts = tuple(_canonical(row.content) for row in records)
        tags = {_canonical(row.timeline.topic) for row in records if row.timeline.topic} | {
            _canonical(label) for label in topic_catalog
        }
        facets = tuple(facet for facet in _FACETS if facet.ask.search(direct))
        required = tuple(_canonical(name) for name in plan.required_topics) if plan else ()
        mentioned = required or _maximal_tags(direct, tags) or _unmatched_prefix(direct, tags)
        mentioned = mentioned or _maximal_tags(text, tags)
        known = mentioned
        # A named venue before a particle is treated as an explicitly requested subject even for basic
        # manual notes (no topic tag). This rule is deliberately limited to recognizable place forms.
        if not mentioned and facets:
            mentioned = tuple(dict.fromkeys(_NAMED_PLACE.findall(direct) or _NAMED_PLACE.findall(text)))
        attributes = _ATTRS | {
            _canonical(row.timeline.attribute) for row in records
            if row.timeline.attribute and row.timeline.topic and _canonical(row.timeline.topic) in known
        }
        subjects: set[str] = set()
        for topic in mentioned:
            for match in re.finditer(rf"{re.escape(topic)}の", text):
                subject = _WORD.match(text, match.end())
                if subject and subject.group() not in attributes and any(
                    _contains(doc, subject.group()) for doc in record_texts
                ):
                    subjects.add(subject.group())
        # Advice about the world is not necessarily a request to recall owner facts. A direct reference
        # or exact saved topic keeps the memory lane open e.g. “前回の修正方法を教えて”.
        contextual = plan and (plan.mode in {"recent_referent", "semantic_referent"} or plan.temporal or plan.on_date)
        bypass = bool(_HOW_TO.search(direct) and not (
            contextual or _RECALL_CONTEXT.search(direct) or mentioned or facets
        ))
        lookalikes = tuple(sorted(tag for tag in tags if tag not in known and any(name in tag for name in known)))
        return cls(facets, mentioned, tuple(subjects), plan.scene if plan else None, bypass, known, lookalikes)

    def supports(
        self, row: PersistentMemory, *, require_facet: bool = True, require_subject: bool = True,
    ) -> bool:
        body = _canonical(row.content)
        topic = _canonical(row.timeline.topic) if row.timeline.topic else ""
        scope = canonical_scope(row.timeline.scope)
        if scope in _SCOPE.values() and self.scene not in {None, "general", scope}:
            return False
        if self.known_topics:
            if topic and topic not in self.known_topics:
                return False
            if not topic and not set(self.known_topics).intersection(
                _maximal_tags(body, {*self.known_topics, *self.lookalike_topics}),
            ):
                return False
        if self.topics and topic not in self.topics and not any(_contains(body, name) for name in self.topics):
            return False
        if require_subject and self.subjects and not any(_contains(body, name) for name in self.subjects):
            return False
        if not require_facet or not self.facets:
            return True
        facet = self.facets[0]  # Specific slots win when several overlap (“開園時間は何時”).
        anchored = self.subjects or (self.topics if topic not in self.topics else ())
        segments = re.split(r"[。!！?？;；\n\r]", body) if anchored else (body,)
        for clause in segments:
            if anchored and not any(_contains(clause, name) for name in anchored):
                continue
            # “青岬” or “金星” is a name, not evidence of a color.
            values = clause.replace(topic, " ") if topic else clause
            if facet.omit_clock:
                values = without_clock_minutes(values)
            if all(pattern.search(values) for pattern in facet.evidence):
                return True
        return False


def without_clock_minutes(value: str) -> str:
    return _CLOCK_WITH_MINUTES.sub(" ", value)


def _maximal_tags(text: str, tags: set[str]) -> tuple[str, ...]:
    spans = [(match.start(), match.end(), tag) for tag in tags if len(tag) >= 2 for match in _mentions(text, tag)]
    # Drop an alias *inside* a longer mention, not a separately named subject elsewhere in the message.
    maximal: dict[str, None] = {}
    furthest = -1
    for _, right, tag in sorted(spans, key=lambda span: (span[0], -span[1], span[2])):
        if right > furthest:
            maximal.setdefault(tag, None)
            furthest = right
    return tuple(maximal)


def _unmatched_prefix(text: str, tags: set[str]) -> tuple[str, ...]:
    """Do not substitute a superstring topic when the exact named note no longer exists."""
    matches = []
    for tag in tags:
        if len(tag) < 4 or tag[:3] not in text:
            continue
        for length in range(len(tag) - 1, 2, -1):
            prefix = tag[:length]
            if any(_TOPIC_PARTICLE.match(text, place.end()) for place in _mentions(text, prefix)):
                matches.append(prefix)
                break
    return tuple(sorted(set(matches), key=lambda label: (-len(label), label)))


def wants_multiple(literal_query: str) -> bool:
    return bool(_MULTI.search(literal_query))


def typed_color_fields(literal_query: str, labels: set[str]) -> tuple[set[str], set[str]]:
    """Choose a declared color slot by component rather than by the note's vocabulary."""
    literal = _canonical(literal_query)
    catalog, general = set(), set()
    matches: list[tuple[int, int, str]] = []
    shadowed = False
    for label in labels:
        if label in _GENERIC_COLOR_FIELDS:
            catalog.add(label)
            general.add(label)
            continue
        match = _COLOR_FIELD.fullmatch(label)
        if match is None:
            continue
        catalog.add(label)
        subject = match[1]
        assert subject is not None  # Unscoped names were handled above.
        for span in re.finditer(rf"(?P<subject>{re.escape(subject)}){_COLOR_RECALL}", literal):
            start, end = span.span("subject")
            if start and _COMPONENT_PREFIX.fullmatch(literal[start - 1]):
                shadowed = True  # e.g. 針 inside a different, unrecorded component 秒針.
                continue
            matches.append((start, end, label))
    # E.g. if the user says 秒針, don't expand it to the separately registered 針 as well.
    matched = {
        label for left, right, label in matches
        if not any(a <= left and right <= b and (a, b) != (left, right) for a, b, _ in matches)
    }
    return catalog, matched or (set() if shadowed else general)


def names_constraint(attribute: str, literal_query: str) -> bool:
    literal = _canonical(literal_query)
    return any(attribute in labels and re.search(
        rf"(?:{aliases})[^。！？!?、\n]{{0,8}}{_CONSTRAINT_WORD}", literal,
    ) for labels, aliases in _CONSTRAINT_ALIASES)


def links_current_constraint_and_prior_decision(query: str) -> bool:
    literal = _canonical(query)
    return bool(
        (_DECISION_REQUEST.search(literal) and _COMBINE_INPUTS.search(literal))
        or (_CONSTRAINT_RE.search(literal) and _REVIEW_INPUTS.search(literal) and _REVIEW_ACTION.search(literal))
    )


def asks_for_prior_decision(query: str) -> bool:
    return bool(_DECISION_REQUEST.search(_canonical(query)))


def prior_decision_scores(
    query: str, topics: tuple[str, ...], rows: tuple[PersistentMemory, ...],
) -> dict[str, float]:
    # A shared entity alone isn't a match: the historical decision must also match the actual problem.
    def without_boilerplate(value: str) -> str:
        value = _canonical(value)
        for label in sorted(topics, key=len, reverse=True):
            value = value.replace(label, " ")
        return _DECISION_FILLERS.sub(" ", _DECISION_EVIDENCE.sub(" ", value))

    probe = without_boilerplate(query)
    eligible = tuple(
        row for row in rows if row.timeline.horizon == "episode" and _has_asserted_decision(row.content)
    )
    scores = sparse_scores(probe, eligible)
    phrases = _decision_phrases(probe)
    lighting = _lighting_directions(probe)
    for row in eligible:
        # E.g. 光をやわらげた / 光をやわらげる share a distinctive phrase but only one
        # informative bigram. This escape hatch is confined to confirmed decision episodes.
        record = without_boilerplate(row.content)
        shared = phrases.intersection(_decision_phrases(record))
        if shared:
            scores[row.id] = max(scores[row.id], min(.40, .14 + .04 * len(shared)))
        outcome = _lighting_directions(record)
        if lighting and outcome:
            # A general request to adjust illumination can use a confirmed decrease or increase.
            # A specifically opposite direction is not evidence for that request.
            if lighting & outcome or "adjust" in lighting:
                scores[row.id] = max(scores[row.id], .24)
            else:
                scores[row.id] = 0.0
    return scores


def _lighting_directions(text: str) -> set[str]:
    out = set()
    for clause in re.split(r"[。!?！？、\n]", text):
        if not re.search(r"明るさ|光量|照度|輝度|まぶしさ|光", clause):
            continue
        if re.search(r"弱め|やわらげ|和らげ|抑え|(?:明るさ|光量|照度|輝度)を落と|減光|暗く", clause):
            out.add("down")
        if re.search(r"強め|増や|上げ|明るく", clause):
            out.add("up")
        if re.search(r"調整|調節", clause):
            out.add("adjust")
    return out


def _decision_phrases(text: str) -> set[str]:
    return {
        group[index:index+6] for group in re.findall(r"[一-龯々ァ-ヺーぁ-ゖ]+", text)
        for index in range(len(group) - 5) if _INFORMATIVE.search(group[index:index+6])
    }


def _has_asserted_decision(text: str) -> bool:
    for clause in re.findall(r"[^。!?！？\n]+[!?！？]?", _canonical(text)):
        if not clause.endswith(("?", "？")) and any(
            not _UNCONFIRMED_DECISION.match(clause[match.end():].lstrip())
            for match in _DECISION_EVIDENCE.finditer(clause)
        ):
            return True
    return False


def supports_recent_fact(query: str, statement: str, *, referent: bool = False) -> bool:
    """Recognize relevant user-supplied evidence, not an earlier assistant answer."""
    literal = _canonical(query)
    body = _canonical(statement)
    # Preserve question marks on original clauses so questions aren't promoted to evidence.
    clauses = re.findall(r"[^。!?;\r\n]+[!?]?", body)
    if not clauses:
        return False
    facet = next((value for value in _FACETS if value.ask.search(literal)), None)
    query_anchors = _grams(literal)
    for clause in clauses:
        if re.search(r"[?]|かもしれ|気がする|知らない|わからない|だと思う", clause):
            continue
        if facet:
            value = without_clock_minutes(clause) if facet.omit_clock else clause
            if not all(pattern.search(value) for pattern in facet.evidence):
                continue
        if len(query_anchors & _grams(clause)) >= 3 or (referent and facet and len(clauses) == 1):
            return True
    return False


_INFORMATIVE = re.compile(r"[a-z0-9ァ-ヺー一-龯々]", re.IGNORECASE)


def _grams(text: str) -> set[str]:
    # Discard inflection-only matches, and never create grams between unrelated clauses.
    blocks = re.split(r"[、。;；!！?？\n\r]", text)
    return {
        gram for block in blocks for norm in (normalize_for_retrieval(block),)
        for n in (2, 3) for index in range(len(norm) - n + 1) for gram in (norm[index:index + n],)
        if _INFORMATIVE.search(gram)
    }


def sparse_scores(query: str, records: tuple[PersistentMemory, ...]) -> dict[str, float]:
    """IDF weights reduce accidental overlap from corpus boilerplate without a tokenizer dependency."""
    input_grams = _grams(query)
    normalized_query = normalize_for_retrieval(query)
    corpus = {row.id: _grams(row.content) for row in records}
    frequency = Counter(gram for grams in corpus.values() for gram in (grams & input_grams))
    weights = {
        gram: math.log1p((len(records) + 1) / (frequency[gram] + 1)) * (1.5 if len(gram) == 3 else 1.0)
        for gram in input_grams
    }
    cumulative = [0.0]
    for weight in sorted(weights.values(), reverse=True):
        cumulative.append(cumulative[-1] + weight)
    result = {}
    for row in records:
        body = normalize_for_retrieval(row.content)
        # One required lexical route for exact approved snippets. Don't treat a common 1–2 char anchor as a fact.
        if min(len(normalized_query), len(body)) >= 3 and (normalized_query in body or body in normalized_query):
            result[row.id] = 2.5
            continue
        common = corpus[row.id] & input_grams
        bigrams = sum(len(gram) == 2 for gram in common)
        if bigrams < 2 and not (len(normalized_query) <= 4 and body.startswith(normalized_query)):
            result[row.id] = 0.0
            continue
        hit = sum(weights[gram] for gram in common)
        denominator = cumulative[min(len(input_grams), len(corpus[row.id]))]
        result[row.id] = min(1.0, hit / denominator) if denominator else 0.0
    return result


def topical_record_recall_scores(query: str, records: tuple[PersistentMemory, ...]) -> dict[str, float] | None:
    """For a topical 'what did I record?' question, the recording verb is not evidence."""
    literal = _canonical(query)
    tail = _RECORD_RECALL_TAIL.search(literal)
    if tail is None:
        return None
    topic = literal[:tail.start()]
    anchors = {gram for gram in _grams(topic) if len(gram) == 3}
    if not anchors:
        return None  # Not a topical question; retain the ordinary lookup behavior.
    scores = sparse_scores(topic, records)
    return {row.id: scores[row.id] if anchors & _grams(row.content) else 0.0 for row in records}
