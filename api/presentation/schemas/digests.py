"""Chapter digests and the glossary (issue #449)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from api.presentation.schemas.common import BaseSchema


class DigestTerm(BaseSchema):
    """A key term: `nodeId` is the section it points to (the one that defines it, else the one
    that first uses it); null = nowhere. `support` is the citation-support judge's verdict on
    the drafted definition against the chapter (`supported`, `partial`, `unchecked`); empty once
    a person wrote it."""

    term: str
    definition: str
    node_id: uuid.UUID | None = None
    support: str = ""


class DigestTermIn(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    term: str = Field(max_length=200)
    definition: str = Field(max_length=1200)
    node_id: uuid.UUID | None = None


class DigestChecks(BaseSchema):
    """What the engine drafted and kept: per kind (`summary`, `terms`) `drafted`, `kept` and a
    count per reason an item was dropped (`quote_not_found`, `unsupported`, `no_verdict`,
    `term_not_in_section`, `duplicate`, `unknown_section`)."""

    stats: dict[str, dict[str, int]] = Field(default_factory=dict)


class ChapterDigest(BaseSchema):
    """A chapter's summary and key terms. `origin`: `system` (a run's draft, unchanged) or
    `person`; `drafted`: a run drafted it at some point; `stale`: the chapter's text changed
    since it was drafted. `contentHash` is a save's or a restore's precondition."""

    node_id: uuid.UUID
    summary: str
    terms: list[DigestTerm]
    origin: Literal["system", "person"]
    drafted: bool
    stale: bool
    edited_by: str | None = None
    edited_at: datetime | None = None
    run_id: uuid.UUID | None = None
    checks: DigestChecks
    content_hash: str
    updated_at: datetime


class ChapterDigestList(BaseSchema):
    items: list[ChapterDigest]


class ChapterDigestUpdate(BaseSchema):
    """`expectedContentHash`: the `contentHash` the edit was based on, `""` for a chapter that had
    no digest. `editSession`: the editor instance; saves of one session within ten minutes are
    one version."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(max_length=6000)
    terms: list[DigestTermIn] = Field(max_length=40)
    expected_content_hash: str = Field(max_length=128)
    edit_session: str | None = Field(default=None, max_length=100)


class DigestRestore(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    expected_content_hash: str = Field(max_length=128)


class ChapterDigestVersion(BaseSchema):
    """One text the digest held: `run` (a run drafted it), `edit` (a person saved it) or
    `restore`; `origin` as on the digest."""

    id: uuid.UUID
    kind: Literal["run", "edit", "restore"]
    origin: Literal["system", "person"]
    summary: str
    terms: list[DigestTerm]
    author: str | None = None
    run_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class ChapterDigestVersions(BaseSchema):
    items: list[ChapterDigestVersion]


class GlossaryPointer(BaseSchema):
    node_id: uuid.UUID
    chapter_id: uuid.UUID


class GlossarySense(BaseSchema):
    definition: str
    sections: list[GlossaryPointer]
    chapter_ids: list[uuid.UUID]


class GlossaryEntry(BaseSchema):
    """A term of the book. More than one sense: chapters define it differently (`conflict`),
    shown as it is, never resolved."""

    term: str
    senses: list[GlossarySense]
    conflict: bool


class Glossary(BaseSchema):
    language: str
    entries: list[GlossaryEntry]


class DigestRunRequestIn(BaseSchema):
    """Request body of `POST /projects/{id}/digest-runs`: the chapter to summarise; null = every
    chapter with text."""

    model_config = ConfigDict(extra="forbid")

    node_id: uuid.UUID | None = None
