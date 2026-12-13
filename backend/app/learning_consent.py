"""Local, revocable grants for distinct outbound data purposes."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from hashlib import sha256
from ipaddress import ip_address
from threading import RLock
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.config import Settings
from app.personal_openai import OPENAI_API_URL

LearningPurpose = Literal["memory", "adaptation", "shared_experience_dialogue"]
LearningConsentRevision = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]

_PURPOSES: tuple[LearningPurpose, ...] = ("memory", "adaptation", "shared_experience_dialogue")
# Bump the relevant policy on any material change to transmitted data or purpose.
_DATA_POLICY = {
    "memory": "owner-turns-memory-comparison-and-bounded-hypothesis-witnesses-v3",
    "adaptation": "owner-feedback-and-delivered-behavior-evidence-v1",
    "shared_experience_dialogue": "saved-visual-decision-snippet-for-foreground-openai-only-v1",
}
_CREATE_CONSENT = """
CREATE TABLE IF NOT EXISTS outbound_learning_consent (
    purpose TEXT PRIMARY KEY CHECK (purpose IN ('memory', 'adaptation', 'shared_experience_dialogue')),
    scope TEXT,
    allowed INTEGER NOT NULL CHECK (allowed IN (0, 1)),
    revision TEXT NOT NULL
)
"""


class LearningConsent(BaseModel):
    allowed: bool
    available: bool
    revision: LearningConsentRevision


class LearningConsents(BaseModel):
    memory: LearningConsent
    adaptation: LearningConsent
    shared_experience_dialogue: LearningConsent


class LearningConsentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: LearningPurpose
    allowed: StrictBool
    expected_revision: LearningConsentRevision


class LearningConsentConflict(Exception):
    """The presented grant or destination is no longer current."""


class LearningConsentUnavailable(Exception):
    """The requested outbound processor is not available."""


def learning_scope(settings: Settings, purpose: LearningPurpose, models: Sequence[str]) -> str:
    """Pin a purpose, permitted data and destination; do not hash/store the API key."""
    fields = (_DATA_POLICY[purpose], OPENAI_API_URL,
              settings.openai_organization_id, settings.openai_project_id, tuple(models))
    return sha256(json.dumps(fields, separators=(",", ":")).encode("utf-8")).hexdigest()


def _local_origin(value: str) -> tuple[str, int] | None:
    try:
        origin = urlsplit(value)
        if (origin.scheme != "http" or origin.hostname not in {"localhost", "127.0.0.1", "::1"}
                or origin.username or origin.password or origin.path or origin.query or origin.fragment):
            return None
        return origin.hostname, origin.port or 80
    except ValueError:
        return None


def is_learning_consent_web(request: Request) -> bool:
    if getattr(request.state, "core_client", None) == "desktop":
        return False
    try:
        loopback = request.client is not None and ip_address(request.client.host).is_loopback
    except ValueError:
        loopback = False
    host = _local_origin(f"http://{request.headers.get('host', '')}")
    origin = request.headers.get("origin")
    return bool(
        loopback and host is not None and (origin is None or _local_origin(origin) == host)
        and request.headers.get("sec-fetch-site") not in {"cross-site", "same-site"}
    )


def require_learning_consent_web(request: Request) -> None:
    """Only the local Web owner may read or change the standing grants."""
    if getattr(request.state, "core_client", None) == "desktop":
        raise HTTPException(403, detail="core_route_not_allowed")
    if not is_learning_consent_web(request):
        raise HTTPException(403, detail="loopback_origin_required")


class LearningConsentStore:
    """Grant versions survive server reloads; revoked versions never authorize again."""

    def __init__(self, database_path: str, scopes: Mapping[LearningPurpose, str | None]) -> None:
        # A separate connection to the same memory file keeps SQLite mutations
        # atomic without making this owner-level policy part of memory deletion.
        # Tests that use :memory: intentionally get a private grant store per app.
        self._scopes = {purpose: scopes.get(purpose) for purpose in _PURPOSES}
        self._lock = RLock()
        self._connection = sqlite3.connect(database_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            schema = self._connection.execute(
                "SELECT sql FROM sqlite_schema WHERE type='table' AND name='outbound_learning_consent'"
            ).fetchone()
            if schema is not None and "'shared_experience_dialogue'" not in schema["sql"]:
                # Widen only the checked purpose list. Preserve existing choices and
                # versions; the new purpose gets its own default-off row below.
                self._connection.execute(
                    "ALTER TABLE outbound_learning_consent RENAME TO outbound_learning_consent_old"
                )
                self._connection.execute(_CREATE_CONSENT)
                self._connection.execute(
                    "INSERT INTO outbound_learning_consent SELECT purpose, scope, allowed, revision "
                    "FROM outbound_learning_consent_old"
                )
                self._connection.execute("DROP TABLE outbound_learning_consent_old")
            else:
                self._connection.execute(_CREATE_CONSENT)
            for purpose in _PURPOSES:
                scope = self._scopes[purpose]
                row = self._row(purpose)
                if row is None:
                    self._connection.execute(
                        "INSERT INTO outbound_learning_consent VALUES (?, ?, 0, ?)",
                        (purpose, scope, uuid4().hex),
                    )
                elif row["scope"] != scope:
                    # Invalidate on change, rather than merely hiding the grant;
                    # switching back later must not resurrect old authority.
                    self._connection.execute(
                        "UPDATE outbound_learning_consent SET scope=?, allowed=0, revision=? WHERE purpose=?",
                        (scope, uuid4().hex, purpose),
                    )

    def _row(self, purpose: LearningPurpose) -> sqlite3.Row | None:
        return self._connection.execute(
            "SELECT scope, allowed, revision FROM outbound_learning_consent WHERE purpose=?", (purpose,),
        ).fetchone()

    def read(self) -> LearningConsents:
        with self._lock:
            return self._read_locked()

    def _read_locked(self) -> LearningConsents:
        rows = {row["purpose"]: row for row in self._connection.execute(
            "SELECT purpose, scope, allowed, revision FROM outbound_learning_consent"
        )}
        def view(purpose: LearningPurpose) -> LearningConsent:
            row = rows[purpose]
            available = self._scopes[purpose] is not None and self._scopes[purpose] == row["scope"]
            return LearningConsent(available=available, allowed=available and bool(row["allowed"]),
                                   revision=row["revision"])
        return LearningConsents(
            memory=view("memory"), adaptation=view("adaptation"), shared_experience_dialogue=view(
                "shared_experience_dialogue",
            ),
        )

    def update(self, change: LearningConsentUpdate) -> tuple[LearningConsents, bool]:
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._row(change.purpose)
            if (row is None or row["revision"] != change.expected_revision
                    or row["scope"] != self._scopes[change.purpose]):
                raise LearningConsentConflict
            if change.allowed and self._scopes[change.purpose] is None:
                raise LearningConsentUnavailable
            changed = bool(row["allowed"]) != change.allowed
            if changed:
                self._connection.execute(
                    "UPDATE outbound_learning_consent SET allowed=?, revision=? WHERE purpose=?",
                    (int(change.allowed), uuid4().hex, change.purpose),
                )
            return self._read_locked(), changed

    def authorize(self, purpose: LearningPurpose, revision: str | None) -> bool:
        if revision is None or self._scopes[purpose] is None:
            return False
        with self._lock:
            try:
                row = self._row(purpose)
            except sqlite3.Error:
                return False
            return bool(row is not None and row["allowed"] and row["revision"] == revision
                        and row["scope"] == self._scopes[purpose])

    def active_revision(self, purpose: LearningPurpose) -> str | None:
        if self._scopes[purpose] is None:
            return None
        with self._lock:
            try:
                row = self._row(purpose)
            except sqlite3.Error:
                return None
            return row["revision"] if (
                row is not None and row["allowed"] and row["scope"] == self._scopes[purpose]
            ) else None

    def close(self) -> None:
        with self._lock:
            self._connection.close()
