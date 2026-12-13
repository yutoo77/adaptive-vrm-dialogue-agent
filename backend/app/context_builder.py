from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from itertools import pairwise

from app.conversation import (
    MAX_SESSION_USER_PROMPT_CHARS,
    DialogueContext,
    DialoguePurpose,
    SessionExcerpt,
    SessionRevision,
    compact_text,
    dialogue_groups,
)
from app.interaction import ResponseStyle
from app.interaction_guidance import (
    GUIDANCE_LABELS,
    cadence_gap_ms,
    guidance_for_dialogue,
    speech_speed_percent,
    stored_guidance,
)
from app.performance import PerformancePlan
from app.persistent_memory import PersistentMemory
from app.shared_decision_recall import prior_decision_request
from app.turn_brief import interpret_turn, unquoted_text
from app.vision import TurnVisualContext, VisualReference

# Dynamic text budget only: excludes fixed instructions, serialization and schema.
MAX_CONTEXT_CHARS = 5600
MAX_TOOL_CHARS = 1800
MAX_SESSION_SUMMARY_CHARS = 1000
MAX_REVISION_DISTANCE = 12
_NO_LEARNED_OPENING = re.compile(
    r"(?:最後の答え|結論|答え|定義|要点)だけ|(?:例|たとえ)(?:は|が)?(?:いらな|不要|なし)|一言(?:で|だけ)"
)
_GENERIC_QUERY = re.compile(
    r"前に話した|前に話していた|先に話した|最初に話した|覚えて(?:いる|る)|この前|さっきの|その後|"
    r"どうなった|どうだった|もう一度|ください|教えて|説明して|何だっけ|なんだっけ|について|"
    r"話に戻|ところで|話題を変え|どういう|取り決め|決めたこと|気になって|あの件|あの話"
)
_CONCRETE_TOKEN = re.compile(r"[一-龯ァ-ヺー]{2,}|[a-z0-9]+(?:[-_][a-z0-9]+)*")
_NAMED_SCOPE = re.compile(r"([一-龯ァ-ヺーa-z0-9_-]{3,28})の([一-龯ァ-ヺーa-z0-9_-]{2,24})")
_GENERIC_TERMS = {"内容", "会話", "情報", "以前", "前回", "今日", "昨日", "時点", "最近", "質問", "必要", "相談"}
_EXCERPT_SENTENCES = re.compile(r"(?<=[。！？!?])\s*|[\r\n]+")
_EVIDENCE_CLAUSES = re.compile(r"(?<=[。！？!?])\s*|[\r\n、，;；]+")
_BACK_REFERENCE = re.compile(r"^(?:さっき|先ほど|今|直前)(?:の|は|を|について)|^(?:ひとつ|一つ)?訂正")
_CORRECTION = re.compile(r"訂正|じゃなく|ではなく|言い直|正しくは|本当は|違って")
_OTHER_TOPIC = re.compile(r"別件|別の(?:作品|計画|案件|話題)|話題を変え")
_CORRECTION_CONDITION = re.compile(
    r"(?:もし|仮に|たとえば|例えば|という例|かもしれない)"
    r"|訂正(?:しない|するなら|したら|した場合)|(?:では|じゃ)なくても"
)
_STATE_CHANGE = re.compile(
    r"(?:に|へ)(?:変更した|変えた|増やした|減らした|延ばした|短くした|切り替えた|移した)(?:よ|んだ)?[。！!\s]*$"
)
_UNSET_STATE = re.compile(r"[？?]|(?:なら|だったら|かもしれない|と仮定)|(?:決まって|決めて)(?:いない|ない)")
_CORRECTION_SUBJECT = re.compile(
    r"^(?:(?:さっき|先ほど|以前|前)(?:話した|の)\s*|(?:ひとつ|一つ)?訂正(?:するね|します)?[：:、。\s]+)*"
    r"([一-龯ァ-ヺーa-z0-9_-]{3,28})(?=の|は|が|について)"
)
_QUANTITY = r"[0-9一二三四五六七八九十]+(?:\.[0-9]+)?(?:時(?:間)?|分|秒|日|月|センチ|円|個|人|回)"
_OLD_VALUE = re.compile(
    r"(?<![0-9一二三四五六七八九十])"
    rf"({_QUANTITY})[」』\s]*?(?:とは違|は訂正|ではなく|じゃなく)"
)
_OLD_TEXT_VALUE = re.compile(r"(?:の[^、。！？!?\s]{1,24})?は([^、。！？!?\s]{2,24}?)(?:ではなく|じゃなく)")
_TYPO_SUBJECT = re.compile(rf"{_NAMED_SCOPE.pattern}(?:のこと|について)[、,\s]+(?:ごめん(?:ね|なさい)?|訂正)[。！!]*")
_TYPO_VALUES = re.compile(rf"({_QUANTITY})は(?:打ち間違い|誤記)で[、,\s]+({_QUANTITY})が正しい(?:よ|んだ)?[。！!]*")

_APPROVED_PREFERENCES: dict[str, ResponseStyle] = {
    "説明は短めが好み": "concise",
    "説明は詳しめが好み": "detailed",
    "説明は初心者向けが好み": "beginner",
    "私は短い説明が好きです": "concise",
    "私は詳しい説明が好きです": "detailed",
    "私は初心者向けの説明だと助かります": "beginner",
}
_GUIDANCE_SCENES: dict[DialoguePurpose, str] = {
    "general": "この会話", "learning": "学習", "consultation": "相談", "casual": "雑談", "development": "開発",
}


def style_from_preference(text: str) -> ResponseStyle | None:
    return _APPROVED_PREFERENCES.get(text.rstrip("。"))


def build_context(
    snapshot: DialogueContext,
    message: str,
    selected_style: ResponseStyle,
    *,
    adapt: bool,
    tool_data: str | None = None,
    tool_lookup_unavailable: bool = False,
    visual_description: str | None = None,
    visual_context: TurnVisualContext | None = None,
    visual_reference: VisualReference | None = None,
    preference_texts: tuple[str, ...] = (),
    guidance_memories: tuple[PersistentMemory, ...] = (),
    approved_acting_preferences: str | None = None,
    historical_recall: bool = False,
    durable_current: bool = False,
    max_context_chars: int = MAX_CONTEXT_CHARS,
) -> DialogueContext:
    brief = interpret_turn(message)
    minimal_exchange = brief.phatic or brief.intent == "closing"
    purpose = brief.purpose if adapt else "general"
    effective_style = selected_style
    guidance_style = selected_style
    if adapt:
        choices = {style for text in preference_texts if (style := style_from_preference(text)) is not None}
        if brief.explicit_style is not None:
            effective_style = guidance_style = brief.explicit_style
        elif not (minimal_exchange or brief.intent == "listen") and selected_style == "balanced" and len(choices) == 1:
            effective_style = choices.pop()

    # Do not truncate JSON into an invalid partial result.
    remaining = max(0, max_context_chars - len(message) - len(visual_description or ""))
    tool_data = tool_data if tool_data and len(tool_data) <= min(MAX_TOOL_CHARS, remaining) else None
    remaining -= len(tool_data or "")
    # Retain only revisions represented in forwarded history; unrelated excerpts are not evidence dependencies.
    history_sources = {
        dependency for row in (*snapshot.recent_messages, *snapshot.session_excerpts) for dependency in row.dependencies
    }
    dependencies = [dep for dep in snapshot.history_dependencies if dep not in history_sources]
    previous = snapshot.recent_messages
    recent = dialogue_groups(previous)
    history = []
    if (brief.phatic and brief.intent != "closing" and previous
            and previous[-1].source == "initiative" and len(previous[-1].content) <= remaining):
        # A brief acknowledgment can refer to a genuinely delivered opener,
        # even when ordinary context is omitted for a short social turn.
        history.append(previous[-1])
        remaining -= len(previous[-1].content)
    if not minimal_exchange and recent:
        pair = recent[-1]
        size = sum(len(item.content) for item in pair)
        if size <= remaining:
            recent.pop()
            history[:0] = pair
            remaining -= size

    acting_preferences = None
    approved_opening = None
    speech_gap_ms = 0
    speed_percent = 100
    speed_source = None
    guidance_dependencies = ()
    if adapt:
        possible_guidance = () if minimal_exchange else guidance_memories
        resolved = guidance_for_dialogue(
            possible_guidance, purpose, unquoted_text(message), guidance_style,
            durable_current=durable_current,
        )
        speech_gap_ms = cadence_gap_ms(resolved.items)
        speed_percent = speech_speed_percent(resolved.items)
        if speed_percent != 100:
            speed_source = "current" if "speech_rate" in resolved.current_facets else "approved"
        # Audio guidance is enforced by playback, not by putting it into the character's wording.
        applied = {
            item for item in resolved.items
            if item.facet in {"cadence", "speech_rate"}
        }
        learned_explanation = {
            rule for row in resolved.records
            if row.adaptation is not None and row.adaptation.origin == "behavior_hypothesis"
            for rule in stored_guidance(row)
            if rule.mode in {"example_first", "concept_first"}
        } if "explanation" not in resolved.current_facets else set()
        suppress_learned_opening = bool(_NO_LEARNED_OPENING.search(unquoted_text(message)))
        dialogue_guidance = tuple(
            item for item in resolved.items if item.facet not in {"cadence", "speech_rate"}
            and brief.intent != "listen"
            and not (item in learned_explanation and suppress_learned_opening)
            and not (item.facet == "support" and brief.intent in {"compare", "critique"}
                     and item.facet not in resolved.current_facets)
        )
        if dialogue_guidance:
            advisory = "接し方の参考（人格や現在の依頼を変えない）: " + "。".join(
                f"{_GUIDANCE_SCENES[item.scene]}では{GUIDANCE_LABELS[item.mode]}" for item in dialogue_guidance
            )
            if len(advisory) <= remaining:
                acting_preferences = advisory
                remaining -= len(advisory)
                applied.update(dialogue_guidance)
                for item in dialogue_guidance:
                    if item in learned_explanation and item.mode in {"example_first", "concept_first"}:
                        approved_opening = item.mode
        guidance_dependencies = tuple(
            (row.id, row.revision, row.content_hash)
            for row in resolved.records if applied.intersection(stored_guidance(row))
        )
        dependencies.extend(guidance_dependencies)

    # Only carry an approved policy if it fits as a complete block. It cannot grow after this budget applies.
    for advice in (snapshot.acting_preferences, approved_acting_preferences):
        if advice and not (minimal_exchange or brief.intent == "listen"):
            separator = "; " if acting_preferences else ""
            if len(advice) + len(separator) <= remaining:
                acting_preferences = (acting_preferences or "") + separator + advice
                remaining -= len(advice) + len(separator)

    memories = []
    may_recall = not minimal_exchange and (not brief.skip_personal_recall or historical_recall)
    for memory in snapshot.relevant_memories if may_recall else ():
        chars = len(memory.prompt_text())
        if chars <= remaining:
            memories.append(memory)
            remaining -= chars
    recall_status = snapshot.recall_status
    shared_decision_turn = prior_decision_request(message)
    if not memories and recall_status is None and shared_decision_turn:
        recall_status = "unavailable"

    summary = None
    chosen: tuple[SessionExcerpt, ...] = ()
    may_include_previous = not minimal_exchange and (brief.intent != "listen" or not brief.skip_personal_recall)
    if may_include_previous and snapshot.session_excerpts:
        # Explicitly related older excerpts compete with stale recent chatter, not with the current exchange.
        related = _relevant_excerpts(
            message, snapshot.session_excerpts, snapshot.session_recent_excerpts,
            explicit=brief.explicit_recall or historical_recall,
        )
        if related:
            summary, chosen = _fit_excerpts(related, min(remaining, MAX_SESSION_SUMMARY_CHARS))
            for excerpt in chosen:
                dependencies.extend(excerpt.dependencies)
            remaining -= len(summary or "")
    # Keep complete recent turns and any delivered initiative that followed them.
    for pair in reversed(recent) if may_include_previous else ():
        size = sum(len(item.content) for item in pair)
        if size > remaining:
            break
        history[:0] = pair
        remaining -= size

    if not summary and may_include_previous and remaining:
        if not adapt and snapshot.session_excerpts:
            # Local Mock keeps its existing recent-compaction behavior as a deliberately weaker baseline.
            summary, chosen = _fit_excerpts(
                tuple((row,) for row in reversed(snapshot.session_excerpts)), min(remaining, MAX_SESSION_SUMMARY_CHARS),
            )
            for excerpt in chosen:
                dependencies.extend(excerpt.dependencies)
        elif not snapshot.session_excerpts and snapshot.session_summary and len(snapshot.session_summary) <= remaining:
            # Some standalone providers supply an already-bounded string rather than session excerpts.
            summary = snapshot.session_summary
        remaining -= len(summary or "")
    if may_include_previous and snapshot.corrected_thread and remaining:
        earlier = "訂正前の利用者の発言（作業の文脈のみ。現在の事実の根拠にしない）：\n" + "\n".join(
            "・" + text for text in snapshot.corrected_thread
        )
        if len(earlier) + 1 <= remaining:
            summary = (summary + "\n" if summary else "") + earlier
            remaining -= len(earlier) + 1
    dependencies.extend(dependency for row in history for dependency in row.dependencies)

    return replace(
        snapshot,
        recent_messages=tuple(history),
        recall_status=recall_status,
        session_summary=summary,
        session_excerpts=chosen,
        session_recent_excerpts=(),
        corrected_thread=(),
        relevant_memories=tuple(memories),
        emotional_continuity=None if adapt and brief.topic_changed else snapshot.emotional_continuity,
        purpose=purpose,
        tool_data=tool_data,
        tool_lookup_unavailable=tool_lookup_unavailable,
        visual_description=visual_description,
        visual_context=visual_context,
        visual_reference=visual_reference,
        adaptation_enabled=adapt,
        declared_state=brief.declared_state if adapt else None,
        effective_style=effective_style,
        explicit_style=brief.explicit_style if adapt else None,
        turn_intent=brief.intent if adapt else None,
        shared_decision_turn=shared_decision_turn,
        short_social_exchange=brief.phatic,
        single_sentence=adapt and brief.single_sentence,
        acting_preferences=acting_preferences,
        approved_opening=approved_opening,
        speech_gap_ms=speech_gap_ms,
        speech_speed_percent=speed_percent,
        speech_speed_source=speed_source,
        history_dependencies=tuple(dict.fromkeys(dependencies)),
        guidance_dependencies=guidance_dependencies,
        input_chars=max_context_chars - remaining,
    )


def classify_purpose(message: str) -> DialoguePurpose:
    return interpret_turn(message).purpose


def topic_shift(message: str) -> bool:
    return interpret_turn(message).topic_changed


def _relevant_excerpts(
    message: str, excerpts: tuple[SessionExcerpt, ...], recent_excerpts: tuple[SessionExcerpt, ...], *, explicit: bool,
) -> tuple[tuple[SessionExcerpt, ...], ...]:
    # A former assistant answer is not a referent: rank only on what the user actually wrote.
    normalized = unicodedata.normalize("NFKC", message.lower())
    terms = set(_CONCRETE_TOKEN.findall(_GENERIC_QUERY.sub(" ", normalized)))
    terms = {
        word for word in terms if 2 <= len(word) <= 28 and word not in _GENERIC_TERMS
        and (not word.isascii() or any(char.isalpha() for char in word))
    }
    if not terms:
        return ()
    query_scopes = {scope for scope in _NAMED_SCOPE.findall(normalized) if set(scope) <= terms}

    def score(text: str) -> int:
        passage = unicodedata.normalize("NFKC", text.lower())
        words = set(_CONCRETE_TOKEN.findall(passage))
        return sum(min(10, 2 * len(term)) for term in terms & words)

    scoped = tuple(
        excerpt for excerpt in excerpts
        if query_scopes.intersection(_NAMED_SCOPE.findall(unicodedata.normalize("NFKC", excerpt.user.lower())))
    )
    # Once an exact object+aspect is known, a matching aspect on a sibling object is not recall evidence.
    scored = [(score(excerpt.user), excerpt) for excerpt in scoped or excerpts]
    found = [
        excerpt for amount, excerpt in sorted(scored, key=lambda item: (-item[0], -item[1].turn))
        if amount >= (4 if explicit else 6)
    ]

    def focused(excerpt: SessionExcerpt, anchors: set[str]) -> SessionExcerpt:
        if len(excerpt.user) <= MAX_SESSION_USER_PROMPT_CHARS:
            return excerpt
        sentences = _EXCERPT_SENTENCES.split(excerpt.user)
        best = max(range(len(sentences)), key=lambda index: score(sentences[index]) + sum(
            min(10, len(anchor)) for anchor in anchors if anchor in sentences[index]
        ))
        neighborhood = "".join(sentences[max(0, best - 1):best + 2])
        prefix = "（抜粋）"
        limit = MAX_SESSION_USER_PROMPT_CHARS - len(prefix)
        if len(neighborhood) <= limit:
            snippet = neighborhood
        else:
            snippet = _excerpt_at_anchor(sentences[best], anchors, limit)
        return replace(excerpt, user=prefix + snippet)

    # Keep uniquely linked revisions with their original turns. A recent revision can target a compacted turn.
    sources = (*excerpts, *recent_excerpts)
    by_turn = {excerpt.turn: excerpt for excerpt in sources}
    parent: dict[int, tuple[int, SessionRevision]] = {}
    followers: dict[int, list[tuple[int, set[str]]]] = {}
    for index, follow in enumerate(sources):
        current = _normalized_unquoted(follow.user)
        if _CORRECTION_CONDITION.search(current):
            continue
        revisions: list[tuple[str, SessionRevision]] = []
        parts = [part.strip() for part in _EXCERPT_SENTENCES.split(current) if part.strip()]
        for part in parts:
            if _CORRECTION.search(part):
                revisions.append((part, "correction"))
            elif _STATE_CHANGE.search(part):
                revisions.append((part, "state_change"))
        # A same-turn named lead-in can scope an immediately following, explicit numeric typo correction.
        for lead, part in pairwise(parts):
            name, typo = _TYPO_SUBJECT.fullmatch(lead), _TYPO_VALUES.fullmatch(part)
            if name and typo and typo[1] != typo[2]:
                evidence = f"{name[1]}の{name[2]}は{typo[1]}ではなく{typo[2]}。"
                revisions.append((evidence, "correction"))
        if not revisions:
            continue
        matches = []
        for previous in reversed(sources[:index]):
            distance = follow.turn - previous.turn
            if distance > MAX_REVISION_DISTANCE:
                break
            for clause, kind in revisions:
                if link := _revision_anchor(previous.user, clause, terms, adjacent=distance == 1, kind=kind):
                    matches.append((previous.turn, link, kind))
        if len(matches) == 1:
            source_turn, link, kind = matches[0]
            parent[follow.turn] = (source_turn, kind)
            followers.setdefault(source_turn, []).append((follow.turn, link))

    groups: list[tuple[SessionExcerpt, ...]] = []
    seen = set()
    for excerpt in found[:4]:
        root = excerpt.turn
        while root in parent:
            root = parent[root][0]
        if root in seen:
            continue
        seen.add(root)
        members: dict[int, set[str]] = {root: set(terms)}
        queue = [root]
        for turn in queue:
            for next_turn, anchors in followers.get(turn, []):
                members[turn].update(anchors)
                members[next_turn] = terms | anchors
                queue.append(next_turn)
        groups.append(tuple(
            replace(focused(by_turn[turn], anchors), revises_turn=parent[turn][0], revision_kind=parent[turn][1])
            if turn in parent else focused(by_turn[turn], anchors)
            for turn, anchors in sorted(members.items())
        ))
    return tuple(groups)


def _normalized_unquoted(message: str) -> str:
    return unicodedata.normalize("NFKC", unquoted_text(message)).casefold().strip()


def _revision_anchor(
    previous: str, current: str, terms: set[str], *, adjacent: bool, kind: SessionRevision,
) -> set[str]:
    subject = _CORRECTION_SUBJECT.match(current)
    named_subject = {subject[1]} if subject and subject[1] in terms else set()
    if _OTHER_TOPIC.search(current) or not (named_subject or adjacent and _BACK_REFERENCE.search(current)):
        return set()
    # A different explicit subject must not fall back to an adjacent bare number match.
    if subject and not named_subject:
        return set()
    clauses = _EVIDENCE_CLAUSES.split(_normalized_unquoted(previous))
    slot = None
    if subject:
        # A preceding sentence can discuss several objects; the old value itself must belong to this subject.
        slot = re.match(r"の([^は、。！？!?\s]+)は", current[subject.end():])
        clauses = [clause for clause in clauses if (
            subject[1] in _CONCRETE_TOKEN.findall(clause)
            and (not slot or f"{subject[1]}の{slot[1]}は" in clause)
        )]
    if kind == "state_change":
        # A changed state lacks a displaced value. Only link a single explicitly named field, never just a number.
        if slot and len(clauses) == 1 and not _UNSET_STATE.search(clauses[0]):
            return named_subject | {slot[1]}
        return set()
    # An earlier correction names both old and new values; only its new side is usable.
    prior = " ".join(_OLD_TEXT_VALUE.sub(" ", _OLD_VALUE.sub(" ", clause)) for clause in clauses)
    numeric = "0-9一二三四五六七八九十"
    values = {
        value for value in _OLD_VALUE.findall(current)
        if len(re.findall(rf"(?<![{numeric}.]){re.escape(value)}(?![間半頃台{numeric}])", prior)) == 1
    }
    if named_subject:
        word_char = "一-龯ァ-ヺーa-z0-9_-"
        values.update(
            value for value in _OLD_TEXT_VALUE.findall(current)
            if len(re.findall(rf"(?<![{word_char}]){re.escape(value)}(?![{word_char}])", prior)) == 1
        )
    return named_subject | values if values else set()


def _excerpt_at_anchor(sentence: str, terms: set[str], limit: int) -> str:
    if len(sentence) <= limit:
        return sentence
    lower = sentence.lower()
    for term in sorted(terms, key=lambda word: (-len(word), word)):
        if (index := lower.find(term)) >= 0:
            window = limit - 2  # reserve a marker at either missing edge
            start = max(0, min(index - window // 3, len(sentence) - window))
            end = start + window
            return ("…" if start else "") + sentence[start:end] + ("…" if end < len(sentence) else "")
    return compact_text(sentence, limit)


def _fit_excerpts(
    groups: tuple[tuple[SessionExcerpt, ...], ...], available: int,
) -> tuple[str | None, tuple[SessionExcerpt, ...]]:
    chosen: dict[int, SessionExcerpt] = {}
    for group in groups:
        missing = tuple(excerpt for excerpt in group if excerpt.turn not in chosen)
        amount = sum(len(excerpt.prompt_text()) + 1 for excerpt in missing) - bool(missing and not chosen)
        if amount <= available:
            chosen.update({
                excerpt.turn: replace(excerpt, user=compact_text(excerpt.user, MAX_SESSION_USER_PROMPT_CHARS))
                for excerpt in missing
            })
            available -= amount
    ordered = tuple(chosen[key] for key in sorted(chosen))
    return "\n".join(excerpt.prompt_text() for excerpt in ordered) or None, ordered


def regulate_performance(plan: PerformancePlan, context: DialogueContext) -> PerformancePlan:
    if not context.adaptation_enabled:
        return plan
    # A declared serious conversation is a presentation constraint, not an
    # inference about the user's emotions. The normal state machine still applies.
    if context.purpose == "consultation" or context.declared_state == "tired":
        consulting = context.purpose == "consultation"
        return plan.model_copy(update={
            "emotion": "cautious" if consulting else "gentle",
            "intensity": min(plan.intensity, 0.36),
            "gesture": "none",
            "voice_style": "serious" if consulting else "gentle",
            "cues": [],
        })
    if context.declared_state == "pleased":
        return plan.model_copy(update={
            "emotion": "happy", "intensity": min(plan.intensity, 0.5), "voice_style": "warm",
        })
    return plan
