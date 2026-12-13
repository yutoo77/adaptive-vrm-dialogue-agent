"""Small owner-statement receipts, not a persisted conversation log."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

_SENSITIVE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f]|パスワード|パスコード|暗証番号|秘密鍵|アクセス(?:キー|トークン)|"
    r"api\s*(?:キー|key)|クレジットカード|カード番号|口座|マイナンバー|学籍番号|住所|電話番号|本名|"
    r"sk[-_][a-z0-9_-]{12,}|[\w.+-]+@[\w.-]+|https?://|\b\d{7,}\b|(?:\d[ -]?){10,}|"
    r"病歴|診断|持病|通院|薬を|服薬|宗教|支持政党|性的指向|生年月日",
    re.IGNORECASE,
)


def contains_sensitive_memory_text(message: str) -> bool:
    """Conservative skip policy for automatic storage; this is not a DLP guarantee."""
    return _SENSITIVE.search(message) is not None


class OwnerMemorySignal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    request_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    recorded_at: AwareDatetime
    quote: str = Field(min_length=1, max_length=180)

    @field_validator("quote")
    @classmethod
    def exclude_sensitive(cls, quote: str) -> str:
        if contains_sensitive_memory_text(quote):
            raise ValueError("自動記憶の対象外の情報が含まれています。")
        return quote


class AutomaticMemoryEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    origin: Literal[
        "owner_statement", "owner_correction", "owner_state_change", "owner_decision", "owner_adaptation",
        "owner_hypothesis", "owner_edit_protected",
    ]
    signals: tuple[OwnerMemorySignal, ...] = Field(max_length=3)
    date_precision: Literal["day", "turn"] | None = None
    # Visual observations used locally do not inherit an external owner-text grant.
    decision_provenance: Literal[
        "consented_owner_text", "consented_shared_owner_text", "local_visual_grounded",
    ] | None = None

    @model_validator(mode="after")
    def protected_manual_edits_do_not_claim_evidence(self) -> AutomaticMemoryEvidence:
        if self.origin == "owner_edit_protected":
            if self.signals or self.decision_provenance != "local_visual_grounded":
                raise ValueError("A protected manual edit carries provenance, not automatic evidence.")
        elif not self.signals:
            raise ValueError("Automatic memory requires owner evidence.")
        return self
