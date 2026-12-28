"""Chapter digests: a chapter's summary and key terms, and the book's glossary (issue #449).

**Where they live.** One live `chapter_digests` row per chapter (a top-level outline
node), not an outline node of its own: a chapter that is itself a section would stop
being one with a child; a node at a chapter's end would take the positional key the
engine gives a section it adds; and numbering, page budgets, the spec hash and every
walk over the outline would need an exception. The engine drafts them
(`engine/digest.py`, every item resting on a quote from the chapter and the
citation-support judge); this module stores what the authors make of them.

**Who wrote it.** `origin` is `system` while the text is a run's draft and `person`
once someone saved a change (or restored a person's version; a restore takes the
origin of the version it restores). Every write is a version (`run`, `edit`,
`restore`); the saves of one editing session update one version, as section history
does. A run never replaces a digest a person edited (its import skips it and says
so); a `digest` run the author started replaces it unless the digest changed while
the run ran - the replaced text stays in the history.

**What an export prints.** With the project's `chapter_digests` on, the authors'
current digests go to the run's `out/digests.json` before the engine assembles
(`write_digests_file`), and the statement of AI use counts those the system drafted
and how many of them people edited (`digest_facts`). The glossary is built from the
key terms with no model call (`engine.assemble.glossary`); a term two chapters define
differently is a conflict the app shows, never resolved here.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from api.application.book_search import book_language
from sqlalchemy.exc import IntegrityError

from api.core.errors import Conflict, NotFound, ValidationFailed
from api.domain.models import (
    ChapterDigest,
    ChapterDigestVersion,
    DigestOrigin,
    DigestVersionKind,
    OutlineNode,
    Project,
)
from api.domain.outline import assign_positions, outline_order
from api.domain.ports import OutlineRepository, ProjectRepository
from engine.assemble.glossary import build_glossary
from engine.digest import DIGESTS_FILE, basis_hash, load_digests, save_digests

SESSION_IDLE = timedelta(minutes=10)
SESSION_MAX = timedelta(hours=1)
MAX_TERMS = 40
MAX_SUMMARY_CHARS = 6000
MAX_TERM_CHARS = 200
MAX_DEFINITION_CHARS = 1200
# Entries the API writes into `digests.json`: the engine's own drafts carry no `source`.
AUTHORS_SOURCE = "authors"


class DigestRepository(Protocol):
    async def list(self, project_id: uuid.UUID) -> list[ChapterDigest]: ...

    async def get_by_node(self, node_id: uuid.UUID) -> ChapterDigest | None: ...

    async def get_by_node_for_update(self, node_id: uuid.UUID) -> ChapterDigest | None: ...

    async def add(self, digest: ChapterDigest) -> ChapterDigest: ...

    async def update(self, digest_id: uuid.UUID, values: dict[str, Any]) -> None: ...

    async def versions(self, digest_id: uuid.UUID) -> list[ChapterDigestVersion]: ...

    async def versions_of(self, digest_ids: Sequence[uuid.UUID]) -> list[ChapterDigestVersion]: ...

    async def add_version(self, version: ChapterDigestVersion) -> None: ...

    async def update_version(self, version_id: uuid.UUID, *, summary: str, terms: list[dict[str, Any]], at: datetime) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


# ------------------------------------------------------------------ helpers
def chapters_of(flat: Sequence[OutlineNode]) -> list[OutlineNode]:
    """The chapters (top-level nodes), positioned, in book order."""
    return [n for n in outline_order(flat) if n.parent_id is None]


def chapter_sections(chapter: OutlineNode, flat: Sequence[OutlineNode]) -> list[OutlineNode]:
    """The sections of a chapter that have Markdown text, in book order (the chapter itself
    when it is a section) - what the engine summarises (`BookRun._chapter`)."""
    ordered = outline_order(flat)
    parents = {n.parent_id for n in ordered if n.parent_id is not None}
    below: set[uuid.UUID] = {chapter.id}
    out: list[OutlineNode] = []
    for node in ordered:
        if node.id != chapter.id and node.parent_id not in below:
            continue
        below.add(node.id)
        if node.id not in parents and (node.content_markdown or "").strip():
            out.append(node)
    return out


def chapter_basis(chapter: OutlineNode, flat: Sequence[OutlineNode]) -> str:
    return basis_hash(n.content_markdown for n in chapter_sections(chapter, flat))


def digest_hash(summary: str, terms: Sequence[dict[str, Any]]) -> str:
    """What a save's precondition compares: the summary and the terms as stored."""
    data = json.dumps(
        [summary, [[t.get("term"), t.get("definition"), t.get("nodeId")] for t in terms]],
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def digest_protected(digest: ChapterDigest) -> bool:
    """A person wrote it, or touched it (an edit or a restore): a run never redrafts it unless
    someone asks for that chapter's digest."""
    return digest.origin == DigestOrigin.PERSON or digest.edited_at is not None


def _clean_terms(
    terms: Sequence[dict[str, Any]], allowed: set[str], existing: Sequence[dict[str, Any]] = ()
) -> list[dict[str, Any]]:
    """The terms of a save. A term may point to the chapter or one of its sections - or keep the
    pointer it already had (its section may have lost its text since). A term whose wording and
    pointer are unchanged keeps the judge's verdict on it."""
    if len(terms) > MAX_TERMS:
        raise ValidationFailed(f"at most {MAX_TERMS} key terms per chapter")
    before = {
        (" ".join(str(t.get("term") or "").split()), " ".join(str(t.get("definition") or "").split()), t.get("nodeId")): t
        for t in existing
    }
    pointers = {" ".join(str(t.get("term") or "").split()).casefold(): t.get("nodeId") for t in existing}
    out = []
    for term in terms:
        name = " ".join(str(term.get("term") or "").split())
        definition = " ".join(str(term.get("definition") or "").split())
        if not name and not definition:
            continue
        if not name or not definition:
            raise ValidationFailed("a key term needs both the term and its definition")
        if len(name) > MAX_TERM_CHARS or len(definition) > MAX_DEFINITION_CHARS:
            raise ValidationFailed("a key term or its definition is too long")
        node_id = term.get("nodeId")
        node_id = str(node_id) if node_id else None
        if node_id is not None and node_id not in allowed and pointers.get(name.casefold()) != node_id:
            raise ValidationFailed("a key term may only point to a section of its chapter")
        kept = before.get((name, definition, node_id))
        out.append({"term": name, "definition": definition, "nodeId": node_id,
                    **({"support": kept["support"]} if kept and kept.get("support") else {})})
    return out


@dataclass(frozen=True)
class DigestView:
    """A digest as the app shows it: `stale` when the chapter's text changed since it was
    drafted, `drafted` when a run drafted it (any time in its history)."""

    digest: ChapterDigest
    chapter: OutlineNode
    stale: bool
    drafted: bool

    @property
    def content_hash(self) -> str:
        return digest_hash(self.digest.summary, self.digest.terms)


@dataclass(frozen=True)
class GlossarySense:
    definition: str
    # (section node id, chapter node id) of each pointer, in book order.
    sections: list[tuple[str, str]]
    chapters: list[str]


@dataclass(frozen=True)
class GlossaryItem:
    term: str
    senses: list[GlossarySense]

    @property
    def conflict(self) -> bool:
        return len(self.senses) > 1


class DigestService:
    def __init__(self, digests: DigestRepository, outline: OutlineRepository, projects: ProjectRepository) -> None:
        self._digests = digests
        self._outline = outline
        self._projects = projects

    async def _project(self, project_id: uuid.UUID) -> Project:
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        return project

    async def _chapter(self, project_id: uuid.UUID, node_id: uuid.UUID) -> tuple[OutlineNode, list[OutlineNode]]:
        flat = assign_positions(await self._outline.list(project_id))
        node = next((n for n in flat if n.id == node_id), None)
        if node is None:
            raise NotFound(f"outline node {node_id} does not exist")
        if node.parent_id is not None:
            raise Conflict("only a chapter has a summary and key terms", code="not_a_chapter")
        return node, flat

    async def _views(self, digests: list[ChapterDigest], flat: list[OutlineNode]) -> list[DigestView]:
        chapters = {c.id: c for c in chapters_of(flat)}
        drafted = {v.digest_id for v in await self._digests.versions_of([d.id for d in digests]) if v.kind == DigestVersionKind.RUN}
        views = [
            DigestView(d, chapters[d.node_id], stale=bool(d.basis) and d.basis != chapter_basis(chapters[d.node_id], flat),
                       drafted=d.id in drafted)
            for d in digests if d.node_id in chapters
        ]
        order = {c: i for i, c in enumerate(chapters)}
        return sorted(views, key=lambda v: order[v.chapter.id])

    async def list(self, project_id: uuid.UUID) -> list[DigestView]:
        """Every chapter's digest, in book order (chapters without one are left out)."""
        await self._project(project_id)
        flat = assign_positions(await self._outline.list(project_id))
        return await self._views(await self._digests.list(project_id), flat)

    async def _view(self, digest: ChapterDigest, flat: list[OutlineNode]) -> DigestView:
        return (await self._views([digest], flat))[0]

    async def save(
        self,
        project_id: uuid.UUID,
        node_id: uuid.UUID,
        *,
        summary: str,
        terms: Sequence[dict[str, Any]],
        expected_hash: str,
        edit_session: str | None,
        author_id: uuid.UUID | None,
    ) -> DigestView:
        """A person's text for the chapter's digest. `expected_hash` is the `contentHash` it was
        based on ("" for a chapter that had none); anything else than the stored one is 409
        `content_conflict` - someone else, or a run, changed it meanwhile. A chapter without a
        digest gets one. The text is now of the chapter as it stands (`basis`)."""
        await self._project(project_id)
        chapter, flat = await self._chapter(project_id, node_id)
        summary = (summary or "").strip()
        if len(summary) > MAX_SUMMARY_CHARS:
            raise ValidationFailed("the summary is too long")
        allowed = {str(n.id) for n in chapter_sections(chapter, flat)} | {str(chapter.id)}
        existing = await self._digests.get_by_node_for_update(chapter.id)
        current = digest_hash(existing.summary, existing.terms) if existing is not None else ""
        if expected_hash != current:
            await self._digests.rollback()
            raise Conflict(
                "the summary or key terms changed since you loaded them; reload them before saving",
                code="content_conflict",
                extensions={"currentContentHash": current},
            )
        cleaned = _clean_terms(terms, allowed, existing.terms if existing is not None else ())
        now = datetime.now(timezone.utc)
        basis = chapter_basis(chapter, flat)
        if existing is not None:
            if digest_hash(summary, cleaned) == current:
                await self._digests.rollback()
                return await self._view(existing, flat)
            await self._digests.update(existing.id, {
                "summary": summary, "terms": cleaned, "origin": DigestOrigin.PERSON, "edited_by": author_id,
                "edited_at": now, "basis": basis, "updated_at": now,
            })
            digest = replace(existing, summary=summary, terms=cleaned, origin=DigestOrigin.PERSON,
                             edited_by=author_id, edited_at=now, updated_at=now)
        else:
            digest = ChapterDigest(
                id=uuid.uuid4(), project_id=project_id, node_id=chapter.id, summary=summary, terms=cleaned,
                origin=DigestOrigin.PERSON, edited_by=author_id, edited_at=now, basis=basis, checks={}, run_id=None,
                created_at=now, updated_at=now,
            )
            try:
                await self._digests.add(digest)
            except IntegrityError:
                # Another save, or a run's import, created it first.
                await self._digests.rollback()
                raise Conflict(
                    "the summary or key terms changed since you loaded them; reload them before saving",
                    code="content_conflict",
                ) from None
        await self._record_edit(replace(digest, basis=basis), author_id, edit_session, now)
        await self._digests.commit()
        saved = await self._digests.get_by_node(chapter.id)
        assert saved is not None
        return await self._view(saved, flat)

    async def _record_edit(self, digest: ChapterDigest, author_id: uuid.UUID | None, session: str | None, now: datetime) -> None:
        versions = await self._digests.versions(digest.id)
        latest = versions[0] if versions else None
        if (
            latest is not None and session and latest.kind == DigestVersionKind.EDIT and latest.author_id == author_id
            and latest.edit_session == session and now - latest.updated_at < SESSION_IDLE
            and now - latest.created_at < SESSION_MAX
        ):
            await self._digests.update_version(latest.id, summary=digest.summary, terms=digest.terms, at=now)
            return
        await self._digests.add_version(ChapterDigestVersion(
            id=uuid.uuid4(), digest_id=digest.id, project_id=digest.project_id, kind=DigestVersionKind.EDIT,
            origin=DigestOrigin.PERSON, summary=digest.summary, terms=digest.terms, author_id=author_id, run_id=None,
            edit_session=session, created_at=now, updated_at=now, basis=digest.basis,
        ))

    async def history(self, project_id: uuid.UUID, node_id: uuid.UUID) -> list[ChapterDigestVersion]:
        """The chapter digest's texts, newest first ([] for a chapter without one)."""
        await self._project(project_id)
        chapter, _flat = await self._chapter(project_id, node_id)
        digest = await self._digests.get_by_node(chapter.id)
        return await self._digests.versions(digest.id) if digest is not None else []

    async def restore(
        self, project_id: uuid.UUID, node_id: uuid.UUID, version_id: uuid.UUID, *, expected_hash: str | None,
        author_id: uuid.UUID | None,
    ) -> DigestView:
        """Make an earlier text the digest's again, with that text's origin; recorded as a
        `restore` version, nothing removed. The same precondition as a save."""
        await self._project(project_id)
        chapter, flat = await self._chapter(project_id, node_id)
        digest = await self._digests.get_by_node_for_update(chapter.id)
        version = next((v for v in (await self._digests.versions(digest.id) if digest else []) if v.id == version_id), None)
        if digest is None or version is None:
            await self._digests.rollback()
            raise NotFound(f"version {version_id} of the summary of outline node {node_id} does not exist")
        current = digest_hash(digest.summary, digest.terms)
        if expected_hash != current:
            await self._digests.rollback()
            raise Conflict(
                "the summary or key terms changed since you loaded them; reload them before restoring",
                code="content_conflict",
                extensions={"currentContentHash": current},
            )
        if digest_hash(version.summary, version.terms) == current and version.origin == digest.origin:
            await self._digests.rollback()
            return await self._view(digest, flat)
        now = datetime.now(timezone.utc)
        # The text and its origin are the version's (a run's draft restored is the system's text
        # again, for the statement of AI use); a person touched it, so no run replaces it unasked.
        values: dict[str, Any] = {
            "summary": version.summary, "terms": version.terms, "origin": version.origin,
            "edited_by": author_id, "edited_at": now, "updated_at": now,
        }
        if version.basis:
            # What that text was written against (a run's draft also its checks and run).
            values |= {"basis": version.basis, "checks": version.checks, "run_id": version.run_id}
        await self._digests.update(digest.id, values)
        await self._digests.add_version(ChapterDigestVersion(
            id=uuid.uuid4(), digest_id=digest.id, project_id=project_id, kind=DigestVersionKind.RESTORE,
            origin=version.origin, summary=version.summary, terms=version.terms, author_id=author_id,
            run_id=version.run_id, edit_session=None, created_at=now, updated_at=now,
            basis=version.basis, checks=version.checks,
        ))
        await self._digests.commit()
        saved = await self._digests.get_by_node(chapter.id)
        assert saved is not None
        return await self._view(saved, flat)

    async def glossary(self, project_id: uuid.UUID) -> tuple[str, list[GlossaryItem]]:
        """The book's glossary from every chapter's key terms (book language, its collation)."""
        project = await self._project(project_id)
        nodes = await self._outline.list(project_id)
        language = book_language(project, nodes)
        views = await self._views(await self._digests.list(project_id), assign_positions(nodes))
        chapter_of: dict[str, str] = {}
        rows = []
        for view in views:
            chapter = str(view.chapter.id)
            terms = []
            for term in view.digest.terms:
                section = str(term.get("nodeId") or "")
                if section:
                    chapter_of.setdefault(section, chapter)
                terms.append({"term": term.get("term"), "definition": term.get("definition"), "section": section})
            rows.append((chapter, terms))
        items = [
            GlossaryItem(entry.term, [
                GlossarySense(s.definition, [(sec, chapter_of.get(sec, s.chapters[0])) for sec in s.sections], list(s.chapters))
                for s in entry.senses
            ])
            for entry in build_glossary(rows, language=language)
        ]
        return language, items


# ------------------------------------------------------------- runs and exports
def write_digests_file(out_dir: Path, flat: Sequence[OutlineNode], digests: Sequence[ChapterDigest], *, language: str) -> Path:
    """The authors' current digests as `out/digests.json` (by chapter cli key, pointers as
    section cli keys), for an export to print and a drafting run to keep definitions by."""
    positioned = {n.id: n for n in assign_positions(flat)}
    chapters: dict[str, dict[str, Any]] = {}
    for digest in digests:
        chapter = positioned.get(digest.node_id)
        if chapter is None or chapter.parent_id is not None or not chapter.cli_key:
            continue
        terms = []
        for term in digest.terms:
            node = positioned.get(uuid.UUID(str(term["nodeId"]))) if term.get("nodeId") else None
            terms.append({"term": term.get("term"), "definition": term.get("definition"),
                          "section": node.cli_key if node is not None and node.cli_key else ""})
        chapters[chapter.cli_key] = {
            "source": AUTHORS_SOURCE,
            # A person wrote or touched it: the engine never redrafts it (`BookRun._digest_tasks`).
            "edited": digest_protected(digest),
            "title": chapter.title,
            "summary": [{"text": digest.summary}] if digest.summary.strip() else [],
            "terms": terms,
        }
    out_dir.mkdir(parents=True, exist_ok=True)
    return save_digests(out_dir, chapters, language=language, source=AUTHORS_SOURCE)


@dataclass(frozen=True)
class DigestImport:
    written: list[str]
    kept_edited: list[str]
    changed_meanwhile: list[str]
    stale_text: list[str]
    replaced_edited: list[str]


async def import_digests(
    project_id: uuid.UUID,
    out_dir: Path,
    outline: OutlineRepository,
    digests: DigestRepository,
    *,
    run_id: uuid.UUID | None,
    author_id: uuid.UUID | None,
    requested: dict[str, str] | None = None,
    replace_edited: bool = False,
) -> DigestImport:
    """The digests a run drafted (`out/digests.json` entries the API did not write) into the
    chapters they belong to now, one chapter at a time (each its own transaction, its row
    locked while it is checked and written).

    - A draft of a text that is not the chapter's text now is not written (`stale_text`).
    - A run's draft never replaces a digest a person wrote or touched (`kept_edited`), unless
      `replace_edited` (a `digest` run someone started for that one chapter: `replaced_edited`).
    - With `requested` (a `digest` run: chapter cli key -> the digest's hash when the run was
      queued, "" for none) only those chapters are written, and one whose digest changed since is
      left alone (`changed_meanwhile`)."""
    drafted = {k: v for k, v in load_digests(out_dir).items() if v.get("source") != AUTHORS_SOURCE}
    flat = assign_positions(await outline.list(project_id))
    by_key = {n.cli_key: n for n in flat if n.cli_key}
    result = DigestImport([], [], [], [], [])
    for key, entry in drafted.items():
        chapter = by_key.get(key)
        if chapter is None or chapter.parent_id is not None or (requested is not None and key not in requested):
            continue
        if str(entry.get("basis") or "") != chapter_basis(chapter, flat):
            result.stale_text.append(key)
            continue
        existing = await digests.get_by_node_for_update(chapter.id)
        replaced = False
        if requested is not None:
            current = digest_hash(existing.summary, existing.terms) if existing is not None else ""
            if current != requested[key]:
                await digests.rollback()
                result.changed_meanwhile.append(key)
                continue
        if existing is not None and digest_protected(existing):
            if not replace_edited:
                await digests.rollback()
                result.kept_edited.append(key)
                continue
            replaced = True
        summary = " ".join(" ".join(str(s.get("text") or "").split()) for s in entry.get("summary") or []).strip()
        terms = []
        for term in entry.get("terms") or []:
            node = by_key.get(str(term.get("section") or ""))
            terms.append({
                "term": str(term.get("term") or ""), "definition": str(term.get("definition") or ""),
                "nodeId": str(node.id) if node is not None else None, "support": str(term.get("support") or ""),
            })
        checks = {"stats": entry.get("stats") or {}, "dropped": entry.get("dropped") or []}
        basis = str(entry.get("basis") or "")
        now = datetime.now(timezone.utc)
        try:
            if existing is None:
                digest = await digests.add(ChapterDigest(
                    id=uuid.uuid4(), project_id=project_id, node_id=chapter.id, summary=summary, terms=terms,
                    origin=DigestOrigin.SYSTEM, edited_by=None, edited_at=None, basis=basis, checks=checks,
                    run_id=run_id, created_at=now, updated_at=now,
                ))
            else:
                await digests.update(existing.id, {
                    "summary": summary, "terms": terms, "origin": DigestOrigin.SYSTEM, "edited_by": None,
                    "edited_at": None, "basis": basis, "checks": checks, "run_id": run_id, "updated_at": now,
                })
                digest = existing
            await digests.add_version(ChapterDigestVersion(
                id=uuid.uuid4(), digest_id=digest.id, project_id=project_id, kind=DigestVersionKind.RUN,
                origin=DigestOrigin.SYSTEM, summary=summary, terms=terms, author_id=author_id, run_id=run_id,
                edit_session=None, created_at=now, updated_at=now, basis=basis, checks=checks,
            ))
            await digests.commit()
        except IntegrityError:
            # A person created the chapter's digest while it was checked: theirs stays.
            await digests.rollback()
            result.changed_meanwhile.append(key)
            continue
        (result.replaced_edited if replaced else result.written).append(key)
    return result


async def stale_protected(digests: DigestRepository, outline: OutlineRepository, project_id: uuid.UUID) -> list[str]:
    """Chapters whose digest a person wrote or touched and whose text changed since: a run prints
    them as they are (it never redrafts them), so it says so."""
    flat = assign_positions(await outline.list(project_id))
    chapters = {c.id: c for c in chapters_of(flat)}
    return [
        chapters[d.node_id].cli_key or "" for d in await digests.list(project_id)
        if d.node_id in chapters and digest_protected(d) and d.basis and d.basis != chapter_basis(chapters[d.node_id], flat)
    ]


async def digest_facts(digests: DigestRepository, project_id: uuid.UUID, flat: Sequence[OutlineNode]) -> tuple[int, int]:
    """For the statement of AI use: of the digests an export prints, how many the system
    drafted (a run's version in their history) and how many of those people edited (their
    text as it stands is a person's)."""
    chapters = {c.id for c in chapters_of(flat)}
    live = [
        d for d in await digests.list(project_id)
        if d.node_id in chapters and (d.summary.strip() or any(t.get("term") for t in d.terms))
    ]
    drafted = {v.digest_id for v in await digests.versions_of([d.id for d in live]) if v.kind == DigestVersionKind.RUN}
    counted = [d for d in live if d.id in drafted]
    return len(counted), sum(1 for d in counted if d.origin == DigestOrigin.PERSON)


def language_of(project: Project, flat: Sequence[OutlineNode]) -> str:
    return book_language(project, list(flat))


__all__ = [
    "DIGESTS_FILE", "DigestImport", "DigestService", "DigestView", "GlossaryItem", "chapter_sections",
    "digest_facts", "digest_hash", "digest_protected", "import_digests", "write_digests_file",
]
