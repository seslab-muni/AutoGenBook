"""A project's record of how its text came to be (issue #384, D2b), built from what is stored
already - section history (#368), the runs and review rounds behind it, accepted copilot
suggestions, comments - and nothing else: no new tracking of people.

Per section: whether the system drafted it (a run's version in its history, or a review a run
imported), from which sources that draft cites, by which run (who started it, with which model)
and how many review rounds revised it; who changed it since (saves, restores, accepted
suggestions - who accepted and who asked); who commented. A section whose only history is the
text it had before the record began (`earlier`) is `unknown`: nothing says how it came to be.

Per book: the same summed (`AiUse`, the facts the export's statement is written from,
`engine.assemble.ai_statement`) and the people and models named.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal, Protocol

from api.application.book_search import book_language
from api.application.sources import SourceService
from api.core.errors import NotFound
from api.domain.models import DigestOrigin, DigestVersionKind, OutlineNode, Source, VersionKind
from api.domain.outline import assign_positions, outline_order
from api.domain.ports import OutlineRepository, ProjectRepository
from api.domain.provenance import CommentRow, ReviewRow, RunRow, SuggestionRow, VersionRow
from api.infrastructure.cli.book_command import kb_source_id
from engine.assemble.ai_statement import AiUse, statement_markdown
from engine.assemble.citations import cited_keys
from engine.retrieval.ids import kb_source_of

if TYPE_CHECKING:
    from api.application.digests import DigestRepository

Origin = Literal["system", "assistant", "people", "unknown"]
_HUMAN = (VersionKind.EDIT, VersionKind.RESTORE, VersionKind.SUGGESTION)
_TYPED = (VersionKind.EDIT, VersionKind.RESTORE)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class ProvenanceRepository(Protocol):
    async def versions(self, project_id: uuid.UUID, node_id: uuid.UUID | None = None) -> list[VersionRow]: ...

    async def latest_run_texts(self, project_id: uuid.UUID, node_id: uuid.UUID | None = None) -> dict[uuid.UUID, str]: ...

    async def reviews(self, project_id: uuid.UUID, node_id: uuid.UUID | None = None) -> list[ReviewRow]: ...

    async def runs(self, run_ids: set[uuid.UUID]) -> dict[uuid.UUID, RunRow]: ...

    async def suggestions(self, suggestion_ids: set[uuid.UUID]) -> dict[uuid.UUID, SuggestionRow]: ...

    async def generation_runs(self, project_id: uuid.UUID) -> int: ...

    async def commenters(self, project_id: uuid.UUID, node_id: uuid.UUID | None = None) -> list[CommentRow]: ...


@dataclass(frozen=True)
class Draft:
    run_id: uuid.UUID | None
    at: datetime | None
    started_by: str | None
    model: str | None
    review_rounds: int
    revised_rounds: int
    sources: list[str]


@dataclass(frozen=True)
class AcceptedSuggestion:
    accepted_by: str | None
    requested_by: str | None
    model: str | None
    at: datetime


@dataclass
class SectionRecord:
    node_id: uuid.UUID
    number: str
    title: str
    origin: Origin
    drafts: list[Draft] = field(default_factory=list)
    changed_after_draft: bool = False
    editors: list[str] = field(default_factory=list)
    suggestions: list[AcceptedSuggestion] = field(default_factory=list)
    commenters: list[str] = field(default_factory=list)

    @property
    def revised(self) -> bool:
        return bool(self.drafts) and self.drafts[-1].revised_rounds > 0


@dataclass
class BookRecord:
    sections: list[SectionRecord]
    facts: AiUse
    web: bool = False
    digests: list["DigestRecord"] = field(default_factory=list)


@dataclass
class DigestRecord:
    """How a chapter's summary and key terms came to be (issue #449): drafted by the system
    (the runs that drafted it), and the people who changed it since the newest draft.
    `origin`: `system` while its text is a run's draft, `people` once a person's."""

    node_id: uuid.UUID
    number: str
    title: str
    origin: Literal["system", "people"]
    drafts: list[Draft] = field(default_factory=list)
    editors: list[str] = field(default_factory=list)


async def digest_records(
    repo: ProvenanceRepository, digests: "DigestRepository", project_id: uuid.UUID, nodes: list[OutlineNode]
) -> list[DigestRecord]:
    """Every chapter digest with text, in book order."""
    from api.application.digests import chapters_of  # noqa: PLC0415 - digests imports provenance's neighbours

    chapters = {c.id: c for c in chapters_of([n for n in nodes if n.deleted_at is None])}
    live = [
        d for d in await digests.list(project_id)
        if d.node_id in chapters and (d.summary.strip() or any(t.get("term") for t in d.terms))
    ]
    versions = await digests.versions_of([d.id for d in live])
    runs = await repo.runs({v.run_id for v in versions if v.kind == DigestVersionKind.RUN and v.run_id is not None})
    out = []
    for digest in live:
        own = [v for v in versions if v.digest_id == digest.id]
        drafts = [v for v in own if v.kind == DigestVersionKind.RUN]
        last_draft = drafts[-1].created_at if drafts else None
        chapter = chapters[digest.node_id]
        out.append(DigestRecord(
            node_id=digest.node_id, number=chapter.section_number, title=chapter.title,
            origin="people" if digest.origin == DigestOrigin.PERSON else "system",
            drafts=[
                Draft(run_id=v.run_id, at=v.created_at, started_by=(runs[v.run_id].started_by_name if v.run_id in runs else v.author_name),
                      model=runs[v.run_id].model if v.run_id in runs else None, review_rounds=0, revised_rounds=0, sources=[])
                for v in drafts
            ],
            editors=_unique(
                v.author_name for v in own
                if v.kind != DigestVersionKind.RUN and v.origin == DigestOrigin.PERSON and (last_draft is None or v.created_at >= last_draft)
            ),
        ))
    order = {c: i for i, c in enumerate(chapters)}
    return sorted(out, key=lambda r: order[r.node_id])


def _unique(names: Iterable[str | None]) -> list[str]:
    seen: list[str] = []
    for name in names:
        if name and name not in seen:
            seen.append(name)
    return seen


def _cited_sources(text: str, names_by_kb_id: dict[str, str]) -> list[str]:
    names: list[str] = []
    for key in cited_keys(text):
        kb = kb_source_of(key)
        name = names_by_kb_id.get(kb or "")
        if name and name not in names:
            names.append(name)
    return names


def printed_sections(nodes: list[OutlineNode]) -> list[OutlineNode]:
    """The sections an export prints, in outline order: live leaves with text (Markdown, or
    the LaTeX of a legacy section)."""
    live = outline_order([n for n in nodes if n.deleted_at is None])
    parents = {n.parent_id for n in live if n.parent_id is not None}
    return [
        n for n in live
        if n.id not in parents and ((n.content_markdown or "").strip() or (n.content_latex or "").strip())
    ]


async def build_record(
    repo: ProvenanceRepository,
    project_id: uuid.UUID,
    nodes: list[OutlineNode],
    sources: list[tuple[Source, str]],
    *,
    only: uuid.UUID | None = None,
) -> BookRecord:
    """The record of every section an export prints, in outline order (`only`: one section's,
    read for that section alone). `sources`: each live source and its file name (citations name
    sources by their KB id)."""
    versions = await repo.versions(project_id, only)
    reviews = await repo.reviews(project_id, only)
    run_texts = await repo.latest_run_texts(project_id, only)
    comments = await repo.commenters(project_id, only)
    run_ids = {v.run_id for v in versions if v.run_id} | {r.run_id for r in reviews if r.run_id}
    runs = await repo.runs(run_ids)
    suggestions = await repo.suggestions({v.suggestion_id for v in versions if v.suggestion_id})
    names_by_kb_id = {kb_source_id(source.id, name): name for source, name in sources}

    by_node: dict[uuid.UUID, list[VersionRow]] = {}
    for version in versions:
        by_node.setdefault(version.node_id, []).append(version)
    reviews_by_node: dict[uuid.UUID, list[ReviewRow]] = {}
    for review in reviews:
        reviews_by_node.setdefault(review.node_id, []).append(review)
    commenters_by_node: dict[uuid.UUID, list[str]] = {}
    for comment in comments:
        commenters_by_node.setdefault(comment.node_id, []).append(comment.author_name)

    records: list[SectionRecord] = []
    for node in printed_sections(nodes):
        if only is not None and node.id != only:
            continue
        history = by_node.get(node.id, [])
        node_reviews = sorted(reviews_by_node.get(node.id, []), key=lambda r: r.at)
        run_versions = [v for v in history if v.kind == VersionKind.RUN]
        drafts: list[Draft] = []
        draft_runs = [r for r in dict.fromkeys([*(v.run_id for v in run_versions), *(r.run_id for r in node_reviews)])]
        for run_id in draft_runs:
            run = runs.get(run_id) if run_id is not None else None
            rounds = [r for r in node_reviews if r.run_id == run_id]
            drafts.append(
                Draft(
                    run_id=run_id,
                    at=run.at if run else (rounds[-1].at if rounds else None),
                    started_by=run.started_by_name if run else None,
                    model=run.model if run else None,
                    review_rounds=sum(r.rounds for r in rounds),
                    revised_rounds=sum(r.kept for r in rounds),
                    sources=[],
                )
            )
        drafts.sort(key=lambda d: d.at or _EPOCH)
        if drafts and node.id in run_texts:
            drafts[-1] = replace(drafts[-1], sources=_cited_sources(run_texts[node.id], names_by_kb_id))
        last_draft_at = max([v.created_at for v in run_versions] + [r.at for r in node_reviews], default=None)
        human = [v for v in history if v.kind in _HUMAN]
        since_draft = [v for v in human if last_draft_at is None or v.created_at > last_draft_at]
        earlier = any(v.kind == VersionKind.EARLIER for v in history)
        if drafts:
            origin: Origin = "system"
        elif earlier or not human:
            origin = "unknown"
        elif any(v.kind in _TYPED for v in human):
            origin = "people"
        else:
            origin = "assistant"  # nothing but accepted copilot suggestions
        text = (node.content_markdown or "").strip()
        if drafts and node.id in run_texts:
            # The text differs from what the system drafted last (a restore of the draft is not a change).
            changed = text != (run_texts[node.id] or "").strip()
        else:
            changed = bool(drafts) and bool(since_draft)
        records.append(
            SectionRecord(
                node_id=node.id,
                number=node.section_number,
                title=node.title,
                origin=origin,
                drafts=drafts,
                changed_after_draft=changed,
                # Only people whose changes can be in the text: after the newest draft.
                editors=_unique(v.author_name for v in (since_draft if drafts else human)) if (changed or not drafts) else [],
                suggestions=[
                    AcceptedSuggestion(
                        accepted_by=v.author_name,
                        requested_by=suggestions[v.suggestion_id].requested_by_name if v.suggestion_id in suggestions else None,
                        model=suggestions[v.suggestion_id].model if v.suggestion_id in suggestions else None,
                        at=v.created_at,
                    )
                    for v in (since_draft if (changed or not drafts) else [])
                    if v.kind == VersionKind.SUGGESTION
                ],
                commenters=_unique(commenters_by_node.get(node.id, [])),
            )
        )
    web = any(runs[r].web for r in run_ids if r in runs)
    generation_runs = await repo.generation_runs(project_id) if only is None else 0
    return BookRecord(sections=records, facts=facts_of(records, runs=generation_runs, web=web), web=web)


def facts_of(records: list[SectionRecord], *, runs: int = 0, web: bool = False) -> AiUse:
    """The book's record summed: what the export's statement may say."""
    return AiUse(
        sections=len(records),
        drafted=sum(1 for r in records if r.origin == "system"),
        revised=sum(1 for r in records if r.revised),
        edited=sum(1 for r in records if r.changed_after_draft),
        by_people=sum(1 for r in records if r.origin == "people"),
        by_assistant=sum(1 for r in records if r.origin == "assistant"),
        unknown=sum(1 for r in records if r.origin == "unknown"),
        suggestions=sum(1 for r in records if r.suggestions),
        runs=runs,
        web=web,
        models=_unique(
            [d.model for r in records for d in r.drafts] + [s.model for r in records for s in r.suggestions]
        ),
        editors=len(_unique(name for r in records for name in r.editors)),
        commenters=len(_unique(name for r in records for name in r.commenters)),
    )


@dataclass(frozen=True)
class BookProvenance:
    record: BookRecord
    language: str
    statement: list[str]
    """The statement as an export writes it (Markdown parts), in the book's language."""
    enabled: bool
    """Whether the project's exports carry it."""


class ProvenanceService:
    """The record for the app: a book's or one section's."""

    def __init__(
        self,
        repo: ProvenanceRepository,
        projects: ProjectRepository,
        outline: OutlineRepository,
        sources: SourceService,
        digests: "DigestRepository | None" = None,
        figures: "Any | None" = None,
    ) -> None:
        self._digests = digests
        # Issue #459: the figures' text alternatives, counted in the statement as exports print them.
        self._figures = figures
        self._repo = repo
        self._projects = projects
        self._outline = outline
        self._sources = sources

    async def _record(self, project_id: uuid.UUID) -> tuple[BookRecord, list[OutlineNode]]:
        nodes = await self._outline.list(project_id)
        pairs = await self._sources.list_all(project_id)
        return await build_record(self._repo, project_id, nodes, [(s, f.filename) for s, f in pairs]), nodes

    async def book(self, project_id: uuid.UUID) -> BookProvenance:
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        record, nodes = await self._record(project_id)
        if self._digests is not None:
            record.digests = await digest_records(self._repo, self._digests, project_id, assign_positions(nodes))
            if project.chapter_digests:
                # Exports print them: the statement counts the drafted ones and those people edited.
                drafted = [d for d in record.digests if d.drafts]
                record.facts = replace(
                    record.facts, digests=len(drafted), digests_edited=sum(1 for d in drafted if d.origin == "people")
                )
        if self._figures is not None:
            from api.application.alt_texts import placed_in  # noqa: PLC0415 - avoids an import cycle

            drafted = confirmed = 0
            for key, *_rest in placed_in(nodes):
                figure = await self._figures.get_by_key(project_id, key)
                if figure is not None and not figure.excluded and figure.alt_drafted and (figure.alt_text or "").strip() and not figure.table_rows:
                    drafted += 1
                    confirmed += figure.alt_state == "confirmed"
            record.facts = replace(record.facts, alts=drafted, alts_confirmed=confirmed)
        language = book_language(project, nodes)
        return BookProvenance(
            record=record,
            language=language,
            statement=statement_markdown(record.facts, language=language),
            enabled=project.ai_statement,
        )

    async def section(self, project_id: uuid.UUID, node_id: uuid.UUID) -> SectionRecord | None:
        """The section's record; None for a section without text."""
        node = await self._outline.get(node_id)
        if node is None or node.project_id != project_id or node.deleted_at is not None:
            raise NotFound(f"outline node {node_id} does not exist")
        nodes = await self._outline.list(project_id)
        pairs = await self._sources.list_all(project_id)
        record = await build_record(
            self._repo, project_id, nodes, [(s, f.filename) for s, f in pairs], only=node_id
        )
        return next(iter(record.sections), None)
