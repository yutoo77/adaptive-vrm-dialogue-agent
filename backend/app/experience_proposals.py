from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import combinations
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.adaptive_contract import AdaptiveRule, ApprovedAdaptation, Axis, InteractionGuidance, Level, Scene
from app.adaptive_policy import (
    extract_rule_spans,
    former_feedback,
    may_forget,
    stored_rules,
    transient_feedback,
)
from app.experience_evidence import (
    MAX_APPROVED,
    MAX_DRAFTS,
    MAX_EVIDENCE,
    ApprovedMemoryRef,
    EvidenceReference,
    EvidenceSpan,
    ExperienceDraft,
    ExperienceLookup,
    ExperienceMatch,
    ExperienceProposal,
    ExperienceTurn,
    ExperienceWindow,
    LookupOutcome,
    LookupPurpose,
    Operation,
    OwnerFeedback,
    ProposalSource,
    TurnId,
    VerificationChanges,
    explicit_quoted_withdrawal,
    observe_owner_feedback,
    safe_user_text,
)
from app.interaction_guidance import (
    can_ground_guidance,
    extract_guidance_spans,
    has_paired_speech_rate_scope,
    stored_guidance,
)
from app.living_policy import plan_memory_query
from app.memory_relevance import is_inventory_request
from app.memory_retrieval import MemoryRetriever
from app.persistent_memory import (
    MemoryRevisionError,
    PersistentMemory,
    PersistentMemoryStore,
    normalize_for_retrieval,
)
from app.turn_reflection import ReflectionSnapshot, reflect_turn

_CORRECTION = re.compile(
    r"訂正|やっぱり|今後|これから|前より|前の.{0,14}(?:変え|違う)|さっきの|先ほどの|ではなく|じゃなく|"
    r"変更|撤回|取り消|とりけ|無効"
)
_REFERENT = re.compile(r"(?:その(?:反応|感じ|動き|仕草|しぐさ|設定)|さっきの|先ほどの|さっきと同じ|あの(?:動き|反応))")
_DURABLE = re.compile(r"今後|これから|普段|いつも|毎回|次から|この先")
_NEGATIVE = re.compile(r"苦手|好き(?:じゃ|では)ない|しなくていい|いらない|しないで")
_KEEP_EXISTING = re.compile(r"撤回し(?:ない|たくない)|取り消(?:さない|したくない)|無効に(?:しない|したくない)")
_CLAUSE = re.compile(r"[。！？?!；;\r\n]|けど|けれども?|一方(?:で)?|ただし")
_USER_INTENT = re.compile(
    r"ほしい|欲しい|好み|好き|苦手|希望|を頼|うれし|落ち着|ほうが|方が|助か|腑に落|"
    r"今後|これから|普段|いつも|毎回|お願い|目標|目指|たい|取り消|撤回|忘れて|無効"
)
_EXPERIENCE_ANCHOR = re.compile(r"一緒|共有|ふたり|二人|しずく|私たち|私達")
_SCENE_SCOPE: dict[Scene, re.Pattern[str]] = {
    scene: re.compile(f"(?:{terms})(?:の?とき|の場面|中|なら|では|だと|での)")
    for scene, terms in (
        ("learning", "学習|勉強|授業"), ("development", "開発(?:相談)?|実装|デバッグ|技術(?:説明|相談|議論|設計)"),
        ("consultation", "(?<!技術)(?<!開発)相談|悩み相談"), ("casual", "雑談|世間話"),
    )
}
_GENERAL_SCOPE = re.compile(r"普段は|日頃は|いつも|どの場面でも|基本的には")
_EXPLANATION_HEAD: dict[Scene, re.Pattern[str]] = {
    "learning": re.compile(r"^(?:学習|勉強|授業)\s*[：:]"),
    "development": re.compile(r"^(?:開発(?:相談)?|実装|技術(?:説明|相談|議論|設計))\s*[：:]"),
}
_PREFERENCE_LOOKUP_PURPOSES = frozenset({"compare_preference", "check_correction"})
_NAMED_SETTING = re.compile(
    r"順番|説明|解説|話し方|話速|間合い|たとえ|具体例|原理|全体像|見取り図|声|視線|身振り|仕草|しぐさ|"
    r"相[づず]ち|助言|対応|好み|希望|方針|設定"
)
_VERIFY_OLD_SETTING = re.compile(r"振り返|確認|見比べ|覚えて|訂正|変更|撤回|取り消|変え")
_CHANGE_SETTING_REQUEST = re.compile(r"ほしい|欲しい|お願い|助か|方がいい|ほうがいい|にしたい|から入りたい|にして")
_TARGETED_REVISION = re.compile(r"変更|訂正|撤回|取り消|置き換え|書き換え|更新|見直|修正|無効に|に戻")
_DECLINED_REVISION = re.compile(r"(?:変更|訂正|撤回|更新|修正|無効に)し(?:ない|たくない)|取り消(?:さない|したくない)")
_DIRECT_OPENING = re.compile(
    r"(?:説明|解説)の(?:入り口|入口|導入|冒頭|最初|はじめ)(?:には?|で|は)"
    r"(?:身近な|簡単な|短い|実際の)?(?P<subject>具体例|実例|たとえ|原理|全体像|定義|仕組み)を"
    r"(?:先に)?(?:出し|示し|置い|話し|紹介し)て(?:ほしい|欲しい|ください|もらえ)"
)
_DENIED_OPENING = re.compile(r"(?:ほしく|欲しく|では|じゃ)ない|いらない|しないで|わけではない")
_PAST_ANCHOR = re.compile(
    r"昨日|先週|前回|この前|あの(?:日|時)|(?:作っ|行っ|話し|歩い|見(?:比べ)?|描い|食べ|撮っ)た|"
    r"遊んだ|選んだ|折った|共有した|並べた|決めた"
)
_SCENE_NAMES: dict[Scene, str] = {
    "general": "普段", "casual": "雑談", "consultation": "相談", "learning": "学習", "development": "開発",
}
_AXIS_NAMES: dict[Axis, str] = {
    "wave": "手振り", "motion": "動きの強さ", "frequency": "動く頻度", "expression": "表情",
    "backchannel": "相づち", "gaze": "視線", "detail": "説明の詳しさ",
}
_LEVEL_NAMES: dict[Level, str] = {"less": "控えめ", "normal": "通常どおり", "more": "豊か"}


def _grams(text: str) -> set[str]:
    clean = normalize_for_retrieval(text)
    return {clean[index:index + 3] for index in range(len(clean) - 2)}


def _targets(rules: tuple[AdaptiveRule, ...]) -> frozenset[tuple[Scene, Axis]]:
    return frozenset((rule.scene, rule.axis) for rule in rules)


def _guidance_targets(rules: tuple[InteractionGuidance, ...]) -> frozenset[tuple[Scene, str]]:
    return frozenset((rule.scene, "guidance:" + rule.facet) for rule in rules)


def _scope(item: ExperienceDraft | ExperienceProposal | ApprovedMemoryRef) -> frozenset[tuple[Scene, str]]:
    return _targets(item.rules) | _guidance_targets(item.guidance)


def _names_exact_setting(item: ApprovedMemoryRef, setting: AdaptiveRule | InteractionGuidance) -> bool:
    return (item.rules, item.guidance) == (
        ((setting,), ()) if isinstance(setting, AdaptiveRule) else ((), (setting,))
    )


class EmptyOrApprovedMemoryView:
    __slots__ = ("_items",)

    def __init__(self, items: tuple[PersistentMemory, ...]) -> None:
        self._items = items

    def list(self, limit: int = 200) -> tuple[PersistentMemory, ...]:
        return self._items[:limit]


@dataclass(frozen=True, slots=True)
class ApprovedMemorySnapshot:
    rows: tuple[PersistentMemory, ...] = ()

    def view(self) -> EmptyOrApprovedMemoryView:
        return EmptyOrApprovedMemoryView(self.rows)

    def references(self) -> tuple[ApprovedMemoryRef, ...]:
        return tuple(ApprovedMemoryRef(
            id=item.id, revision=item.revision, content=item.content, kind=item.kind,
            facet=item.facet, rules=stored_rules(item), guidance=stored_guidance(item),
            timeline=item.timeline.model_copy(update={
                "topic": item.timeline.topic if item.timeline.topic and safe_user_text(item.timeline.topic) else None,
                "scope": item.timeline.scope if item.timeline.scope and safe_user_text(item.timeline.scope) else None,
            }),
        ) for item in self.rows)


class VerificationDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    proposal_id: TurnId
    disposition: Literal["retained", "revised", "dropped", "added"]
    reason: Literal[
        "explicit_first_no_counterevidence", "same_policy_same_evidence", "stronger_owner_evidence",
        "second_pass_grounded", "second_pass_failed_grounding", "approved_duplicate", "approved_conflict",
        "later_owner_conflict", "competing_directions", "unsupported_replacement", "first_not_independently_grounded",
        "capacity",
    ]


@dataclass(frozen=True, slots=True)
class VerificationResolution:
    drafts: tuple[ExperienceDraft, ...]
    decisions: tuple[VerificationDecision, ...]


@dataclass(frozen=True, slots=True)
class _OwnerPolicySpan:
    turn_id: str
    turn_index: int
    start: int
    end: int
    key: tuple[Scene, str]
    value: str
    durable: bool


@dataclass(frozen=True, slots=True)
class _AdmittedDraft:
    draft: ExperienceDraft
    proposal: ExperienceProposal
    strong: bool
    covered: frozenset[tuple[str, int, int]]


async def discover_approved_for_review(
    window: ExperienceWindow, approved: ApprovedMemorySnapshot, lookups: tuple[ExperienceLookup, ...],
    discovery_versions: Mapping[str, tuple[int, str]], store: PersistentMemoryStore, retriever: MemoryRetriever,
    *, outcomes: list[LookupOutcome] | None = None,
) -> tuple[ApprovedMemorySnapshot, int]:
    """One bounded pass of local search. Use actual owner text, never a model-written query."""
    turns = {turn.turn_id: turn for turn in window.turns}
    known = {item.id: item for item in approved.rows}
    seen = set()
    searched = 0

    def record(lookup: ExperienceLookup, status, *, turn_id: str | None = None, memory_id: str | None = None) -> None:
        if outcomes is not None:
            outcomes.append(LookupOutcome(
                purpose=lookup.purpose, status=status, related_turn_id=turn_id, approved_id=memory_id,
            ))

    if discovery_versions.keys() <= known.keys():
        return approved, 0
    for lookup in lookups:
        if len(known) >= MAX_APPROVED:
            break
        evidence = _validate_evidence((lookup.anchor,), window, lookup_purpose=lookup.purpose)
        if not evidence:
            record(lookup, "invalid_anchor")
            continue
        span, = evidence
        full_normalized = normalize_for_retrieval(span.quote)
        if not 8 <= len(full_normalized) <= 220 or is_inventory_request(full_normalized):
            record(lookup, "invalid_anchor", turn_id=span.turn_id)
            continue
        turn = turns[span.turn_id]
        old_setting = _prior_setting_for_lookup(turn.message, span.start, span.end, window, lookup.purpose)
        query = _CLAUSE.split(span.quote, maxsplit=1)[0].strip() if old_setting else span.quote
        normalized = normalize_for_retrieval(query)
        if not 8 <= len(normalized) <= 220 or is_inventory_request(normalized):
            record(lookup, "invalid_anchor", turn_id=span.turn_id)
            continue
        if normalized in seen:
            record(lookup, "duplicate_anchor", turn_id=span.turn_id)
            continue
        seen.add(normalized)
        plan = plan_memory_query(query, (), turn.scene)
        if (old_setting or lookup.purpose == "compare_preference") and plan.on_date is None and plan.temporal == "past":
            # The old request may still be the currently approved preference, not a historical-time query.
            plan = replace(plan, temporal=None)
        result = await retriever.retrieve(query, limit=2, plan=plan)
        searched += 1
        contents = {row.id: row.content for row in result.snippets}
        active = {row.id: row for row in store.active()}
        for hit in result.hits:
            item = active.get(hit.id)
            if (
                item is None or item.id in known or item.revision != hit.revision
                or item.content != contents.get(hit.id)
                or discovery_versions.get(item.id) != (item.revision, item.content_hash)
                or hit.reason == "direct_recall" or not safe_user_text(item.content)
                or (lookup.purpose == "connect_experience" and item.kind != "episodic")
                or ((old_setting or lookup.purpose == "compare_preference") and item.facet != "preference")
            ):
                continue
            # One ranked match per owner anchor: a second guess costs disclosure, not just tokens.
            known[item.id] = item
            record(lookup, "added", turn_id=span.turn_id, memory_id=item.id)
            break
        else:
            record(lookup, "no_eligible_record", turn_id=span.turn_id)
    return ApprovedMemorySnapshot(tuple(known.values())), searched


def grounded_review_drafts(
    drafts: tuple[ExperienceDraft, ...], window: ExperienceWindow,
) -> tuple[ExperienceDraft, ...]:
    return tuple(
        draft for draft in drafts
        if _make_proposal(draft, window, "model") is not None
    )


def compare_verification(
    initial: tuple[ExperienceDraft, ...], before: ExperienceWindow,
    final: tuple[ExperienceDraft, ...], after: ExperienceWindow,
) -> VerificationChanges:
    def admitted(drafts: tuple[ExperienceDraft, ...], window: ExperienceWindow) -> dict[str, ExperienceProposal]:
        return {item.id: item for draft in drafts if (item := _make_proposal(draft, window, "model")) is not None}

    left, right = admitted(initial, before), admitted(final, after)
    shared = left.keys() & right.keys()
    revised = sum(
        (left[key].content, left[key].evidence) != (right[key].content, right[key].evidence) for key in shared
    )
    return VerificationChanges(
        initial=len(left), final=len(right), retained=len(shared) - revised, revised=revised,
        dropped=len(left.keys() - right.keys()), added=len(right.keys() - left.keys()),
    )


def _policy_values(item: ExperienceDraft | ExperienceProposal | ApprovedMemoryRef) -> dict[tuple[Scene, str], str]:
    return {(rule.scene, rule.axis): rule.level for rule in item.rules} | {
        (rule.scene, "guidance:" + rule.facet): rule.mode for rule in item.guidance
    }


def _prior_explanation_scene(turn: ExperienceTurn | None) -> Scene | None:
    if (
        turn is None or turn.scene not in _EXPLANATION_HEAD or not 2 <= len(turn.message) <= 500
        or not safe_user_text(turn.message) or former_feedback(turn.message) or transient_feedback(turn.message)
    ):
        return None
    named = {
        scene for scene, header in _EXPLANATION_HEAD.items()
        if header.search(turn.message) or _SCENE_SCOPE[scene].search(turn.message)
    }
    return turn.scene if named == {turn.scene} else None


def _owner_policy_spans(window: ExperienceWindow) -> tuple[_OwnerPolicySpan, ...]:
    signals = []
    for index, turn in enumerate(window.turns):
        message = turn.message
        if not safe_user_text(message):
            continue

        def add(
            start: int, end: int, key: tuple[Scene, str], value: str, *, owner=(turn.turn_id, index, message),
        ) -> None:
            turn_id, turn_index, owner_text = owner
            signals.append(_OwnerPolicySpan(
                turn_id, turn_index, start, end, key, value, _DURABLE.search(owner_text[start:end]) is not None,
            ))

        for span in extract_rule_spans(message):
            for rule in span.rules:
                value = "withdraw" if span.action == "retire" else rule.level
                add(span.start, span.end, (rule.scene, rule.axis), value)
        previous = window.turns[index - 1] if index else None
        for span in extract_guidance_spans(message, prior_explanation_scene=_prior_explanation_scene(previous)):
            for rule in span.items:
                add(span.start, span.end, (rule.scene, "guidance:" + rule.facet), rule.mode)
        if (withdraw := explicit_quoted_withdrawal(message)) is not None:
            text, rule = withdraw
            start = message.find(text)
            key = (rule.scene, rule.axis if isinstance(rule, AdaptiveRule) else "guidance:" + rule.facet)
            add(start, start + len(text), key, "withdraw")

        # The model may correctly read explicit "at the opening, give an example" wording the local
        # proposal generator does not cover. Recognize this narrow independent proof, not model prose.
        start = 0
        for boundary in (*_CLAUSE.finditer(message), None):
            end = boundary.start() if boundary is not None else len(message)
            raw = message[start:end]
            at = start + len(raw) - len(raw.lstrip())
            start = boundary.end() if boundary is not None else end
            text = raw.strip()
            opening = _DIRECT_OPENING.search(text)
            if not opening or not safe_user_text(text) or transient_feedback(text) or former_feedback(text) or (
                _DENIED_OPENING.search(text) or not _DURABLE.search(text)
            ):
                continue
            named = [scene for scene, pattern in _SCENE_SCOPE.items() if pattern.search(text)]
            if len(named) != 1 or _GENERAL_SCOPE.search(text):
                continue
            value = "example_first" if opening["subject"] in {"具体例", "実例", "たとえ"} else "concept_first"
            add(at, at + len(text), (named[0], "guidance:explanation"), value)
    return tuple(signals)


def _grounding(
    proposal: ExperienceProposal, signals: tuple[_OwnerPolicySpan, ...], order: dict[str, int],
) -> tuple[bool, bool, frozenset[tuple[str, int, int]]]:
    """Return present-opposition, independently explicit durable authority, and covered owner clauses."""
    values = _policy_values(proposal)
    latest_citation = proposal.evidence[-1]
    last_rank = order[latest_citation.turn_id]
    covered: set[tuple[str, int, int]] = set()
    explicit = bool(values)
    for key, direction in values.items():
        stance = "withdraw" if proposal.operation == "withdraw" else direction
        relevant = tuple(item for item in signals if item.key == key)
        if relevant:
            latest = max((item.turn_index, item.start) for item in relevant)
            latest_values = {item.value for item in relevant if (item.turn_index, item.start) == latest}
            if latest_values != {stance} and latest >= (last_rank, latest_citation.start):
                return True, False, frozenset()
        witnessed = {
            (item.turn_id, item.start, item.end) for item in relevant
            if item.value == stance and item.durable and any(
                ref.turn_id == item.turn_id and ref.start <= item.start and ref.end >= item.end
                for ref in proposal.evidence
            )
        }
        explicit &= bool(witnessed)
        covered.update(witnessed)
    return False, explicit, frozenset(covered)


def _new_approved_problem(
    proposal: ExperienceProposal, approved: tuple[ApprovedMemoryRef, ...], strong: bool,
) -> Literal["approved_conflict", "approved_duplicate"] | None:
    values = _policy_values(proposal)
    for item in approved:
        if item.id == proposal.target_id:
            continue
        previous = _policy_values(item)
        if proposal.operation == "remember" and values and previous == values:
            return "approved_duplicate"
        if not strong and any(previous[key] != values[key] for key in previous.keys() & values.keys()):
            return "approved_conflict"
    return None


def adjudicate_verification(
    first: tuple[ExperienceDraft, ...], before: ExperienceWindow,
    second: tuple[ExperienceDraft, ...], after: ExperienceWindow,
) -> VerificationResolution:
    """Use the second opinion without letting it erase stronger verified owner evidence."""
    signals = _owner_policy_spans(after)
    order = {turn.turn_id: index for index, turn in enumerate(after.turns)}
    previous_ids = {item.id for item in before.approved}
    new_approved = tuple(item for item in after.approved if item.id not in previous_ids)
    left: dict[str, _AdmittedDraft] = {}
    right: dict[str, _AdmittedDraft] = {}
    trace: dict[str, VerificationDecision] = {}
    chosen: dict[str, _AdmittedDraft] = {}

    def decision(proposal_id: str, disposition, reason) -> None:
        trace[proposal_id] = VerificationDecision(proposal_id=proposal_id, disposition=disposition, reason=reason)

    for is_second, drafts, admitted in ((False, first, left), (True, second, right)):
        for draft in drafts[:MAX_DRAFTS]:
            initial_proposal = _make_proposal(draft, after if is_second else before, "model")
            if not initial_proposal:
                if is_second:
                    key = _proposal_identity(draft, draft.summary or draft.evidence[-1].quote)
                    decision(key, "dropped", "second_pass_failed_grounding")
                continue
            key = initial_proposal.id
            proposal = _make_proposal(draft, after, "model")
            if proposal is None:
                decision(key, "dropped", "approved_duplicate")
                continue
            opposed, strong, covered = _grounding(proposal, signals, order)
            if opposed:
                decision(key, "dropped", "later_owner_conflict")
            elif problem := _new_approved_problem(proposal, new_approved, strong):
                decision(key, "dropped", problem)
            elif is_second and draft.operation != "remember" and not any(
                _TARGETED_REVISION.search(span.quote) and not _DECLINED_REVISION.search(span.quote)
                for span in proposal.evidence
            ) and key not in left:
                decision(key, "dropped", "unsupported_replacement")
            else:
                admitted[key] = _AdmittedDraft(draft, proposal, strong, covered)

    # Compare different directions and target operations on the same exact typed slot. Scope-specific
    # overrides are not contradictions to a different scene or to an untyped topic-specific note.
    conflicted: set[str] = set()
    for (lkey, litem), (rkey, ritem) in combinations(right.items(), 2):
        lvalues, rvalues = _policy_values(litem.proposal), _policy_values(ritem.proposal)
        if not any(lvalues[key] != rvalues[key] for key in lvalues.keys() & rvalues.keys()):
            continue
        lstrong = litem.strong or (lkey in left and left[lkey].strong)
        rstrong = ritem.strong or (rkey in left and left[rkey].strong)
        if lstrong == rstrong:
            losers = (lkey, rkey)
        else:
            losers = (rkey if lstrong else lkey,)
        conflicted.update(losers)
        for key in losers:
            decision(key, "dropped", "competing_directions")
    for lkey, litem in left.items():
        lvalues = _policy_values(litem.proposal)
        for rkey, ritem in right.items():
            if lkey == rkey or lkey in conflicted or rkey in conflicted:
                continue
            rvalues = _policy_values(ritem.proposal)
            clash = any(lvalues[key] != rvalues[key] for key in lvalues.keys() & rvalues.keys())
            overlaps_target = bool(lvalues == rvalues and lvalues and litem.draft.operation != ritem.draft.operation)
            if not clash and not overlaps_target:
                continue
            if litem.strong and not ritem.strong:
                conflicted.add(rkey)
                decision(rkey, "dropped", "competing_directions")
            elif ritem.strong and (not litem.strong or overlaps_target):
                conflicted.add(lkey)
                decision(lkey, "dropped", "stronger_owner_evidence")
            else:
                conflicted.update((lkey, rkey))
                decision(lkey, "dropped", "competing_directions")
                decision(rkey, "dropped", "competing_directions")

    for key, item in right.items():
        if key in conflicted:
            continue
        if previous := left.get(key):
            if not item.covered - previous.covered:
                chosen[key] = previous
                decision(key, "retained", "same_policy_same_evidence")
                continue
            decision(key, "revised", "stronger_owner_evidence")
        else:
            decision(key, "added", "second_pass_grounded")
        chosen[key] = item

    for key, item in left.items():
        if key in chosen or key in conflicted:
            continue
        if item.strong and item.draft.operation == "remember":
            chosen[key] = item
            decision(key, "retained", "explicit_first_no_counterevidence")
        else:
            decision(key, "dropped", "first_not_independently_grounded")

    limited = sorted(chosen.items(), key=lambda item: not item[1].strong)
    for key, _ in limited[MAX_DRAFTS:]:
        decision(key, "dropped", "capacity")
    return VerificationResolution(
        drafts=tuple(row.draft for _, row in limited[:MAX_DRAFTS]), decisions=tuple(trace.values()),
    )


def relevant_approved(
    turns: tuple[ExperienceTurn, ...], rows: tuple[PersistentMemory, ...],
) -> ApprovedMemorySnapshot:
    """Rank matching scopes first; exact wording overlap is the bounded fallback."""
    queries = tuple(_grams(turn.message) for turn in turns)
    mentioned = {
        (rule.scene, rule.axis)
        for turn in turns for span in extract_rule_spans(turn.message) for rule in span.rules
    }
    guidance = {
        (item.scene, "guidance:" + item.facet)
        for turn in turns for span in extract_guidance_spans(turn.message) for item in span.items
    }
    quoted = {withdrawal[1] for turn in turns if (withdrawal := explicit_quoted_withdrawal(turn.message)) is not None}
    ranked = []
    for item in rows:
        if not safe_user_text(item.content):
            continue
        rules = stored_rules(item)
        memory_words = _grams(item.content)
        overlap = max((len(words & memory_words) for words in queries), default=0)
        advisory = stored_guidance(item)
        scoped = len(_targets(rules) & mentioned) + len(_guidance_targets(advisory) & guidance)
        exact_quoted = (
            (len(rules) == 1 and not advisory and rules[0] in quoted)
            or (not rules and len(advisory) == 1 and advisory[0] in quoted)
        )
        if not exact_quoted and not scoped and not (overlap >= 3 and overlap >= (0.20 * len(memory_words))):
            continue
        ranked.append((exact_quoted, scoped, overlap, item))
    ranked.sort(key=lambda entry: entry[:3], reverse=True)
    return ApprovedMemorySnapshot(tuple(entry[3] for entry in ranked[:MAX_APPROVED]))


def _containing_clause(message: str, start: int, end: int) -> str:
    before = _CLAUSE.split(message[:start])[-1]
    after = _CLAUSE.split(message[end:])[0]
    return (before + message[start:end] + after).strip()


def _prior_setting_for_lookup(
    message: str, start: int, end: int, window: ExperienceWindow, purpose: LookupPurpose | None,
) -> bool:
    if purpose not in _PREFERENCE_LOOKUP_PURPOSES:
        return False
    old_clause = _CLAUSE.split(_containing_clause(message, start, end), maxsplit=1)[0].strip()
    if not former_feedback(old_clause) or not _NAMED_SETTING.search(old_clause):
        return False
    # Across a bounded window, the owner must actually be asking to compare/revise a setting.
    # This authorizes only local lookup against other already-approved preferences.
    return any(
        safe_user_text(turn.message) and not transient_feedback(turn.message)
        and (_VERIFY_OLD_SETTING.search(turn.message)
             or (_DURABLE.search(turn.message) and _CHANGE_SETTING_REQUEST.search(turn.message)))
        for turn in window.turns
    )


def _validate_evidence(
    references: tuple[EvidenceReference, ...], window: ExperienceWindow,
    *, lookup_purpose: LookupPurpose | None = None,
) -> tuple[EvidenceSpan, ...]:
    indexed = {turn.turn_id: (index, turn.message) for index, turn in enumerate(window.turns)}
    valid: list[tuple[int, EvidenceSpan]] = []
    for ref in references:
        entry = indexed.get(ref.turn_id)
        if entry is None or not safe_user_text(ref.quote):
            return ()
        rank, message = entry
        start = message.find(ref.quote)
        end = start + len(ref.quote)
        if start < 0 or message.find(ref.quote, start + 1) >= 0:
            return ()
        clause = _containing_clause(message, start, end)
        if not safe_user_text(clause) or transient_feedback(clause) or (
            former_feedback(clause) and not _prior_setting_for_lookup(message, start, end, window, lookup_purpose)
        ):
            return ()
        span = EvidenceSpan(turn_id=ref.turn_id, quote=ref.quote, start=start, end=end)
        if all(existing != span for _, existing in valid):
            valid.append((rank, span))
    valid.sort(key=lambda row: (row[0], row[1].start))
    return tuple(row[1] for row in valid)


def _review_feedback(evidence: tuple[EvidenceSpan, ...], window: ExperienceWindow) -> tuple[OwnerFeedback, ...]:
    turns = {turn.turn_id: turn for turn in window.turns}
    return tuple(dict.fromkeys(
        feedback for span in evidence
        for feedback in (turns[span.turn_id].feedback or observe_owner_feedback(turns[span.turn_id].message))
        if span.start < feedback.end and feedback.start < span.end
    ))


def _match_records(
    content: str, draft: ExperienceDraft, window: ExperienceWindow,
) -> tuple[ExperienceMatch, ...]:
    target_axes = _scope(draft)
    words = _grams(content)
    matches = []
    for item in window.approved:
        if (item.kind, item.facet) != (draft.kind, draft.facet):
            continue
        other = _grams(item.content)
        # A single-axis approval must not implicitly rewrite or disable other axes in a saved row.
        other_axes = _scope(item)
        if draft.operation == "withdraw" and set(item.guidance) != set(draft.guidance):
            continue
        collision = bool(target_axes) and target_axes == other_axes
        duplicate = normalize_for_retrieval(item.content) == normalize_for_retrieval(content)
        near = len(words & other) >= max(3, .55 * max(len(words), len(other)))
        new_annotation = bool(target_axes) and not other_axes and duplicate and draft.operation == "remember"
        if collision or new_annotation or (not target_axes and not other_axes and (duplicate or near)):
            matches.append(ExperienceMatch(id=item.id, revision=item.revision, content=item.content))
    return tuple(matches)


def _make_proposal(
    draft: ExperienceDraft, window: ExperienceWindow, source: ProposalSource,
) -> ExperienceProposal | None:
    evidence = _validate_evidence(draft.evidence, window)
    if not evidence:
        return None
    latest = evidence[-1].quote
    combined = " ".join(span.quote for span in evidence)
    feedback = _review_feedback(evidence, window)
    summary = " ".join(draft.summary.split()) if draft.summary is not None else None
    if summary and (not safe_user_text(summary) or transient_feedback(summary)):
        return None
    content = summary or latest
    if not normalize_for_retrieval(content):
        return None
    if (
        draft.facet == "preference" and (draft.rules or not draft.guidance)
        and any(has_paired_speech_rate_scope(span.quote) for span in evidence)
    ):
        return None  # Never replace a scoped contrast with an undifferentiated raw memory.
    if draft.facet == "preference" and feedback and all(item.kind == "evaluation" for item in feedback):
        # A person may prefer one response without asking to change future behavior. Repeated praise
        # or a delivery acknowledgment is not a persistent preference on its own.
        if not any(_DURABLE.search(span.quote) and _USER_INTENT.search(span.quote) for span in evidence):
            return None
    if source == "model":
        # These are shape/grounding checks, not a semantic-entailment verifier.
        if draft.facet == "preference" and not _USER_INTENT.search(combined):
            return None
        explicit_scenes = {scene for scene, pattern in _SCENE_SCOPE.items() if pattern.search(combined)}
        if _GENERAL_SCOPE.search(combined):
            explicit_scenes.add("general")
        if explicit_scenes and any(scene not in explicit_scenes for scene, _ in _scope(draft)):
            return None
        if draft.kind == "episodic" and not (_EXPERIENCE_ANCHOR.search(combined) and _PAST_ANCHOR.search(combined)):
            return None
        if draft.facet == "goal" and not _USER_INTENT.search(combined):
            return None
        if _NEGATIVE.search(latest) and any(rule.level == "more" for rule in draft.rules):
            return None
        if draft.operation == "update" and not _CORRECTION.search(latest):
            return None
        if draft.operation == "remember" and may_forget(latest):
            return None
        if draft.guidance and draft.operation != "withdraw" and any(
            not can_ground_guidance(item, tuple(span.quote for span in evidence)) for item in draft.guidance
        ):
            return None
    matches = _match_records(content, draft, window)
    if draft.operation == "withdraw" and (not may_forget(latest) or _KEEP_EXISTING.search(latest)):
        return None
    if draft.operation == "withdraw" and (named := explicit_quoted_withdrawal(latest)) is not None and not any(
        item.id == draft.target_id and _names_exact_setting(item, named[1]) for item in window.approved
    ):
        return None
    if draft.target_id is not None and not any(item.id == draft.target_id for item in matches):
        return None
    # Already-active equivalent policies should not be re-proposed.
    if draft.operation == "remember":
        for item in window.approved:
            same_policy = set(item.rules) == set(draft.rules) and set(item.guidance) == set(draft.guidance)
            if ((_scope(draft) and same_policy)
                or (not _scope(draft) and not _scope(item) and (item.kind, item.facet) == (draft.kind, draft.facet)
                    and normalize_for_retrieval(item.content) == normalize_for_retrieval(content))):
                return None
    identity = _proposal_identity(draft, content)
    return ExperienceProposal(
        id=identity, content=content, kind=draft.kind, facet=draft.facet, operation=draft.operation,
        source=source, evidence=evidence, rules=draft.rules, guidance=draft.guidance,
        matches=matches, target_id=draft.target_id, review=feedback[-1] if feedback else None,
    )


def _proposal_identity(draft: ExperienceDraft, content: str) -> str:
    semantics = sorted(
        [(rule.scene, rule.axis, rule.level) for rule in draft.rules]
        + [(item.scene, "guidance:" + item.facet, item.mode) for item in draft.guidance]
    ) or normalize_for_retrieval(content)
    data = json.dumps(
        (draft.operation, draft.kind, draft.facet, semantics, draft.target_id),
        ensure_ascii=False, separators=(",", ":"),
    )
    return sha256(data.encode("utf-8")).hexdigest()[:32]


def _safe_reference(
    turn: ExperienceTurn, previous_turn: ExperienceTurn | None, previous: tuple[ExperienceProposal, ...],
) -> ExperienceDraft | None:
    referent = _REFERENT.search(turn.message)
    if (
        previous_turn is None or referent is None or not _DURABLE.search(turn.message)
        or not safe_user_text(turn.message) or transient_feedback(turn.message)
    ):
        return None
    text = turn.message.strip().rstrip("。！？?!")
    if not 2 <= len(text) <= 260 or len(_CLAUSE.split(text)) != 1:
        return None
    if extract_rule_spans(turn.message[:referent.start()] + turn.message[referent.end():]):
        return None  # An explicit axis is more reliable than a guessed pronoun reference.
    alternatives = tuple(
        proposal for proposal in previous if len(proposal.rules) == 1 and proposal.operation != "withdraw"
        and proposal.evidence[-1].turn_id == previous_turn.turn_id
    )
    if len({_targets(proposal.rules) for proposal in alternatives}) != 1:
        return None
    prior = alternatives[-1]
    rule, = prior.rules
    choices: tuple[tuple[str, Level], ...] = (
        (r"控えめ|少なめ|静か|抑え|小さ|減ら", "less"),
        (r"大き|強め|増や|多め|豊か", "more"),
        (r"普通に|いつも通り|通常どおり", "normal"),
    )
    directions = {level for expression, level in choices if re.search(expression, turn.message)}
    if len(directions) != 1 or _NEGATIVE.search(turn.message) or not _USER_INTENT.search(turn.message):
        return None
    level = directions.pop()
    next_rule = AdaptiveRule(scene=rule.scene, axis=rule.axis, level=level)
    summary = _SCENE_NAMES[rule.scene] + "の" + _AXIS_NAMES[rule.axis] + "は" + _LEVEL_NAMES[level] + "にする"
    return ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", rules=(next_rule,),
        evidence=tuple(
            EvidenceReference(turn_id=span.turn_id, quote=span.quote) for span in prior.evidence[:MAX_EVIDENCE - 1]
        ) + (EvidenceReference(turn_id=turn.turn_id, quote=text),), target_id=None, summary=summary,
    )


def _merge(
    current: list[ExperienceProposal], proposal: ExperienceProposal, window: ExperienceWindow,
) -> None:
    by_turn = {turn.turn_id: index for index, turn in enumerate(window.turns)}
    incoming = _scope(proposal)
    latest = proposal.evidence[-1]
    replaced = []
    for item in current:
        if item.id == proposal.id or (
            incoming and incoming == _scope(item)
            and proposal.operation != "withdraw" and item.operation != "withdraw"
            and _CORRECTION.search(latest.quote) and latest.turn_id != item.evidence[-1].turn_id
            and by_turn[latest.turn_id] > by_turn[item.evidence[-1].turn_id]
        ):
            replaced.extend(item.evidence)
    if replaced:
        all_spans = (*replaced, *proposal.evidence)
        unique = {(span.turn_id, span.start, span.end): span for span in all_spans}
        evidence = tuple(sorted(unique.values(), key=lambda span: (by_turn[span.turn_id], span.start)))[-MAX_EVIDENCE:]
        current[:] = [row for row in current if row.id != proposal.id and row.evidence[-1] not in replaced]
        proposal = proposal.model_copy(update={"evidence": evidence})
    current.append(proposal)


def _remove_superseded(
    proposals: list[ExperienceProposal], window: ExperienceWindow,
) -> tuple[ExperienceProposal, ...]:
    by_turn = {turn.turn_id: index for index, turn in enumerate(window.turns)}
    retractions = [
        (index, _targets(span.rules))
        for index, turn in enumerate(window.turns)
        for span in extract_rule_spans(turn.message)
        if span.action == "retire"
    ]
    retractions.extend(
        (by_turn[row.evidence[-1].turn_id], _scope(row))
        for row in proposals if row.operation == "withdraw"
    )
    remaining = [
        row for row in proposals
        if row.operation == "withdraw" or not any(
            index > by_turn[row.evidence[-1].turn_id] and withdrawn & _scope(row)
            for index, withdrawn in retractions
        )
    ]
    return tuple(remaining[-MAX_DRAFTS:])


def _quoted_withdrawal_draft(turn: ExperienceTurn, window: ExperienceWindow) -> ExperienceDraft | None:
    named = explicit_quoted_withdrawal(turn.message)
    if named is None:
        return None
    quote, setting = named
    matching = [
        item for item in window.approved
        if (item.kind, item.facet) == ("semantic", "preference") and _names_exact_setting(item, setting)
    ]
    if len(matching) != 1:
        return None
    return ExperienceDraft(
        kind="semantic", facet="preference", operation="withdraw",
        rules=(AdaptiveRule(scene=setting.scene, axis=setting.axis, level="normal"),)
        if isinstance(setting, AdaptiveRule) else (),
        guidance=(setting,) if isinstance(setting, InteractionGuidance) else (),
        evidence=(EvidenceReference(turn_id=turn.turn_id, quote=quote),), target_id=matching[0].id, summary=None,
    )


async def local_proposals(
    window: ExperienceWindow, memory: ApprovedMemorySnapshot,
) -> tuple[ExperienceProposal, ...]:
    current: list[ExperienceProposal] = []
    store = memory.view()
    for index, turn in enumerate(window.turns):
        if not turn.message:
            continue
        if (withdrawal := _quoted_withdrawal_draft(turn, window)) is not None:
            if (candidate := _make_proposal(withdrawal, window, "rules")) is not None:
                _merge(current, candidate, window)
        result = await reflect_turn(
            ReflectionSnapshot(message=turn.message, reply="", scene=turn.scene, performed=turn.performed), store,
        )
        previous_turn = window.turns[index - 1] if index else None
        if (reference := _safe_reference(turn, previous_turn, tuple(current))) is not None:
            if (candidate := _make_proposal(reference, window, "rules")) is not None:
                _merge(current, candidate, window)
                continue
        spans = {
            turn.message[span.start:span.end]: span for span in extract_guidance_spans(
                turn.message, prior_explanation_scene=_prior_explanation_scene(previous_turn),
            )
        }
        guidance = {quote: span.items for quote, span in spans.items()}
        evidence_by_quote = {
            quote: (
                (EvidenceReference(turn_id=previous_turn.turn_id, quote=previous_turn.message),)
                if previous_turn is not None and span.uses_prior_scene else ()
            ) + (EvidenceReference(turn_id=turn.turn_id, quote=quote),)
            for quote, span in spans.items()
        }

        for row in result.candidates:
            operation: Operation = "remember"
            target = None
            advisory = guidance.pop(row.evidence, ()) if (row.kind, row.facet) == ("semantic", "preference") else ()
            scope = _targets(row.rules) | _guidance_targets(advisory)
            exact_targets = {
                memory.id for memory in window.approved if _scope(memory) == scope
            }
            choices = tuple(m for m in row.matches if m.id in exact_targets and m.reason == "overlap")
            match = choices[0] if len(choices) == 1 else None
            if row.action == "retire":
                if match is None:
                    continue
                operation, target = "withdraw", match.id
            elif match is not None and _CORRECTION.search(row.evidence):
                operation, target = "update", match.id
            evidence = evidence_by_quote.get(row.evidence) or (
                EvidenceReference(turn_id=turn.turn_id, quote=row.evidence),
            )
            draft = ExperienceDraft(
                kind=row.kind, facet=row.facet, operation=operation, rules=row.rules, guidance=advisory,
                evidence=evidence, target_id=target, summary=None,
            )
            if (candidate := _make_proposal(draft, window, "rules")) is not None:
                _merge(current, candidate, window)
        for quote, items in guidance.items():
            draft = ExperienceDraft(
                kind="semantic", facet="preference", operation="remember", rules=(), guidance=items,
                evidence=evidence_by_quote[quote], target_id=None, summary=None,
            )
            scope = _scope(draft)
            choices = tuple(item for item in window.approved if _scope(item) == scope)
            if len(choices) == 1 and _CORRECTION.search(quote) and set(items) != set(choices[0].guidance):
                draft = draft.model_copy(update={"operation": "update", "target_id": choices[0].id})
            if (candidate := _make_proposal(draft, window, "rules")) is not None:
                _merge(current, candidate, window)
    return _remove_superseded(current, window)


def _is_revision_after_quoted_withdrawal(local: ExperienceProposal, model: ExperienceProposal) -> bool:
    if (
        local.operation != "withdraw" or model.operation != "update" or local.target_id != model.target_id
        or explicit_quoted_withdrawal(local.evidence[-1].quote) is None
    ):
        return False
    withdrawn = local.evidence[-1]
    # An update can replace the local withdrawal only if it actually cites the subsequent revised preference.
    for span in model.evidence:
        if span.turn_id != withdrawn.turn_id or span.end <= withdrawn.end:
            continue
        revised = span.quote[max(0, withdrawn.end - span.start):].lstrip("。！？；;、 \t\r\n")
        if _USER_INTENT.search(revised) and not transient_feedback(revised) and not former_feedback(revised):
            return True
    return False


def merge_model_proposals(
    local: tuple[ExperienceProposal, ...], drafts: tuple[ExperienceDraft, ...], window: ExperienceWindow,
) -> tuple[ExperienceProposal, ...]:
    current = list(local)
    for draft in drafts[:MAX_DRAFTS]:
        candidate = _make_proposal(draft, window, "model")
        if candidate is None:
            continue
        newest = candidate.evidence[-1]
        # Keep a bounded local interpretation over an overlapping speculative typed one,
        # but allow the model to add older supporting spans for the same exact policy.
        related = next((
            row for row in current if row.source == "rules" and row.evidence[-1].turn_id == newest.turn_id
            and (
                _scope(row) & _scope(candidate)
                or (row.rules and candidate.rules and row.evidence[-1].quote == newest.quote)
            )
        ), None)
        if related is not None and (
            set(candidate.rules) != set(related.rules) or set(candidate.guidance) != set(related.guidance)
        ):
            if not _is_revision_after_quoted_withdrawal(related, candidate):
                continue
            current.remove(related)
        _merge(current, candidate, window)
    return _remove_superseded(current, window)


def review_model_scope_matches(
    proposals: tuple[ExperienceProposal, ...], store: PersistentMemoryStore,
) -> tuple[tuple[ExperienceProposal, ...], int]:
    """A model-defined scope may fetch local comparisons, but cannot select a new replacement ID."""
    eligible = [item for item in proposals if item.source == "model" and item.operation == "remember" and _scope(item)]
    if not eligible:
        return proposals, 0
    scopes = {_scope(item) for item in eligible}
    by_scope: dict[frozenset[tuple[Scene, str]], list[ApprovedMemoryRef]] = {}
    for item in store.active():
        if (item.kind, item.facet) != ("semantic", "preference") or not safe_user_text(item.content):
            continue
        scope = _targets(stored_rules(item)) | _guidance_targets(stored_guidance(item))
        if scope in scopes and len(by_scope.setdefault(scope, [])) < MAX_APPROVED:
            by_scope[scope].extend(ApprovedMemorySnapshot((item,)).references())

    reviewed = []
    matched: set[str] = set()
    candidate_ids = {item.id for item in eligible}
    for proposal in proposals:
        if proposal.id not in candidate_ids or not (rows := by_scope.get(_scope(proposal))):
            reviewed.append(proposal)
            continue
        same_policy = [
            row for row in rows if set(row.rules) == set(proposal.rules) and set(row.guidance) == set(proposal.guidance)
        ]
        if same_policy and len(same_policy) == len(rows):
            continue  # Do not ask the user to approve a duplicate inferred preference.
        matches = {match.id: match for match in proposal.matches}
        for row in rows:
            if row.id not in matches and len(matches) < MAX_APPROVED:
                matches[row.id] = ExperienceMatch(id=row.id, revision=row.revision, content=row.content)
                matched.add(row.id)
        reviewed.append(proposal.model_copy(update={"matches": tuple(matches.values())}))
    return tuple(reviewed), len(matched)


def apply_proposal(
    store: PersistentMemoryStore, proposal: ExperienceProposal, *,
    edited_content: str | None = None, replace_id: str | None = None,
) -> PersistentMemory:
    if proposal.target_id is not None and replace_id not in {None, proposal.target_id}:
        raise ValueError("候補の対象と選んだ記憶が一致しません。")
    target = replace_id or proposal.target_id
    match = next((row for row in proposal.matches if row.id == target), None)
    if target is not None and match is None:
        raise MemoryRevisionError("確認していない記憶は編集できません。")
    if match is not None and match.id not in store.current_versions({match.id: (match.revision, match.content)}):
        raise MemoryRevisionError("記憶が変更されています。最新の内容を確認してください。")
    if proposal.operation == "withdraw":
        if match is None or edited_content not in {None, proposal.content}:
            raise ValueError("利用停止の対象を確認してください。")
        result = store.set_enabled(match.id, False, expected_revision=match.revision)
        if result is None:
            raise MemoryRevisionError("対象はすでに削除されています。")
        return result
    content = " ".join((edited_content if edited_content is not None else proposal.content).split())
    if not 2 <= len(content) <= 500 or not safe_user_text(content) or transient_feedback(content):
        raise ValueError("保存する記憶の内容を見直してください。")
    if (proposal.rules or proposal.guidance) and content != " ".join(proposal.content.split()):
        rebuilt = {rule for span in extract_rule_spans(content) for rule in span.rules if span.action == "remember"}
        advisory = {rule for span in extract_guidance_spans(content) for rule in span.items}
        if rebuilt != set(proposal.rules) or advisory != set(proposal.guidance):
            raise ValueError("適応の意味が変わる場合は、次の会話で改めて候補として確認してください。")
    adaptation = ApprovedAdaptation(
        content_hash=sha256(content.encode("utf-8")).hexdigest(), evidence=proposal.evidence[-1].quote,
        origin="experience_model" if proposal.source == "model" else "rules", rules=proposal.rules,
        guidance=proposal.guidance,
    )
    if match is None:
        result, created = store.create(content, kind=proposal.kind, facet=proposal.facet, adaptation=adaptation)
        if not created and (proposal.rules or proposal.guidance) and (
            set(stored_rules(result)) != set(proposal.rules) or set(stored_guidance(result)) != set(proposal.guidance)
        ):
            raise ValueError("同じ文の記憶があります。置き換える記憶を確認してください。")
        return result
    result = store.update(
        match.id, content, kind=proposal.kind, facet=proposal.facet, enabled=True,
        expected_revision=match.revision, adaptation=adaptation,
    )
    if result is None:
        raise MemoryRevisionError("対象はすでに削除されています。")
    return result
