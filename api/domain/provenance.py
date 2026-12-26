"""Rows a project's record of how its text came to be is built from (issue #384); see
`api.application.provenance`."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from api.domain.models import VersionKind


@dataclass(frozen=True)
class VersionRow:
    node_id: uuid.UUID
    kind: VersionKind
    author_id: uuid.UUID | None
    author_name: str | None
    run_id: uuid.UUID | None
    suggestion_id: uuid.UUID | None
    created_at: datetime


@dataclass(frozen=True)
class ReviewRow:
    node_id: uuid.UUID
    run_id: uuid.UUID | None
    rounds: int
    kept: int
    at: datetime


@dataclass(frozen=True)
class RunRow:
    id: uuid.UUID
    model: str | None
    web: bool
    started_by_name: str | None
    at: datetime


@dataclass(frozen=True)
class SuggestionRow:
    id: uuid.UUID
    requested_by_name: str | None
    model: str | None


@dataclass(frozen=True)
class CommentRow:
    node_id: uuid.UUID
    author_name: str
