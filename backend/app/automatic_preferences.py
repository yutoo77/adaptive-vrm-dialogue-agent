"""Save only a typed, explicitly ongoing preference. Inference has a separate lane."""

from dataclasses import dataclass
from hashlib import sha256

from app.adaptive_contract import AdaptiveRule, ApprovedAdaptation, InteractionGuidance, PreferenceSlot, preference_slot
from app.adaptive_policy import extract_rule_spans, ongoing_preference, stored_rules
from app.automatic_evidence import AutomaticMemoryEvidence, OwnerMemorySignal, contains_sensitive_memory_text
from app.behavior_store import PreferenceAdmission, PreferenceStamp
from app.interaction_guidance import GUIDANCE_LABELS, ongoing_guidance_spans, stored_guidance
from app.longitudinal_memory import MemoryTimeline
from app.persistent_memory import PersistentMemory, PersistentMemoryStore

_SCENES = {
    "general": "普段", "casual": "雑談", "consultation": "相談", "learning": "学習", "development": "開発",
}
_AXES = {
    "wave": "手振り", "motion": "身振り", "frequency": "動きの頻度", "expression": "表情",
    "backchannel": "相づち", "gaze": "視線", "detail": "説明量",
}
_LEVELS = {"less": "控えめ", "normal": "標準", "more": "多め"}
Preference = AdaptiveRule | InteractionGuidance


@dataclass(frozen=True, slots=True)
class ExplicitPreference:
    item: Preference
    quote: str
    retire: bool = False


def _matches(row: PersistentMemory, target: PreferenceSlot) -> bool:
    info = row.adaptation
    return bool(info and info.origin == "explicit_preference_auto" and (
        len(info.rules) + len(info.guidance) == 1
    ) and preference_slot((*info.rules, *info.guidance)[0]) == target)


def auto_preferences(
    store: PersistentMemoryStore, message: str, request_id: str, *, admission: PreferenceAdmission | None = None,
) -> str | None:
    # A turn can contain more than the directive; never retain a sensitive quote.
    if contains_sensitive_memory_text(message) or any(
        phrase in message for phrase in ("覚えないで", "保存しないで", "記憶しないで", "内緒")
    ):
        return None
    candidates = []
    for span in extract_rule_spans(message):
        quote = " ".join(message[span.start:span.end].split())
        if not ongoing_preference(quote) and span.action != "retire":
            continue
        for rule in span.rules:
            candidates.append(ExplicitPreference(rule, quote, span.action == "retire"))
    for span in ongoing_guidance_spans(message):
        quote = " ".join(message[span.start:span.end].split())
        for guidance in span.items:
            candidates.append(ExplicitPreference(guidance, quote))
    return save_explicit_preferences(store, tuple(candidates), request_id, expected=admission)


def unchanged_preferences(
    store: PersistentMemoryStore, candidates: tuple[ExplicitPreference, ...], expected: PreferenceAdmission,
) -> tuple[ExplicitPreference, ...]:
    return tuple(
        candidate for candidate in candidates
        if store.behavior.preference_allows((preference_slot(candidate.item), expected))
    )


def save_explicit_preferences(
    store: PersistentMemoryStore, candidates: tuple[ExplicitPreference, ...], request_id: str,
    *, preserve_manual: bool = False, expected: PreferenceStamp | PreferenceAdmission | None = None,
) -> str | None:
    """Persist only authorized typed owner preferences; same-slot contradictions are a no-op."""
    collected: dict[PreferenceSlot, list[ExplicitPreference]] = {}
    for candidate in candidates:
        collected.setdefault(preference_slot(candidate.item), []).append(candidate)
    if not collected:
        return None
    saved, retired, rejected = 0, 0, 0
    for target, options in list(collected.items())[:4]:
        guard = (target, expected) if expected is not None else None
        chosen = options[-1]
        item, quote, retire = chosen.item, chosen.quote, chosen.retire
        if len({(row.item, row.retire) for row in options}) != 1:
            continue
        matches = tuple(row for row in store.list(limit=500) if _matches(row, target))
        if len(matches) > 1 or (matches and not matches[0].enabled):
            # A disabled row represents a previous owner decision. Do not silently revive it.
            continue
        existing = matches[0] if matches else None
        if (
            preserve_manual and existing and existing.automatic_evidence and
            any(signal.request_id == request_id for signal in existing.automatic_evidence.signals)
        ):
            # The immediate, deterministic path already handled this axis for
            # this committed turn; a second interpretation is not new authority.
            continue
        if preserve_manual and any(
            preference_slot(policy) == target
            for row in store.active() if row.id != (existing.id if existing else None)
            and not (row.adaptation and row.adaptation.origin == "behavior_hypothesis")
            for policy in (*stored_rules(row), *stored_guidance(row))
        ):
            continue
        try:
            if retire:
                if existing:
                    if store.set_enabled(
                        existing.id, False, expected_revision=existing.revision, preference_guard=guard,
                    ):
                        retired += 1
                        expected = _own_write(expected, target)
                elif isinstance(expected, PreferenceAdmission):
                    store.reaffirm_preference((target, expected), None)
                continue
            label = (
                f"{_AXES[item.axis]}は{_LEVELS[item.level]}にする"
                if isinstance(item, AdaptiveRule) else GUIDANCE_LABELS[item.mode]
            )
            content = f"接し方：{_SCENES[item.scene]}では{label}。"
            if existing and existing.content == content:
                if isinstance(expected, PreferenceAdmission):
                    store.reaffirm_preference((target, expected), existing)
                continue
            adaptation = ApprovedAdaptation(
                content_hash=sha256(content.encode()).hexdigest(), evidence=quote, origin="explicit_preference_auto",
                rules=(item,) if isinstance(item, AdaptiveRule) else (),
                guidance=(item,) if isinstance(item, InteractionGuidance) else (),
            )
            evidence = AutomaticMemoryEvidence(
                origin="owner_adaptation", signals=(OwnerMemorySignal(
                    request_id=request_id, recorded_at=store.clock_now(), quote=quote[:180],
                ),),
            )
            record, created = store.save_automatic(
                content, evidence, kind="semantic", facet="preference",
                timeline=existing.timeline if existing else MemoryTimeline(),
                predecessor=existing, transition="correct" if existing else None, adaptation=adaptation,
                preference_guard=guard,
            )
            # A statement from this turn may already have been recorded by
            # the parallel memory lane and promoted in place to a typed policy.
            if created or existing is not None or (
                record.revision > 1 and record.adaptation == adaptation and record.automatic_evidence == evidence
            ):
                saved += 1
                expected = _own_write(expected, target)
        except ValueError:
            # Persistence limits, uniqueness or CAS never turn a completed conversation into an error.
            rejected += 1
    notices = []
    if saved:
        notices.append("これからの接し方を更新しました。")
    if retired:
        notices.append("覚えていた接し方を利用停止にしました。")
    if rejected:
        notices.append("一部の接し方は記憶に保存できませんでした。")
    return " ".join(notices) or None


def _own_write(
    stamp: PreferenceStamp | PreferenceAdmission | None, target: PreferenceSlot,
) -> PreferenceStamp | PreferenceAdmission | None:
    if stamp is None or isinstance(stamp, PreferenceAdmission):
        return stamp
    # Only accept the exact generation increment from our own mutation. Reading
    # a fresh snapshot here would also accidentally accept another process's edit.
    return stamp[0], {**stamp[1], target: stamp[1].get(target, 0) + 1}
