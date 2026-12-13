"""Commit gate for model-proposed owner memories. No models or tools run here."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from difflib import SequenceMatcher
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt

from app.automatic_evidence import AutomaticMemoryEvidence, OwnerMemorySignal, contains_sensitive_memory_text
from app.experience_evidence import EvidenceReference, TurnId
from app.longitudinal_memory import (
    SHARED_DECISION_ATTRIBUTE,
    MemorySourceRef,
    MemoryTimeline,
    shared_decision_content,
)
from app.memory_hypothesis import (
    HYPOTHESIS_ATTRIBUTE,
    is_hypothesis,
    refute_hypothesis,
    store_hypothesis,
)
from app.memory_relevance import canonical_scope
from app.persistent_memory import (
    InactiveMemoryError,
    MemoryFacet,
    MemoryKind,
    MemoryRevisionError,
    PersistentMemory,
    PersistentMemoryStore,
    normalize_for_retrieval,
)
from app.shared_decision_recall import is_shared_decision

SemanticClaim = Literal[
    "owner_fact", "owner_preference", "owner_experience", "owner_decision",
    "current_activity", "temporary", "inference",
]
SemanticOperation = Literal["create", "correct", "change"]
WriteStatus = Literal["saved", "duplicate", "discarded"]
MAX_SEMANTIC_DRAFTS = 6
MAX_SEMANTIC_TURNS = 6
MAX_SEMANTIC_WINDOW_CHARS = 2300
HYPOTHESIS_DOMAINS = frozenset({"learning_support", "workflow_support", "presentation_format"})

_JST = timezone(timedelta(hours=9))
_DELIMIT = re.compile(r"[。！？!?；;\n]|(?:でも|けれど|だけど|ちなみに|それと|一方で)[、，\s]+")
_OPT_OUT = re.compile(
    r"(?:覚え|記憶し|保存し|記録し|残さ|書き留め)(?:ないで|なくても?(?:いい|大丈夫)|ないように)|"
    r"(?:今の|この|さっきの)(?:会話|話|発言|内容).{0,8}忘れて|"
    r"(?:外部|クラウド|OpenAI)(?:に|へ)送らないで|内緒|オフレコ|秘密にして|ここだけの話",
    re.IGNORECASE,
)
_UNSUPPORTED = re.compile(
    r"(?:[？?]|仮に|たとえば|例えば|架空|冗談|もしか|もし|としたら|だとしたら|だったら|ならば|"
    r"かもしれ|かも(?:[、，。!?！？]|ね|な|$)|(?:と|って)(?:思う|思った|聞いた)|"
    r"らしい|とのこと|他人の|という設定|仮定|未定|決めていない|迷って(?:いる|る)|"
    r"(?:友人|友達|同僚|家族|母|父|兄|姉|弟|妹|先生|先輩|後輩|彼女?)(?:は|が))"
)
_TEMPORARY = re.compile(
    r"今日(?:だけ|に限|は)|今(?:だけ|の気分)|今夜(?:だけ|は)|今回(?:だけ|は)|"
    r"この(?:場|回)(?:だけ|に限|では)|一時的|ひとまず|試しに"
)
_MISSTATEMENT = re.compile(
    r"記憶違い|思い違い|見間違い|(?:言い|伝え|読み|数え)(?:間違|違)(?:い|えた|えました)|"
    r"勘違い|誤り(?:だった|でした)"
)
_CORRECT = re.compile(r"訂正|言い間違|じゃなく|ではなく|(?<![いえ])違(?:って|う)|誤り|" + _MISSTATEMENT.pattern)
_CHANGE = re.compile(
    r"変わ(?:った|りました|って)|変え(?:た|ました|て)|切り替え(?:た|ました|て)|"
    r"移(?:った|行した)|(?:し直|やり直|改め|切替え|入れ替え|組み替え)(?:した|た|しました)|"
    r"前は.{1,90}今(?:は|では)|以前は.{1,90}今(?:は|では)"
)
_PAST_STATE = re.compile(r"前は|以前|当時|元は|もともと|だった|でした|してた|していた")
_PRESENT_STATE = re.compile(r"(?:今|最近|この頃)(?:は|では|から)|(?:今日|きょう|昨日|きのう)から|これからも|今後も")
_RETRACTION = re.compile(r"取り消|撤回|未定|保留|(?:まだ|実際は).{0,18}決めて(?:い)?ない|なかったことに")
_HYPOTHETICAL_CUE = re.compile(r"[？?]|仮に|もし|たとえば|例えば|冗談|かもしれ|(?:と|って)(?:聞いた|書いてあった)")
_COUNT = re.compile(r"[〇零一二三四五六七八九十百千万\d]+(?:枚|個|人|本|点|冊|台|回|箱|分|日|週間|年|円)")
_CONTINUATION_ONLY = re.compile(r"(?:続けて(?:る|いる)|続いて(?:る|いる))のは|(?:これまで|前)と同じ|相変わらず")
_ACTIVITY_WORD = re.compile(r"試作|制作|開発|練習|設計|執筆|作業|収集|工房")
_NEW_ACTIVITY = re.compile(r"新しく|新規に|別(?:件|の作品)|始めた|立ち上げた")
_REPORTED = re.compile(r"(?:と|って)(?:言った|言って|書いてあった|説明された)")
_QUALIFYING_TAIL = re.compile(
    r"^\s*(?:(?:という|な|っていう)?(?:わけ|意味|こと)?(?:では|じゃ)ない|"
    r"じゃなく|ではなく|とは限らな|かも|と(?:思う|聞いた)|って(?:言った|聞いた)|"
    r"だったら|ならば|かどうか)"
)
_DENIED_CUE = re.compile(
    r"^\s*(?:だった|でした|なんだ|です|だ)?\s*(?:とは?|って)?\s*"
    r"(?:言った|思った|聞いた|話した|言って(?:いる|る)?)?\s*(?:という)?"
    r"(?:わけ|訳|意味|こと)?\s*(?:では|じゃ|で)\s*(?:ない|なく|なかった)"
)
_NUMERIC = re.compile(r"[0-9０-９]+(?:[.．][0-9０-９]+)?")
_NO_METADATA = re.compile(r"[\r\n<>\[\]{}=:：]")
_FORBIDDEN_ATTR = {"shareddecision", "方針", "人格", "行動方針"}
_DECISION_UNFINAL = re.compile(
    r"どう(?:かな|しよう)|に(?:しよう|し|する)か(?:な|どうか)|に(?:し|する)つもり|にする予定|"
    r"(?:選ぶ|決める|採用する)(?:つもり|予定|か(?:な|どうか))|"
    r"に(?:し|選ば)ない|を(?:選ば|採用し)ない|ことにはなっていない|まだ決まって|"
    r"案として|候補(?:の一つ|に残)|(?:誰か|みんな|彼ら|チーム)(?:は|が)|"
    r"(?:した|決めた|選んだ|採用した)(?:という)?(?:わけ|訳|こと)?(?:では|じゃ)な|"
    r"(?:が(?:いい|よさそう|好き)|かどうか|検討中)(?:ね|な|です)?[。！!、，\s]*$"
)
_DECISION_REVERSAL = re.compile(
    r"取り消|撤回|白紙|保留|なかったこと|未定|まだ.{0,12}決めてない|"
    r"やめ(?:る|た|とく)|変更し|選び直|考え直|決め直|ではなく|じゃなく|"
    r"(?:やっぱり|代わりに).{0,65}(?:に(?:する|した|しよう|決め)|を(?:選|採用))"
)
_DECISION_REFERENCE = re.compile(r"それ|そっち|こっち|こちら|その方|その案|前者|後者|いまの案")
_DECISION_CONDITIONAL = re.compile(r"(?:だった|だとした|するな|できた|できるな)ら|もし|仮に")
_DECISION_TRIAL = re.compile(r"試しに|ひとまず|暫定(?:で|的)|仮決め|様子見|今の気分")
_SINGLE_IDEOGRAPH = re.compile(r"[一-龠]")
_JAPANESE_PARTICLE = frozenset("はがをのにとでへやもから")
_DECISION_OPTION_UNSUPPORTED = re.compile(
    r"仮に|もし|たとえば|例えば|架空|冗談|(?:と|って)(?:聞いた|書いてあった)|"
    r"(?:友人|友達|同僚|家族|先生|先輩|後輩)(?:は|が)"
)
_DECISION_AMBIGUOUS_LABEL = frozenset({
    "これ", "それ", "あれ", "こっち", "そっち", "あっち", "こちら", "そちら",
    "その案", "この案", "前者", "後者", "二番目",
})
_SHARED_POSITION_ONLY = frozenset({"右", "左", "上", "下", "中央", "真ん中", "上段", "下段", "手前", "奥"})

# Only spelling variants of labels, not a set of text patterns used to infer claims.
_ATTRIBUTE_ALIASES = {
    "嗜好": "好み", "好き嫌い": "好み", "希望": "希望", "進行状況": "進捗",
    "取り組み": "活動", "作業": "活動", "経験": "出来事", "エピソード": "出来事",
    "目標設定": "目標", "現状": "状態", "現在値": "状態",
}


class SemanticTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: TurnId
    message: str = Field(min_length=1, max_length=1000)
    recorded_at: AwareDatetime


ADOPTED_DECISION_TOPIC = "adopted_decision"
ADOPTED_DECISION_VALUE = "unchanged_choice"


class AdoptedDecisionAnchor(BaseModel):
    """Opaque permission to assess reason-only correction of a recent decision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: TurnId
    revision: StrictInt = Field(ge=1)
    turn_id: TurnId
    purpose: Literal["correct_reason"] = "correct_reason"


class SharedDecisionDetails(BaseModel):
    """Owner-only fields for an actual choice, separate from general facts and preferences."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    commit_evidence: StrictInt = Field(ge=0, lt=3)
    reason: str | None = Field(default=None, min_length=2, max_length=120)
    options: tuple[Annotated[str, Field(min_length=1, max_length=32)], ...] = Field(default=(), max_length=4)
    conditions: tuple[Annotated[str, Field(min_length=2, max_length=48)], ...] = Field(default=(), max_length=2)
    correction: Literal["reason", "adopted_reason"] | None = None


class SemanticMemoryDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    claim: SemanticClaim
    facet: MemoryFacet
    operation: SemanticOperation
    topic: str = Field(min_length=1, max_length=64)
    attribute: str = Field(min_length=1, max_length=32)
    value: str = Field(min_length=1, max_length=145)
    evidence: tuple[EvidenceReference, ...] = Field(min_length=1, max_length=3)
    target_id: TurnId | None
    previous_value: str | None = Field(max_length=145)
    time_hint: str | None = Field(max_length=32)
    context: str | None = Field(default=None, max_length=100)
    scope_hint: str | None = Field(default=None, min_length=2, max_length=64)
    revision_authority: EvidenceReference | None = None
    shared_decision: SharedDecisionDetails | None = None


class MemoryRevisionAssessment(BaseModel):
    """Independent interpretation using indices, never free-text evidence or new values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_index: StrictInt = Field(ge=0, lt=MAX_SEMANTIC_DRAFTS)
    relation: Literal["prior_claim_was_wrong", "prior_state_later_changed"]
    intent_evidence: StrictInt = Field(ge=0, lt=3)
    new_value_evidence: StrictInt = Field(ge=0, lt=3)
    old_value_evidence: StrictInt | None = Field(ge=0, lt=3)


@dataclass(frozen=True, slots=True)
class VerifiedMemoryRevision:
    """Request-local link between verified evidence and the exact compared snapshot."""

    assessment: MemoryRevisionAssessment
    target: MemorySourceRef
    draft_hash: str
    window_hash: str


def _window_digest(turns: tuple[SemanticTurn, ...]) -> str:
    return sha256("\0".join(row.model_dump_json() for row in turns).encode()).hexdigest()


def bind_memory_revision(
    assessment: MemoryRevisionAssessment, target: MemorySourceRef, draft: SemanticMemoryDraft,
    turns: tuple[SemanticTurn, ...],
) -> VerifiedMemoryRevision:
    """The provider binds an accepted model assessment; the writer rechecks it before applying."""
    return VerifiedMemoryRevision(
        assessment, target, sha256(draft.model_dump_json().encode()).hexdigest(), _window_digest(turns),
    )


@dataclass(frozen=True, slots=True)
class SemanticWriteDecision:
    index: int
    status: WriteStatus
    reason: str
    memory_id: str | None = None


@dataclass(frozen=True, slots=True)
class SemanticWriteResult:
    saved: tuple[PersistentMemory, ...]
    decisions: tuple[SemanticWriteDecision, ...]


@dataclass(frozen=True, slots=True)
class _Grounded:
    index: int
    draft: SemanticMemoryDraft
    kind: MemoryKind
    content: str
    timeline: MemoryTimeline
    evidence: AutomaticMemoryEvidence
    target: PersistentMemory | None


def safe_semantic_turn(message: str) -> bool:
    """May enter the separate opted-in reflection window, not proof of a claim."""
    normalized = unicodedata.normalize("NFKC", message)
    if contains_sensitive_memory_text(message) or contains_sensitive_memory_text(normalized):
        return False
    return not _OPT_OUT.search(normalized)


def _evidence_statement(message: str, start: int, end: int) -> tuple[str, str]:
    """Return the containing statement and the suffix, not just the model's excerpt."""
    left = next((match.end() for match in reversed(list(_DELIMIT.finditer(message, 0, start)))), 0)
    ends_here = any(match.end() == end for match in _DELIMIT.finditer(message, start, end))
    last = None if ends_here else _DELIMIT.search(message, end)
    right = end if ends_here else last.end() if last else len(message)
    return message[left:right], message[end:right]


def _reject_statement(whole: str, operation: SemanticOperation, *, historical_report: bool = False) -> bool:
    if _UNSUPPORTED.search(whole):
        return True
    return bool(_REPORTED.search(whole)) and not (
        historical_report or operation == "correct" and _CORRECT.search(whole)
    )


def _inside_quote(prefix: str) -> bool:
    pairs = {"「": "」", "『": "』", "“": "”", "`": "`", '"': '"'}
    stack: list[str] = []
    for char in prefix:
        if stack and char == stack[-1]:
            stack.pop()
        elif char in pairs:
            stack.append(pairs[char])
    return bool(stack)


def supports_decision_statement(message: str, start: int, end: int) -> bool:
    """A verbatim fragment can still be part of a question or denial."""
    whole, tail = _evidence_statement(message, start, end)
    return not _reject_statement(whole, "create") and not _QUALIFYING_TAIL.match(tail)


def _normalized_attribute(label: str) -> str:
    raw = unicodedata.normalize("NFKC", label).strip()
    return _ATTRIBUTE_ALIASES.get(raw, raw)


def _key(topic: str | None, attribute: str | None) -> tuple[str, str] | None:
    if not topic or not attribute:
        return None
    return normalize_for_retrieval(topic), normalize_for_retrieval(_normalized_attribute(attribute))


def _slot(timeline: MemoryTimeline) -> tuple[str, str, str | None] | None:
    key = _key(timeline.topic, timeline.attribute)
    return (*key, canonical_scope(timeline.scope)) if key is not None else None


def _contains_print(text: str, literal: str) -> bool:
    # Accept typography changes, not invented synonyms or embedded numeric IDs.
    haystack = unicodedata.normalize("NFKC", text).casefold()
    needle = unicodedata.normalize("NFKC", literal).casefold()
    if not needle:
        return False
    left = r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", needle) else ""
    right = r"(?![a-z0-9])" if re.search(r"[a-z0-9]$", needle) else ""
    return bool(re.search(left + re.escape(needle) + right, haystack))


def _owner_surface(text: str) -> str:
    # A quoted title or a sentence the owner is re-reporting is not itself a
    # change/correction marker. Verify intent in the surrounding owner speech.
    pairs = {"「": "」", "『": "』", "“": "”", "`": "`", '"': '"'}
    stack: list[str] = []
    output: list[str] = []
    for char in text:
        if stack and char == stack[-1]:
            stack.pop()
        elif char in pairs:
            if not stack:
                output.append(" ")
            stack.append(pairs[char])
        elif not stack:
            output.append(char)
    return "".join(output)


def _affirmed_cue(text: str, marker: re.Pattern[str]) -> bool:
    exclusion = _HYPOTHETICAL_CUE if marker is _RETRACTION else _UNSUPPORTED
    for clause in _DELIMIT.split(_owner_surface(text)):
        if exclusion.search(clause):
            continue
        if any(not _DENIED_CUE.match(clause[match.end():]) for match in marker.finditer(clause)):
            return True
    return False


def _prior_misstatement(
    draft: SemanticMemoryDraft, turns: dict[str, SemanticTurn], latest: SemanticTurn,
) -> bool:
    index = tuple(turns).index(latest.turn_id)
    if index == 0 or not _contains_print(latest.message, draft.topic):
        return False
    earlier = tuple(turns.values())[index - 1]
    # Suppress a competing create when the immediately preceding turn names
    # the same object and explicitly says its previous record was mistaken.
    return any(
        _contains_print(clause, draft.topic) and _affirmed_cue(clause, _MISSTATEMENT)
        for clause in _DELIMIT.split(earlier.message)
    )


def creation_veto(
    draft: SemanticMemoryDraft, turns: tuple[SemanticTurn, ...], comparisons: tuple[tuple[MemoryTimeline, str], ...],
) -> str | None:
    """Cite a changed mind to the right claim before spending on verification."""
    if draft.operation != "create":
        return None
    by_turn = {turn.turn_id: turn for turn in turns}
    assertions = {ref.turn_id for ref in draft.evidence if draft.value.strip() in ref.quote}
    position = max((i for i, turn in enumerate(turns) if turn.turn_id in assertions), default=-1)
    if position < 0:
        return None
    latest = turns[position]
    if _prior_misstatement(draft, by_turn, latest):
        return "unresolved_correction"
    material = (draft.value.strip(), *_COUNT.findall(unicodedata.normalize("NFKC", draft.value)))
    for row in turns[position + 1:]:
        for clause in _DELIMIT.split(row.message):
            if _affirmed_cue(clause, _RETRACTION) and any(_contains_print(clause, item) for item in material):
                # A material value alone isn't enough: a later negative on
                # a different topic must not erase an independent true claim.
                referenced = _contains_print(clause, draft.topic) or (
                    row is turns[position + 1] and re.match(r"\s*(?:それ|さっきの|今の|その(?:案|話|数字))", clause)
                )
                if referenced:
                    return "retracted_create"
    # Context that restates ongoing work after retracting a separate detail
    # is not a second project. Require ONE already-known activity explicitly
    # named by the immediately preceding discussion, not semantic guesswork
    # from the alias in isolation.
    if (
        draft.claim == "current_activity" and _CONTINUATION_ONLY.search(draft.value)
        and not _NEW_ACTIVITY.search(latest.message)
    ):
        prior = turns[max(0, position - 2):position]
        activity_words = set(_ACTIVITY_WORD.findall(draft.value))
        ongoing = {
            timeline.topic for timeline, content in comparisons
            if timeline.topic and timeline.usable_at(latest.recorded_at)
            and (timeline.expires_at is None or timeline.expires_at > latest.recorded_at)
            and (timeline.horizon == "ongoing" or _normalized_attribute(timeline.attribute or "") == "活動")
            and activity_words.intersection(_ACTIVITY_WORD.findall(content))
            and any(_contains_print(row.message, timeline.topic) for row in prior)
        }
        if len(ongoing) == 1 and any(_affirmed_cue(row.message, _RETRACTION) for row in (*prior, latest)):
            return "continued_known_activity"
    return None


def _revision_supported(
    draft: SemanticMemoryDraft, target: PersistentMemory, previous: str, latest: SemanticTurn,
    quotes: list[tuple[SemanticTurn, str, int]], turns: dict[str, SemanticTurn],
    offered: dict[str, PersistentMemory],
) -> bool:
    if not _contains_print(target.content, previous):
        return False
    # Expand only into the existing owner statement containing a valid citation.
    # Corrections often quote the fact without its adjoining predicate or title.
    spans = tuple(
        (row, quote, _evidence_statement(row.message, start, start + len(quote))[0])
        for row, quote, start in quotes
    )
    newest = tuple(quote for row, quote, _ in spans if row.turn_id == latest.turn_id)
    current_statements = tuple(whole for row, _, whole in spans if row.turn_id == latest.turn_id)
    signal = _CORRECT if draft.operation == "correct" else _CHANGE
    cue = any(_affirmed_cue(whole, signal) for whole in current_statements)
    topic = target.timeline.topic or ""
    other_topics = {
        row.timeline.topic for row in offered.values()
        if row.timeline.topic and _key(row.timeline.topic, target.timeline.attribute) != _key(
            target.timeline.topic, target.timeline.attribute,
        )
    }
    if any(
        draft.value.strip() in quote and not _contains_print(whole, topic)
        and any(_contains_print(whole, other) for other in other_topics)
        for row, quote, whole in spans if row.turn_id == latest.turn_id
    ):
        return False
    adjacent = set(tuple(turns)[-2:])
    if target.timeline.scope and not any(
        row.turn_id in adjacent and _contains_print(quote, target.timeline.scope) for row, quote, _ in quotes
    ):
        # Finding a matching row cannot select its application scope for the owner.
        return False
    if direct := draft.revision_authority:
        # A model cannot provide authorization by itself. The owner must explicitly
        # identify both the object and the field together with the edit intent.
        attribute = target.timeline.attribute or ""
        if (
            direct.turn_id == latest.turn_id and direct.quote in newest
            and _contains_print(direct.quote, topic) and _contains_print(direct.quote, attribute)
            and _affirmed_cue(direct.quote, signal)
        ):
            return True
        # An optional shortcut is not evidence. It also does not cancel a
        # separate, fully grounded old/new contrast below.
    # The contrast can be in two neighboring owner turns. The older utterance
    # must itself identify the target; a coincidental old value is not enough.
    old_anchors = tuple(
        (row, whole) for row, quote, whole in spans
        if row.turn_id in adjacent and _contains_print(quote, previous)
        and _contains_print(row.message, topic)
        and (_contains_print(whole, topic) or not any(_contains_print(whole, other) for other in other_topics))
    )
    if not old_anchors:
        return False
    if cue:
        return True
    if draft.operation == "correct":
        # A reported old value is valid *as prior evidence* only when the
        # neighboring quoted passage explicitly identifies that report as a
        # mistake. The final value MUST witness the same subject anew.
        return any(
            row.turn_id != latest.turn_id and _affirmed_cue(whole, _MISSTATEMENT)
            for row, whole in old_anchors
        ) and _contains_print(latest.message, topic)
    return (
        draft.operation == "change"
        and any(_PAST_STATE.search(_owner_surface(whole)) for _, whole in old_anchors)
        and any(_PRESENT_STATE.search(_owner_surface(whole)) for whole in current_statements)
    )


def _unique_short_subject(
    store: PersistentMemoryStore, draft: SemanticMemoryDraft, target: PersistentMemory | None,
) -> str | None:
    """An abbreviated subject is a witness, never authority to select a row."""
    if (draft.operation != "correct" or draft.claim not in {"owner_fact", "owner_preference", "current_activity"}
            or not target or target.timeline.scope or not target.timeline.topic or not draft.previous_value
            or len(normalize_for_retrieval(draft.previous_value)) < 2):
        return None
    topic = target.timeline.topic
    _, sep, subject = topic.rpartition("の")
    if not sep or len(normalize_for_retrieval(subject)) < 2 or any(
        _contains_print(ref.quote, topic) for ref in draft.evidence
    ):
        return None
    # A shortlist is not an exhaustive ambiguity check. No extra rows are
    # sent to the provider or used as sources of evidence.
    active = store.active(limit=500)
    if len(active) >= 500 or any(
        row.id != target.id and (
            _contains_print(row.content, draft.previous_value)
            or _contains_print(row.timeline.topic or "", subject)
        ) for row in active
    ):
        return None
    return subject


def _checked_revision_anchor(
    check: VerifiedMemoryRevision, index: int, draft: SemanticMemoryDraft, target: PersistentMemory,
    turns: dict[str, SemanticTurn], offered: dict[str, PersistentMemory],
    quotes: list[tuple[SemanticTurn, str, int]],
    *, new_literal: str | None = None, short_subject: str | None = None,
) -> bool:
    """Validate identity and evidence, not an arbitrary list of Japanese edit verbs."""
    assessment = check.assessment
    relation = {"correct": "prior_claim_was_wrong", "change": "prior_state_later_changed"}.get(draft.operation)
    if (
        assessment.draft_index != index or assessment.relation != relation
        or check != bind_memory_revision(assessment, check.target, draft, tuple(turns.values()))
        or (check.target.id, check.target.revision, check.target.content_hash)
        != (target.id, target.revision, target.content_hash)
    ):
        return False
    spans = {(row.turn_id, quote): (row, quote, start) for row, quote, start in quotes}
    selected_indices = (assessment.intent_evidence, assessment.new_value_evidence, assessment.old_value_evidence)
    if any(i is not None and not 0 <= i < len(draft.evidence) for i in selected_indices):
        return False

    def resolve(i: int) -> tuple[SemanticTurn, str, int]:
        ref = draft.evidence[i]
        return spans[(ref.turn_id, ref.quote)]

    intent = resolve(assessment.intent_evidence)
    new = resolve(assessment.new_value_evidence)
    old = resolve(assessment.old_value_evidence) if assessment.old_value_evidence is not None else None
    latest_id = next(reversed(turns))
    adjacent_ids = set(tuple(turns)[-2:])
    if (
        new[0].turn_id != latest_id or intent[0].turn_id not in adjacent_ids
        or (old is not None and old[0].turn_id not in adjacent_ids)
        or (draft.value.strip() if new_literal is None else new_literal) not in new[1]
    ):
        return False

    def statement(span: tuple[SemanticTurn, str, int]) -> str:
        row, quote, start = span
        return _evidence_statement(row.message, start, start + len(quote))[0]

    intent_statement = statement(intent)
    new_statement = statement(new)
    for clause in (intent_statement, new_statement, *((statement(old),) if old is not None else ())):
        if _UNSUPPORTED.search(clause) or _TEMPORARY.search(clause) or _affirmed_cue(clause, _RETRACTION):
            return False
    if draft.operation == "change" and _affirmed_cue(intent_statement, _MISSTATEMENT):
        return False
    topic = target.timeline.topic or ""
    attribute = target.timeline.attribute or ""
    previous = (draft.previous_value or "").strip()
    if not topic or not attribute or not _contains_print(target.content, previous):
        return False
    # The verifier may resolve a natural ellipsis, but the cited context
    # must still identify the target and must not name a competing topic.
    if not any(_contains_print(clause, topic) for clause in (intent_statement, new_statement)):
        elliptical_reason = (
            draft.claim == "owner_decision" and old is not None and previous in old[1]
            and sum(f"本人が確認した理由：{previous}" in row.content.split("。 ") for row in offered.values()
                    if row.timeline.attribute == SHARED_DECISION_ATTRIBUTE) == 1
        )
        if (old is None or not _contains_print(statement(old), topic)) and not elliptical_reason:
            # Accept only a bare subject in the current first-person contrast.
            # Another modifier, a quote, or a stale or unrelated comparison is
            # not evidence about this particular saved record.
            if not short_subject or old is None or old != new or intent != new:
                return False
            subject_start = new[1].find(short_subject)
            if (subject_start < 0 or new[1].count(short_subject) != 1
                    or not subject_start < new[1].find(previous) < new[1].find(draft.value)
                    or new[1].count(previous) != 1 or new[1].count(draft.value) != 1
                    or _owner_surface(new[1]) != new[1]):
                return False
            before = new[0].message[:new[2] + subject_start].rstrip()
            after = new[1][subject_start + len(short_subject):]
            if (before and before[-1] not in "、。！,，;；") or not after or after[0] not in _JAPANESE_PARTICLE:
                return False
    other_topics = {
        row.timeline.topic for row in offered.values() if row.timeline.topic
        and normalize_for_retrieval(row.timeline.topic) != normalize_for_retrieval(topic)
    }
    if any(any(_contains_print(clause, other) for other in other_topics) for clause in (
        intent_statement, new_statement, *((statement(old),) if old is not None else ()),
    )):
        return False
    if target.timeline.scope and not any(
        _contains_print(clause, target.timeline.scope) for clause in (intent_statement, new_statement)
    ):
        return False
    ambiguous_fields = any(
        row.id != target.id and row.timeline.topic
        and normalize_for_retrieval(row.timeline.topic) == normalize_for_retrieval(topic)
        and _slot(row.timeline) != _slot(target.timeline)
        for row in offered.values()
    )
    if ambiguous_fields or old is None:
        # A direct edit without an old-value witness must name the field as
        # well as the object in the actual owner assertion.
        if not (_contains_print(intent_statement, topic) and _contains_print(intent_statement, attribute)):
            return False
    if old is None:
        return intent[0].turn_id == latest_id
    return _contains_print(old[1], previous)


def _date_hint(hint: str, at: datetime) -> datetime | None:
    local_day = at.astimezone(_JST).date()
    relative = {"今日": 0, "きょう": 0, "昨日": 1, "きのう": 1, "一昨日": 2, "おととい": 2}
    try:
        if hint in relative:
            day = local_day - timedelta(days=relative[hint])
        elif parts := re.fullmatch(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日", hint):
            day = date(*(int(value) for value in parts.groups()))
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", hint):
            day = date.fromisoformat(hint)
        else:
            return None
        return datetime.combine(day, time.min, tzinfo=_JST).astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _normalized_values_near(left: str, right: str) -> bool:
    a, b = normalize_for_retrieval(left), normalize_for_retrieval(right)
    if not a or not b:
        return False
    if a == b:
        return True
    # Similar wording cannot erase changed quantities or polarity. Subsumption
    # alone is not enough to classify a record as a paraphrase.
    if _NUMERIC.findall(a) != _NUMERIC.findall(b):
        return False
    if bool(re.search(r"ない|嫌い|苦手|やめ", a)) != bool(re.search(r"ない|嫌い|苦手|やめ", b)):
        return False
    return min(len(a), len(b)) >= 8 and SequenceMatcher(None, a, b, autojunk=False).ratio() >= .87


def shared_decision_parts(draft: SemanticMemoryDraft) -> tuple[str, ...]:
    details = draft.shared_decision
    if details is None:
        return ()
    reason = () if details.reason is None else (details.reason,)
    return (*reason, *details.options, *details.conditions)


def _decision_literal_offset(text: str, value: str, start: int, end: int) -> int | None:
    if value not in text[start:end] or not _contains_print(text[start:end], value):
        return None
    if not _SINGLE_IDEOGRAPH.fullmatch(value):
        return text.index(value, start, end)
    for match in re.compile(re.escape(value)).finditer(text, start, end):
        at = match.start()
        neighbors = text[max(0, at - 1):at] + text[at + 1:at + 2]
        # A one-character label needs a local word boundary. A complete
        # "紺にする" can ground 紺; a character embedded in 蛍光紺 cannot.
        if all(not ch.isalnum() or ch in _JAPANESE_PARTICLE for ch in neighbors):
            return at
    return None


def _decision_field_safe(value: str) -> bool:
    return bool(
        value and value == value.strip() and safe_semantic_turn(value)
        and not _NO_METADATA.search(value) and not re.search(r"[。！？!?；;]", value)
    )


def _optional_decision_display(value: str | None) -> str | None:
    if value is None:
        return None
    # Accept an exact cited field with its terminal full stop or emphasis,
    # but keep the saved record's separators unambiguous. Internal punctuation
    # that could splice in another statement is still outside the field.
    rendered = value[:-1] if value.endswith(("。", "！", "!")) else value
    return rendered if _decision_field_safe(rendered) else None


def is_adopted_reason(draft: SemanticMemoryDraft) -> bool:
    return draft.shared_decision is not None and draft.shared_decision.correction == "adopted_reason"


def adopted_reason_shape(draft: SemanticMemoryDraft, turn_id: str, target_id: str) -> bool:
    details = draft.shared_decision
    return bool(
        is_adopted_reason(draft) and details and details.reason
        and draft.claim == "owner_decision" and draft.operation == "correct"
        and draft.facet == "detail" and draft.attribute == SHARED_DECISION_ATTRIBUTE
        and draft.target_id == target_id and draft.topic == ADOPTED_DECISION_TOPIC
        and draft.value == ADOPTED_DECISION_VALUE and not details.options and not details.conditions
        and all(field is None for field in (draft.previous_value, draft.time_hint, draft.context,
                                           draft.scope_hint, draft.revision_authority))
        and details.commit_evidence < len(draft.evidence)
        and all(ref.turn_id == turn_id for ref in draft.evidence)
        and any(details.reason in ref.quote for ref in draft.evidence)
    )


def is_reason_correctable_decision(row: PersistentMemory) -> bool:
    fields = row.content.split("。 ")
    return bool(
        is_shared_decision(row) and row.facet == "detail" and row.timeline.topic
        and len(fields) >= 3 and fields[0] == f"一緒に決めたこと：{row.timeline.topic}"
        and fields[1].startswith("選んだもの：") and fields[1] != "選んだもの："
        and sum(field.startswith("本人が確認した理由：") for field in fields) == 1
    )


def did_expose_decision(row: PersistentMemory, reply: str) -> bool:
    if not is_reason_correctable_decision(row):
        return False
    fields = row.content.split("。 ")
    choice = fields[1].removeprefix("選んだもの：")
    reason = next(field.removeprefix("本人が確認した理由：")
                  for field in fields if field.startswith("本人が確認した理由："))
    return bool(reason and _contains_print(reply, reason)) or bool(
        row.timeline.topic and _contains_print(reply, row.timeline.topic)
        and _decision_literal_offset(reply, choice, 0, len(reply)) is not None
    )


def _ground_adopted_reason(
    store: PersistentMemoryStore, index: int, draft: SemanticMemoryDraft, turns: tuple[SemanticTurn, ...],
    check: VerifiedMemoryRevision | None, adoption: tuple[str, MemorySourceRef] | None,
    now: datetime,
) -> _Grounded | str:
    if not turns or adoption is None or check is None:
        return "missing_adopted_reason_authority"
    turn_id, source = adoption
    latest = turns[-1]
    details = draft.shared_decision
    if turn_id != latest.turn_id or not adopted_reason_shape(draft, turn_id, source.id) or details is None:
        return "unbound_adopted_reason"
    if (check.target != source or check != bind_memory_revision(check.assessment, source, draft, turns)
            or check.assessment.draft_index != index or check.assessment.relation != "prior_claim_was_wrong"
            or check.assessment.intent_evidence != details.commit_evidence
            or check.assessment.old_value_evidence is not None
            or check.assessment.new_value_evidence >= len(draft.evidence)):
        return "invalid_revision_assessment"
    target = store.get(source.id)
    if (target is None or not target.enabled or (target.revision, target.content_hash) !=
            (source.revision, source.content_hash) or not target.timeline.usable_at(now)
            or source.id not in store.current_versions({source.id: (source.revision, target.content)},
                                                       include_historical=True)
            or not is_reason_correctable_decision(target)):
        return "stale_adopted_decision"
    if any(
        row.id != source.id and is_shared_decision(row) and row.timeline.topic
        and _contains_print(latest.message, row.timeline.topic)
        for row in store.active(limit=500, include_historical=True)
    ):
        return "competing_decision_topic"
    reason = _optional_decision_display(details.reason)
    if (reason is None or details.reason is None
            or details.reason not in draft.evidence[check.assessment.new_value_evidence].quote
            or not safe_semantic_turn(latest.message) or latest.recorded_at > now):
        return "unsupported_adopted_reason"
    if len(set(draft.evidence)) != len(draft.evidence):
        return "unsupported_quote"
    signals = []
    for ref in draft.evidence:
        if not 2 <= len(ref.quote) <= 180 or latest.message.count(ref.quote) != 1:
            return "unsupported_quote"
        start = latest.message.index(ref.quote)
        end = start + len(ref.quote)
        if _inside_quote(latest.message[:start]) or _inside_quote(latest.message[:end]):
            return "unsupported_quote"
        whole, tail = _evidence_statement(latest.message, start, end)
        if (_reject_statement(whole, "correct") or _TEMPORARY.search(whole) or _QUALIFYING_TAIL.match(tail)
                or _affirmed_cue(whole, _RETRACTION)):
            return "unsupported_adopted_reason"
        signals.append(OwnerMemorySignal(request_id=turn_id, quote=ref.quote, recorded_at=latest.recorded_at))
    fields = target.content.split("。 ")
    reason_index = next(i for i, field in enumerate(fields) if field.startswith("本人が確認した理由："))
    if fields[reason_index] == f"本人が確認した理由：{reason}":
        return "unchanged_reason"
    fields[reason_index] = f"本人が確認した理由：{reason}"
    provenance = target.automatic_evidence
    return _Grounded(index, draft, target.kind, "。 ".join(fields), target.timeline, AutomaticMemoryEvidence(
        origin="owner_correction", signals=tuple(signals),
        decision_provenance=provenance.decision_provenance if provenance else None,
        date_precision=provenance.date_precision if provenance else None,
    ), target)


def semantic_decision_source(row: PersistentMemory) -> bool:
    """Only existing shared rows written from separately consented owner text may be compared externally."""
    return (
        row.enabled and row.kind == "episodic" and row.facet == "detail"
        and row.timeline.horizon == "episode" and row.timeline.attribute == SHARED_DECISION_ATTRIBUTE
        and row.timeline.occurred_at is not None and not row.lineage and row.adaptation is None
        and row.automatic_evidence is not None
        and row.automatic_evidence.decision_provenance == "consented_owner_text"
    )


def decision_changed_after(draft: SemanticMemoryDraft, messages: tuple[str, ...]) -> bool:
    """Hard veto for a later reversal of this decision, not a natural-language classifier."""
    for i, message in enumerate(messages):
        for clause in _DELIMIT.split(message):
            if not _DECISION_REVERSAL.search(clause):
                continue
            if any(_contains_print(clause, label) for label in (draft.topic, draft.value)) or (
                i == 0 and re.match(r"\s*(?:今の|さっきの|その|それ|やっぱり)", clause)
            ):
                return True
    return False


def _ground_decision(
    draft: SemanticMemoryDraft, index: int, turns: dict[str, SemanticTurn],
    offered: dict[str, PersistentMemory], now: datetime, check: VerifiedMemoryRevision | None,
    *, shared_owner_text: bool = False,
) -> _Grounded | str:
    details = draft.shared_decision
    correction = draft.operation == "correct" and details is not None and details.correction == "reason"
    if (
        details is None or details.commit_evidence >= len(draft.evidence)
        or draft.attribute != SHARED_DECISION_ATTRIBUTE or draft.facet != "detail"
        or any(part is not None for part in (
            draft.scope_hint, draft.context, draft.revision_authority,
        ))
        or (not correction and (draft.operation != "create" or any(part is not None for part in (
            draft.target_id, draft.previous_value, details.correction, check,
        ))))
        or (correction and (not draft.target_id or not draft.previous_value or draft.time_hint is not None
                            or not details.reason or details.options or details.conditions or check is None))
    ):
        return "invalid_decision"
    if (
        not all(_decision_field_safe(value) for value in (draft.topic, draft.value))
        or (len(normalize_for_retrieval(draft.value)) < 2
            and not (_SINGLE_IDEOGRAPH.fullmatch(draft.value)
                     or re.fullmatch(r"[A-Za-z0-9Ａ-Ｚａ-ｚ０-９]", draft.value)))
        or normalize_for_retrieval(draft.value) in _DECISION_AMBIGUOUS_LABEL
        or (shared_owner_text and normalize_for_retrieval(draft.value) in _SHARED_POSITION_ONLY)
    ):
        return "unsafe_decision"
    positions = {key: pos for pos, key in enumerate(turns)}
    evidence: list[tuple[SemanticTurn, str, int, str]] = []
    seen: set[tuple[str, str]] = set()
    for ref in draft.evidence:
        row = turns.get(ref.turn_id)
        key = (ref.turn_id, ref.quote)
        if row is None or key in seen or row.recorded_at > now or not safe_semantic_turn(row.message):
            return "unsupported_quote"
        if row.message.count(ref.quote) != 1 or not 2 <= len(ref.quote) <= 180:
            return "unsupported_quote"
        start = row.message.index(ref.quote)
        if _inside_quote(row.message[:start]) or _inside_quote(row.message[:start + len(ref.quote)]):
            return "unsupported_quote"
        whole, _ = _evidence_statement(row.message, start, start + len(ref.quote))
        evidence.append((row, ref.quote, start, whole))
        seen.add(key)
    decided, commit, commit_start, decision_statement = evidence[details.commit_evidence]

    def supports(value: str, snippets: list[tuple[SemanticTurn, str, int, str]], *, option: bool = False) -> bool:
        for row, quote, start, _ in snippets:
            offset = _decision_literal_offset(row.message, value, start, start + len(quote))
            if offset is None:
                continue
            if option:
                # A comparison option can be tentative or rejected; that
                # same text could not prove it was adopted.
                whole, _ = _evidence_statement(row.message, offset, offset + len(value))
                if not _DECISION_OPTION_UNSUPPORTED.search(whole):
                    return True
                continue
            if supports_decision_statement(row.message, offset, offset + len(value)):
                return True
        return False

    signals = sorted(evidence, key=lambda span: (positions[span[0].turn_id], span[2]))
    owner_signals = tuple(OwnerMemorySignal(request_id=row.turn_id, quote=quote, recorded_at=row.recorded_at)
                          for row, quote, _, _ in signals)
    display_reason = _optional_decision_display(details.reason)
    if correction:
        target = offered.get(draft.target_id or "")
        if (
            check is None or target is None or not semantic_decision_source(target)
            or draft.topic != target.timeline.topic or details.reason is None or display_reason is None
            or check.assessment.old_value_evidence is None
            or check.assessment.intent_evidence != details.commit_evidence
            or not _checked_revision_anchor(
                check, index, draft, target, turns, offered, [(row, quote, start) for row, quote, start, _ in evidence],
                new_literal=details.reason,
            )
        ):
            return "invalid_decision_revision"
        # Neither an old reason in another field nor an unverified retained
        # option authorizes editing. Change only the matched reason field.
        fields = target.content.split("。 ")
        reasons = [i for i, field in enumerate(fields) if field == f"本人が確認した理由：{draft.previous_value}"]
        if (
            fields[:2] != [f"一緒に決めたこと：{draft.topic}", f"選んだもの：{draft.value}"]
            or len(reasons) != 1 or draft.previous_value == display_reason
            or not supports(details.reason, [evidence[check.assessment.new_value_evidence]])
        ):
            return "wrong_decision_field"
        fields[reasons[0]] = f"本人が確認した理由：{display_reason}"
        return _Grounded(
            index, draft, "episodic", "。 ".join(fields), target.timeline,
            AutomaticMemoryEvidence(
                origin="owner_correction", date_precision=target.automatic_evidence.date_precision,
                signals=owner_signals, decision_provenance="consented_owner_text",
            ),
            target,
        )
    if (
        _reject_statement(decision_statement, "create") or _DECISION_UNFINAL.search(decision_statement)
        or _DECISION_CONDITIONAL.search(decision_statement) or _DECISION_TRIAL.search(decision_statement)
        or normalize_for_retrieval(commit) in {normalize_for_retrieval(draft.value), ""}
    ):
        return "non_assertion"
    if _decision_literal_offset(decided.message, draft.value, commit_start, commit_start + len(commit)) is None:
        # A deictic commitment may point to the owner's own immediately prior
        # named option, never to a deleted/private/assistant suggestion.
        previous = positions[decided.turn_id] - 1
        if not _DECISION_REFERENCE.search(commit) or not supports(draft.value, [
            span for span in evidence if positions[span[0].turn_id] == previous
        ]):
            return "unanchored_choice"
    elif not supports(draft.value, [evidence[details.commit_evidence]]):
        return "unanchored_choice"
    # Tentativeness about one proposed option does not prevent that turn
    # from identifying the topic of a later actual decision.
    if not supports(draft.topic, evidence, option=True):
        return "unanchored_decision_topic"
    reason = display_reason if details.reason is not None and supports(details.reason, evidence) else None

    def optional_fields(values: tuple[str, ...], *, options: bool = False) -> tuple[str, ...]:
        grounded: dict[str, str] = {}
        for value in values:
            rendered = _optional_decision_display(value)
            if rendered is not None and supports(value, evidence, option=options) and (
                rendered == value or supports(rendered, evidence, option=options)
            ):
                grounded.setdefault(normalize_for_retrieval(rendered), rendered)
        return tuple(grounded.values())

    options = optional_fields(details.options, options=True)
    conditions = optional_fields(details.conditions)
    tail = decided.message[commit_start + len(commit):].strip("。\n \t")
    later = tuple(turns.values())[positions[decided.turn_id] + 1:]
    trailing = (tail,) if tail else ()
    if decision_changed_after(draft, (*trailing, *(row.message for row in later))):
        return "retracted_create"
    occurred_at = decided.recorded_at
    if draft.time_hint is not None:
        anchored = draft.time_hint in commit and _date_hint(draft.time_hint, occurred_at)
        if not isinstance(anchored, datetime) or anchored > occurred_at:
            return "unanchored_time"
        occurred_at = anchored
    retained = (draft.topic, draft.value, *((reason,) if reason else ()), *options, *conditions)
    commit_ref = draft.evidence[details.commit_evidence]
    retained_signals = tuple(signal for signal in owner_signals if (
        (signal.request_id, signal.quote) == (commit_ref.turn_id, commit_ref.quote)
        or any(value in signal.quote and _contains_print(signal.quote, value) for value in retained)
    ))
    return _Grounded(
        index, draft, "episodic",
        shared_decision_content(draft.topic, draft.value, reason, options=options, conditions=conditions),
        MemoryTimeline(
            horizon="episode", topic=draft.topic, attribute=SHARED_DECISION_ATTRIBUTE,
            occurred_at=occurred_at, expires_at=now + timedelta(days=365),
        ),
        AutomaticMemoryEvidence(
            origin="owner_decision", date_precision="day" if draft.time_hint is not None else "turn",
            signals=retained_signals,
            decision_provenance="consented_shared_owner_text" if shared_owner_text else "consented_owner_text",
        ),
        None,
    )


def _ground(
    draft: SemanticMemoryDraft, index: int, turns: dict[str, SemanticTurn],
    offered: dict[str, PersistentMemory], now: datetime,
    check: VerifiedMemoryRevision | None = None,
    *, shared_owner_text: bool = False, short_subject: str | None = None,
) -> _Grounded | str:
    if draft.claim in {"temporary", "inference"}:
        return draft.claim
    if draft.claim == "owner_decision":
        return _ground_decision(draft, index, turns, offered, now, check, shared_owner_text=shared_owner_text)
    if draft.shared_decision is not None:
        return "invalid_decision"
    timeline_attribute = _normalized_attribute(draft.attribute)
    value = draft.value.strip()
    topic = draft.topic.strip()
    if (
        not _key(topic, timeline_attribute) or not normalize_for_retrieval(topic)
        or not normalize_for_retrieval(timeline_attribute) or len(normalize_for_retrieval(value)) < 2
        or normalize_for_retrieval(timeline_attribute) in _FORBIDDEN_ATTR
        or any(_NO_METADATA.search(field) for field in (topic, timeline_attribute))
        or re.search(r"[「」『』]", timeline_attribute) or _inside_quote(topic)
        or any(not safe_semantic_turn(field) for field in (topic, timeline_attribute, value))
        or _inside_quote(value) or _DELIMIT.search(value.rstrip("。"))
    ):
        return "unsafe_draft"
    quotes: list[tuple[SemanticTurn, str, int]] = []
    seen: set[tuple[str, str]] = set()
    for ref in draft.evidence:
        row = turns.get(ref.turn_id)
        key = (ref.turn_id, ref.quote)
        if row is None or key in seen or not safe_semantic_turn(row.message) or not 2 <= len(ref.quote) <= 180:
            return "unsupported_quote"
        start = row.message.find(ref.quote)
        if start < 0 or row.message.find(ref.quote, start + 1) >= 0 or _inside_quote(row.message[:start]):
            return "unsupported_quote"
        if row.recorded_at > now:
            return "future_evidence"
        seen.add(key)
        quotes.append((row, ref.quote, start))
    quotes.sort(key=lambda item: (list(turns).index(item[0].turn_id), item[2]))
    proposed_target = offered.get(draft.target_id or "")
    assessed_revision = bool(check and proposed_target and _checked_revision_anchor(
        check, index, draft, proposed_target, turns, offered, quotes, short_subject=short_subject,
    ))
    if check is not None and not assessed_revision:
        return "invalid_revision_assessment"
    historical_ref = None
    if assessed_revision and check is not None and check.assessment.old_value_evidence is not None:
        prior_index = check.assessment.old_value_evidence
        if prior_index != check.assessment.new_value_evidence:
            historical_ref = draft.evidence[prior_index]
    value_evidence: list[tuple[SemanticTurn, str, int]] = []
    for row, quote, start in quotes:
        # Validate the entire containing statement; a producer may otherwise
        # quote only the affirmative substring of a negated or hypothetical line.
        whole, _ = _evidence_statement(row.message, start, start + len(quote))
        historical = historical_ref is not None and (
            row.turn_id, quote
        ) == (historical_ref.turn_id, historical_ref.quote)
        if (
            _reject_statement(whole, draft.operation, historical_report=historical)
            or _inside_quote(row.message[:start + len(quote)])
        ):
            return "non_assertion"
        if draft.claim != "owner_experience" and _TEMPORARY.search(whole):
            return "temporary"
        offset = quote.find(value)
        if offset < 0:
            continue
        if historical:
            # An earlier report never provides the replacement value.
            continue
        source_start = start + offset
        if _inside_quote(row.message[:source_start]):
            return "non_assertion"
        whole, tail = _evidence_statement(row.message, source_start, source_start + len(value))
        if _QUALIFYING_TAIL.match(tail) or _reject_statement(whole, draft.operation):
            return "non_assertion"
        value_evidence.append((row, quote, start))
    if not value_evidence:
        return "unanchored_value"
    if not any(topic in quote for _, quote, _ in quotes):
        # A referenced existing record may name the subject of a specific correction.
        target = offered.get(draft.target_id or "")
        if target is None or _key(topic, timeline_attribute) != _key(target.timeline.topic, target.timeline.attribute):
            return "unanchored_topic"
    target = None
    if draft.operation == "create":
        if draft.target_id is not None or draft.previous_value is not None or draft.revision_authority is not None:
            return "invalid_target"
        veto = creation_veto(
            draft, tuple(turns.values()), tuple((row.timeline, row.content) for row in offered.values()),
        )
        if veto:
            return veto
    else:
        target = offered.get(draft.target_id or "")
        previous = (draft.previous_value or "").strip()
        if target is None or not previous or normalize_for_retrieval(previous) == normalize_for_retrieval(value):
            return "invalid_target"
        if target.lineage or target.adaptation is not None or not target.enabled or (
            target.timeline.attribute == "shared_decision" or target.timeline.horizon == "temporary"
        ):
            return "protected_target"
        if _key(topic, timeline_attribute) != _key(target.timeline.topic, target.timeline.attribute):
            return "wrong_scope"
        latest = value_evidence[-1][0]
        if latest.turn_id != next(reversed(turns)):
            return "stale_instruction"
        if not assessed_revision and not _revision_supported(draft, target, previous, latest, quotes, turns, offered):
            return "no_revision_authority"
        if _contains_print(value, previous):
            return "ambiguous_replacement"
    if draft.claim == "owner_experience":
        kind, horizon = "episodic", "episode"
    else:
        kind = "semantic"
        horizon = "ongoing" if draft.claim == "current_activity" else "stable"
    if target and (target.kind != kind or target.facet != draft.facet or
                   (draft.operation == "change" and kind != "semantic")):
        return "wrong_scope"
    occurred_at = None
    effective_at = None
    if draft.time_hint is not None:
        if not draft.time_hint or (kind != "episodic" and draft.operation != "change"):
            return "invalid_time"
        # For a revision, put the date in the quoted assertion containing the
        # new value. Dates from nearby but unrelated clauses are not authority.
        time_quotes = [
            row for row, quote, _ in (quotes if kind == "episodic" else value_evidence)
            if draft.time_hint in quote
        ]
        if not time_quotes:
            return "unanchored_time"
        dates = {_date_hint(draft.time_hint, row.recorded_at) for row in time_quotes}
        if len(dates) != 1 or (
            (stated_date := dates.pop()) is not None
            and any(stated_date > row.recorded_at for row in time_quotes)
        ):
            return "ambiguous_time"
        if kind == "episodic":
            occurred_at = stated_date
        elif stated_date is None:
            return "ambiguous_time"
        else:
            effective_at = stated_date
    supplement = None
    if draft.context is not None:
        supplement = draft.context.strip()
        if (
            draft.operation != "create" or kind != "episodic" or len(supplement) < 4
            or supplement in value or _inside_quote(supplement) or _DELIMIT.search(supplement.rstrip("。"))
            or not safe_semantic_turn(supplement)
        ):
            return "invalid_context"
        for row, quote, quote_start in quotes:
            index_in_quote = quote.find(supplement)
            if index_in_quote < 0:
                continue
            start = quote_start + index_in_quote
            whole, tail = _evidence_statement(row.message, start, start + len(supplement))
            if not (_inside_quote(row.message[:start]) or _QUALIFYING_TAIL.match(tail)
                    or _reject_statement(whole, draft.operation)):
                break
        else:
            return "unanchored_context"
    at = value_evidence[-1][0].recorded_at
    scope = target.timeline.scope if target else None
    if draft.scope_hint is not None:
        if (
            target is not None or not safe_semantic_turn(draft.scope_hint)
            or _NO_METADATA.search(draft.scope_hint) or not canonical_scope(draft.scope_hint)
            or not any(draft.scope_hint in quote for _, quote, _ in quotes)
        ):
            return "unanchored_scope"
        scope = draft.scope_hint.strip()
    if target and draft.operation == "change":
        # Do not backdate an effective boundary before a previously accepted one.
        cutoff = (effective_at or at).replace(microsecond=0)
        if target.timeline.valid_from is not None and cutoff <= target.timeline.valid_from:
            return "stale_instruction"
    correction = target is not None and draft.operation == "correct"
    expires_at = None
    if horizon in {"episode", "ongoing"}:
        expires_at = now + timedelta(days=365 if kind == "episodic" else 180)
    valid_from = (effective_at or at) if kind == "semantic" else None
    if target and correction:
        valid_from = target.timeline.valid_from
    timeline = MemoryTimeline(
        horizon=target.timeline.horizon if target and correction else horizon,
        topic=target.timeline.topic if target else topic,
        attribute=target.timeline.attribute if target else timeline_attribute,
        scope=scope,
        occurred_at=(target.timeline.occurred_at if target and draft.time_hint is None else occurred_at),
        valid_from=valid_from,
        valid_until=target.timeline.valid_until if target and correction else None,
        expires_at=target.timeline.expires_at if target and correction else expires_at,
    )
    label = f"{topic}（{timeline_attribute}／{scope}）" if scope else f"{topic}（{timeline_attribute}）"
    prefix = "" if not scope and value.startswith(topic) else f"{label}："
    content = prefix + (f"{supplement.rstrip('。')}。{value}" if supplement is not None else value)
    origin = {
        "create": "owner_statement", "correct": "owner_correction", "change": "owner_state_change",
    }[draft.operation]
    evidence = AutomaticMemoryEvidence(
        origin=origin, signals=tuple(
            OwnerMemorySignal(request_id=row.turn_id, recorded_at=row.recorded_at, quote=quote)
            for row, quote, _ in quotes
        ), date_precision="day" if occurred_at is not None or effective_at is not None else None,
    )
    return _Grounded(index, draft, kind, content, timeline, evidence, target)


class SemanticMemoryWriter:
    """Final deterministic checks between verified proposal and SQLite."""

    def __init__(self, store: PersistentMemoryStore) -> None:
        self._store = store

    def apply(
        self,
        turns: tuple[SemanticTurn, ...],
        offered: tuple[PersistentMemory, ...],
        drafts: tuple[SemanticMemoryDraft, ...],
        accepted: tuple[int, ...],
        *,
        revision_checks: tuple[VerifiedMemoryRevision, ...] = (),
        shared_owner_text: bool = False,
        adopted_decision: tuple[str, MemorySourceRef] | None = None,
    ) -> SemanticWriteResult:
        if (
            len(turns) > MAX_SEMANTIC_TURNS or len(drafts) > MAX_SEMANTIC_DRAFTS
            or sum(len(row.message) for row in turns) > MAX_SEMANTIC_WINDOW_CHARS
            or len({row.turn_id for row in turns}) != len(turns)
        ):
            return SemanticWriteResult((), tuple(
                SemanticWriteDecision(index, "discarded", "invalid_window") for index, _ in enumerate(drafts)
            ))
        passed = {index for index in accepted if type(index) is int and 0 <= index < len(drafts)}
        window = {row.turn_id: row for row in turns}
        references = {row.id: row for row in offered}
        checks: dict[int, VerifiedMemoryRevision] = {}
        repeated: set[int] = set()
        for check in revision_checks[:MAX_SEMANTIC_DRAFTS]:
            idx = check.assessment.draft_index
            if idx in checks:
                repeated.add(idx)
            checks[idx] = check
        now = self._store.clock_now()
        decisions: dict[int, SemanticWriteDecision] = {}
        grounded: list[_Grounded] = []
        hypothesis_changes: list[PersistentMemory] = []
        for index, draft in enumerate(drafts):
            if index not in passed:
                decisions[index] = SemanticWriteDecision(index, "discarded", "not_verified")
                continue
            if shared_owner_text and (draft.claim != "owner_decision" or draft.operation != "create"):
                decisions[index] = SemanticWriteDecision(index, "discarded", "outside_shared_decision")
                continue
            if index in repeated:
                decisions[index] = SemanticWriteDecision(index, "discarded", "invalid_revision_assessment")
                continue
            if (draft.shared_decision and draft.shared_decision.correction == "reason" and draft.previous_value
                    and not any(_contains_print(ref.quote, draft.topic) for ref in draft.evidence)
                    and sum(f"本人が確認した理由：{draft.previous_value}" in row.content.split("。 ")
                            for row in self._store.active(limit=500, include_historical=True)
                            if row.timeline.attribute == SHARED_DECISION_ATTRIBUTE) != 1):
                decisions[index] = SemanticWriteDecision(index, "discarded", "ambiguous_decision_reason")
                continue
            if draft.claim == "inference":
                if any(
                    i in passed and other.claim == "owner_preference"
                    and normalize_for_retrieval(other.topic) == normalize_for_retrieval(draft.topic)
                    for i, other in enumerate(drafts)
                ):
                    decisions[index] = SemanticWriteDecision(index, "discarded", "explicit_evidence_precedes_hint")
                    continue
                decision, record = self._apply_hypothesis(draft, index, window, references, now)
                decisions[index] = decision
                if record:
                    hypothesis_changes.append(record)
                continue
            try:
                row = (
                    _ground_adopted_reason(self._store, index, draft, turns, checks.get(index), adopted_decision, now)
                    if is_adopted_reason(draft) else
                    _ground(
                        draft, index, window, references, now, checks.get(index),
                        shared_owner_text=shared_owner_text,
                        short_subject=_unique_short_subject(
                            self._store, draft, references.get(draft.target_id or ""),
                        ) if index in checks else None,
                    )
                )
            except ValueError:
                row = "invalid_temporal_or_evidence"
            if isinstance(row, str):
                decisions[index] = SemanticWriteDecision(index, "discarded", row)
            else:
                grounded.append(row)
        slots: dict[tuple[str, str, str | None], set[str]] = defaultdict(set)
        for row in grounded:
            if row.kind == "semantic" and (key := _slot(row.timeline)):
                slots[key].add(normalize_for_retrieval(row.draft.value))
        saved = hypothesis_changes
        chosen = tuple(row for row in grounded if row.draft.claim == "owner_decision")
        for row in grounded:
            if row.draft.claim == "owner_experience" and any(
                _contains_print(row.draft.value, decision.draft.value)
                and normalize_for_retrieval(row.draft.topic) == normalize_for_retrieval(decision.draft.topic)
                and set(row.draft.evidence) & set(decision.draft.evidence)
                for decision in chosen
            ):
                decisions[row.index] = SemanticWriteDecision(row.index, "discarded", "duplicate_decision_episode")
                continue
            key = _slot(row.timeline)
            if key is not None and len(slots[key]) > 1:
                decisions[row.index] = SemanticWriteDecision(row.index, "discarded", "batch_conflict")
                continue
            decision, record = self._apply_one(row, now)
            decisions[row.index] = decision
            if record:
                saved.append(record)
        return SemanticWriteResult(tuple(saved), tuple(decisions[index] for index in range(len(drafts))))

    def _apply_hypothesis(
        self, draft: SemanticMemoryDraft, index: int, window: dict[str, SemanticTurn],
        offered: dict[str, PersistentMemory], now: datetime,
    ) -> tuple[SemanticWriteDecision, PersistentMemory | None]:
        def reject(reason: str) -> tuple[SemanticWriteDecision, None]:
            return SemanticWriteDecision(index, "discarded", reason), None

        if (draft.attribute not in HYPOTHESIS_DOMAINS or draft.facet != "general"
                or draft.operation not in {"create", "correct"}
                or any(part is not None for part in (draft.time_hint, draft.context, draft.previous_value,
                                                     draft.scope_hint, draft.revision_authority, draft.shared_decision))
                or not all(safe_semantic_turn(part) and "\n" not in part and "\r" not in part
                           for part in (draft.value, draft.topic))):
            return reject("outside_hypothesis_domain")
        signals = []
        for ref in draft.evidence:
            turn = window.get(ref.turn_id)
            if (turn is None or turn.recorded_at > now or not safe_semantic_turn(turn.message)
                    or not 6 <= len(ref.quote) <= 180 or turn.message.count(ref.quote) != 1):
                return reject("unsupported_hypothesis_quote")
            start = turn.message.index(ref.quote)
            if _inside_quote(turn.message[:start]) or _inside_quote(turn.message[:start + len(ref.quote)]):
                return reject("unsupported_hypothesis_quote")
            signals.append(OwnerMemorySignal(request_id=ref.turn_id, recorded_at=turn.recorded_at, quote=ref.quote))
        try:
            target = offered.get(draft.target_id or "")
            if draft.target_id is not None and (
                target is None or not is_hypothesis(target) or target.timeline.attribute != HYPOTHESIS_ATTRIBUTE
                or not target.enabled
                or (current := self._store.get(target.id)) is None
                or not current.enabled or (current.revision, current.content_hash) != (
                    target.revision, target.content_hash
                )
            ):
                return reject("unbound_hypothesis_target")
            if draft.operation == "correct":
                if (target is None or next(reversed(window)) not in {ref.turn_id for ref in draft.evidence}):
                    return reject("unbound_hypothesis_refutation")
                row, decision = refute_hypothesis(self._store, target), "hypothesis_refuted"
            else:
                row, decision = store_hypothesis(
                    self._store, draft.topic, draft.value,
                    tuple(sorted(signals, key=lambda signal: signal.recorded_at)),
                    domain=draft.attribute, target=target,
                )
        except (ValueError, MemoryRevisionError):
            return reject("stale_hypothesis")
        if row is None:
            return reject(decision)
        return SemanticWriteDecision(index, "saved", decision, row.id), row

    def _apply_one(self, row: _Grounded, now: datetime) -> tuple[SemanticWriteDecision, PersistentMemory | None]:
        draft = row.draft
        normalized_slot = _slot(row.timeline)
        if draft.operation == "create":
            for known in self._store.list(limit=500):
                current = known.enabled and known.timeline.usable_at(now) and (
                    known.timeline.expires_at is None or known.timeline.expires_at > now
                )
                same_slot = normalized_slot is not None and normalized_slot == _slot(known.timeline)
                same_time = known.kind == row.kind and (
                    known.timeline.occurred_at == row.timeline.occurred_at or row.kind != "episodic"
                )
                same_scope = canonical_scope(known.timeline.scope) == canonical_scope(row.timeline.scope)
                if draft.shared_decision is not None and same_slot and same_time:
                    # The same commitment can be re-reviewed when the owner
                    # explains it later. Append only new grounded details in
                    # that exact episode; a manual edit/disable always wins.
                    old_fields, new_fields = known.content.split("。 "), row.content.split("。 ")
                    if len(old_fields) >= 2 and old_fields[:2] == new_fields[:2]:
                        if not current:
                            return SemanticWriteDecision(row.index, "discarded", "inactive_duplicate", known.id), None
                        commit = draft.evidence[draft.shared_decision.commit_evidence]
                        if (
                            known.automatic_evidence is not None
                            and known.automatic_evidence.origin == "owner_decision"
                            and any(signal.request_id == commit.turn_id and commit.quote in signal.quote
                                    for signal in known.automatic_evidence.signals)
                            and set(old_fields) < set(new_fields)
                        ):
                            return self._enrich_decision(row, known)
                        return SemanticWriteDecision(row.index, "duplicate", "existing", known.id), None
                duplicate = same_time and same_scope and (
                    _normalized_values_near(row.content, known.content) or
                    (same_slot and _normalized_values_near(row.draft.value, known.content))
                )
                if duplicate:
                    return SemanticWriteDecision(
                        row.index, "duplicate" if current else "discarded",
                        "existing" if current else "inactive_duplicate", known.id,
                    ), None
                if same_slot and (row.kind == "semantic" and current or not known.enabled):
                    return SemanticWriteDecision(row.index, "discarded", "slot_conflict"), None
        elif row.target:
            if not row.target.timeline.usable_at(now) or (
                row.target.timeline.expires_at is not None and row.target.timeline.expires_at <= now
            ):
                return SemanticWriteDecision(row.index, "discarded", "inactive_target"), None
            if row.kind == "semantic" and any(
                other.id != row.target.id and normalized_slot == _slot(other.timeline)
                for other in self._store.active(limit=500)
            ):
                return SemanticWriteDecision(row.index, "discarded", "slot_conflict"), None
        try:
            record, created = self._store.save_automatic(
                row.content, row.evidence, kind=row.kind, facet=draft.facet, timeline=row.timeline,
                predecessor=row.target,
                transition=None if draft.operation == "create" else draft.operation,
                singleton=row.kind == "semantic",
            )
        except MemoryRevisionError:
            return SemanticWriteDecision(row.index, "discarded", "stale_or_conflicting_revision"), None
        except InactiveMemoryError:
            return SemanticWriteDecision(row.index, "discarded", "inactive_duplicate"), None
        except ValueError:
            return SemanticWriteDecision(row.index, "discarded", "store_rejected"), None
        if not created and draft.operation == "create":
            return SemanticWriteDecision(row.index, "duplicate", "existing", record.id), None
        return SemanticWriteDecision(row.index, "saved", draft.operation, record.id), record

    def _enrich_decision(
        self, row: _Grounded, known: PersistentMemory,
    ) -> tuple[SemanticWriteDecision, PersistentMemory | None]:
        try:
            updated, _ = self._store.save_automatic(
                row.content, row.evidence, kind=known.kind, facet=known.facet, timeline=known.timeline,
                predecessor=known, transition="correct",
            )
        except (MemoryRevisionError, ValueError):
            return SemanticWriteDecision(row.index, "discarded", "stale_or_conflicting_revision"), None
        return SemanticWriteDecision(row.index, "saved", "confirmed_decision_detail", updated.id), updated
