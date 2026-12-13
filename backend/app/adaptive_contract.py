from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Scene = Literal["general", "casual", "consultation", "learning", "development"]
Axis = Literal["wave", "motion", "frequency", "expression", "backchannel", "gaze", "detail"]
Level = Literal["less", "normal", "more"]
Origin = Literal["rules", "ollama", "experience_model", "behavior_hypothesis", "explicit_preference_auto"]
PolicySource = Literal["default", "approved", "current", "conflict"]
GuidanceFacet = Literal["explanation", "distance", "support", "cadence", "speech_rate"]
GuidanceMode = Literal[
    "example_first", "concept_first", "small_steps", "friendly", "reserved", "listen_first", "compare_options",
    "unhurried", "brief_pause", "no_extra_pause", "slower_speech", "faster_speech", "normal_speech",
]
PreferenceSlot = tuple[Scene, str]

AXES: tuple[Axis, ...] = ("wave", "motion", "frequency", "expression", "backchannel", "gaze", "detail")
GUIDANCE_FACETS: dict[GuidanceMode, GuidanceFacet] = {
    "example_first": "explanation", "concept_first": "explanation", "small_steps": "explanation",
    "friendly": "distance", "reserved": "distance",
    "listen_first": "support", "compare_options": "support",
    "unhurried": "cadence", "brief_pause": "cadence", "no_extra_pause": "cadence",
    "slower_speech": "speech_rate", "faster_speech": "speech_rate", "normal_speech": "speech_rate",
}


class AdaptiveRule(BaseModel):
    """Only these named presentation preferences can influence the character."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scene: Scene
    axis: Axis
    level: Level


class InteractionGuidance(BaseModel):
    """Advisory dialogue preference, not a persona or permission change."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scene: Scene
    mode: GuidanceMode

    @property
    def facet(self) -> GuidanceFacet:
        return GUIDANCE_FACETS[self.mode]


def preference_slot(item: AdaptiveRule | InteractionGuidance) -> PreferenceSlot:
    return item.scene, ("axis:" + item.axis if isinstance(item, AdaptiveRule) else "guidance:" + item.facet)


class ApprovedAdaptation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    evidence: str = Field(min_length=2, max_length=500)
    origin: Origin
    rules: tuple[AdaptiveRule, ...] = Field(max_length=7)
    guidance: tuple[InteractionGuidance, ...] = Field(default=(), max_length=3)

    @model_validator(mode="after")
    def require_unique_targets(self) -> ApprovedAdaptation:
        if len({(rule.scene, rule.axis) for rule in self.rules}) != len(self.rules):
            raise ValueError("Approved directives cannot conflict with one another.")
        if len({(rule.scene, rule.facet) for rule in self.guidance}) != len(self.guidance):
            raise ValueError("Approved guidance cannot conflict with itself.")
        return self


class AdaptivePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scene: Scene
    wave: Level = "normal"
    motion: Level = "normal"
    frequency: Level = "normal"
    expression: Level = "normal"
    backchannel: Level = "normal"
    gaze: Level = "normal"
    detail: Level = "normal"
    sources: dict[Axis, PolicySource] = Field(default_factory=dict)
    memory_ids: tuple[str, ...] = ()
    conflicts: tuple[Axis, ...] = ()
