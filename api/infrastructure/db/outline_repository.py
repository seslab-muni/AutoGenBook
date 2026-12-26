from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone

from sqlalchemy import delete as sa_delete, func, select, true as sa_true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.errors import Conflict, NotFound, PreconditionFailed
from api.domain.models import NodeCitationText, OutlineNode, ReviewRound, SectionVersion, SourceScope, VersionKind
from api.infrastructure.db.models import (
    NodeReviewRoundRecord,
    OutlineNodeRecord,
    ProjectRecord,
    SectionVersionRecord,
    UserRecord,
)


def _as_aware_utc(value):
    # SQLite drops tzinfo on round-trip (unlike Postgres); re-attach it.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _to_domain(record: OutlineNodeRecord) -> OutlineNode:
    return OutlineNode(
        id=record.id,
        project_id=record.project_id,
        parent_id=record.parent_id,
        order_index=record.order_index,
        title=record.title,
        summary=record.summary,
        status=record.status,
        target_pages=float(record.target_pages),
        word_budget=record.word_budget,
        actual_words=record.actual_words,
        equation_density_level=record.equation_density_level,
        math_level=record.math_level,
        sub_prompt=record.sub_prompt,
        content_markdown=record.content_markdown,
        content_latex=record.content_latex,
        rag_citations=list(record.rag_citations),
        reviewer_score=(
            float(record.reviewer_score) if record.reviewer_score is not None else None
        ),
        reviewer_notes=record.reviewer_notes,
        review_summary=dict(record.review_summary) if record.review_summary else None,
        content_locked=record.content_locked,
        created_at=_as_aware_utc(record.created_at),
        updated_at=_as_aware_utc(record.updated_at),
        deleted_at=(
            _as_aware_utc(record.deleted_at) if record.deleted_at is not None else None
        ),
        cli_key=record.cli_key,
        source_scope=SourceScope(record.source_scope),
        source_ids=[uuid.UUID(str(value)) for value in (record.source_ids or [])],
    )


_ALL_MUTABLE_FIELDS = (
    "project_id",
    "parent_id",
    "order_index",
    "cli_key",
    "title",
    "summary",
    "status",
    "target_pages",
    "word_budget",
    "actual_words",
    "equation_density_level",
    "math_level",
    "sub_prompt",
    "content_markdown",
    "content_latex",
    "rag_citations",
    "reviewer_score",
    "reviewer_notes",
    "review_summary",
    "content_locked",
    "source_scope",
    "source_ids",
)

# What `replace_all` writes on a node it keeps: its place and its brief, never
# its content, locks, scope or review state (a concurrent editor's autosave of
# the same node must survive an outline replace, as with `update(fields=)`).
_REPLACE_FIELDS = (
    "parent_id",
    "order_index",
    "title",
    "summary",
    "target_pages",
    "word_budget",
    "sub_prompt",
    "math_level",
    "equation_density_level",
)

# Domain -> column conversions for fields whose column type differs from the
# domain attribute's.
_COLUMN_VALUE = {
    "source_scope": lambda value: SourceScope(value).value,
    "source_ids": lambda value: [str(item) for item in value],
}


def _apply_domain_to_record(
    node: OutlineNode, record: OutlineNodeRecord, *, fields: Sequence[str] | None = None
) -> None:
    """Copy `node`'s columns onto `record`. `fields`, when given, limits
    this to just those attributes (plus `updated_at`, always) instead of
    every column - so two concurrent updates to different fields of the
    same node (e.g. a debounced content autosave racing a `structureLocked`
    toggle, issue #56) don't each overwrite the other's change with their
    own stale copy of it."""
    names = _ALL_MUTABLE_FIELDS if fields is None else fields
    for name in names:
        value = getattr(node, name)
        convert = _COLUMN_VALUE.get(name)
        setattr(record, name, convert(value) if convert is not None else value)
    record.updated_at = node.updated_at


class SqlAlchemyOutlineRepository:
    """Every structural write (insert, delete, move, replace) bumps
    `projects.outline_version` in the same transaction (issue #185), so the
    version is the outline's ETag: equal versions mean the same tree shape."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def bump_version(self, project_id: uuid.UUID, expected: int | None = None) -> int:
        """Increment the outline version and return the new one; with
        `expected`, only if it still is that value (one conditional `UPDATE`,
        so two writers racing on the same `If-Match` cannot both win) - 412
        otherwise. Does not commit. Every structural writer calls this
        *first*: the `projects` row lock it takes is the one lock all of them
        acquire before any node row, so they serialize instead of deadlocking."""
        statement = update(ProjectRecord).where(ProjectRecord.id == project_id)
        if expected is not None:
            statement = statement.where(ProjectRecord.outline_version == expected)
        result = await self._session.execute(
            statement.values(outline_version=ProjectRecord.outline_version + 1)
            .returning(ProjectRecord.outline_version)
            .execution_options(synchronize_session=False)
        )
        version = result.scalar_one_or_none()
        if version is None:
            await self._session.rollback()
            if expected is not None:
                raise PreconditionFailed(
                    "the outline changed since it was loaded; reload it and try again",
                    code="outline_changed",
                )
            raise NotFound(f"project {project_id} does not exist")
        return int(version)

    async def id_in_use(self, node_id: uuid.UUID) -> bool:
        """Whether any outline node, of any project, live or deleted, has this id."""
        return await self._session.get(OutlineNodeRecord, node_id) is not None

    async def list(self, project_id: uuid.UUID) -> list[OutlineNode]:
        # Soft-deleted nodes never surface through the normal read path -
        # everything above this repository (positions, depth checks, sibling
        # order, tree building) only ever sees live rows.
        result = await self._session.execute(
            select(OutlineNodeRecord)
            .where(
                OutlineNodeRecord.project_id == project_id,
                OutlineNodeRecord.deleted_at.is_(None),
            )
            .order_by(OutlineNodeRecord.order_index)
        )
        return [_to_domain(record) for record in result.scalars().all()]

    async def list_citation_texts(self, project_id: uuid.UUID) -> list[NodeCitationText]:
        # Issue #386 (A3b): the review overview counts citations from these four columns only.
        result = await self._session.execute(
            select(
                OutlineNodeRecord.id,
                OutlineNodeRecord.parent_id,
                OutlineNodeRecord.content_markdown,
                OutlineNodeRecord.rag_citations,
            ).where(
                OutlineNodeRecord.project_id == project_id,
                OutlineNodeRecord.deleted_at.is_(None),
            )
        )
        return [
            NodeCitationText(id=row.id, parent_id=row.parent_id, content_markdown=row.content_markdown or "",
                             rag_citations=list(row.rag_citations or []))
            for row in result.all()
        ]

    async def get(self, node_id: uuid.UUID) -> OutlineNode | None:
        record = await self._session.get(OutlineNodeRecord, node_id)
        if record is None or record.deleted_at is not None:
            return None
        return _to_domain(record)

    async def _assert_live_parent(self, parent_id: uuid.UUID | None) -> None:
        """Re-check the parent inside this call rather than trusting a
        `flat` snapshot the caller (e.g. `OutlineService.create`) read
        earlier - a concurrent `DELETE /outline/{parent}` landing between
        that read and this write would otherwise leave a live child under a
        soft-deleted parent, which is exactly the state that used to 500
        every subsequent outline/project read (issue #75)."""
        if parent_id is None:
            return
        parent = await self._session.get(OutlineNodeRecord, parent_id)
        if parent is None or parent.deleted_at is not None:
            raise NotFound(f"parent node {parent_id} does not exist")

    async def add(self, node: OutlineNode) -> OutlineNode:
        await self._assert_live_parent(node.parent_id)
        await self.bump_version(node.project_id)
        record = OutlineNodeRecord(id=node.id)
        _apply_domain_to_record(node, record)
        record.created_at = node.created_at
        self._session.add(record)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            # Backstop for a concurrent insert/reorder racing this one past
            # `OutlineService.create`'s own check-then-shift logic - the
            # partial unique index (`uq_outline_nodes_project_parent_order`)
            # is the actual source of truth. Surface it as a normal
            # conflict instead of the generic 500 an unhandled
            # `IntegrityError` used to produce (issue #67), mirroring
            # `SqlAlchemyRunRepository.add`'s handling of `uq_runs_project_active`.
            await self._session.rollback()
            raise Conflict(
                f"node {node.id} collides with an existing sibling position"
            ) from exc
        await self._session.refresh(record)
        return _to_domain(record)

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()

    async def get_for_update(self, node_id: uuid.UUID) -> OutlineNode | None:
        """Like `get`, but takes a row lock (`FOR UPDATE`; a no-op on SQLite)
        for the rest of the transaction and reads the current row, so a writer
        that must base its change on the node's content (accepting a
        suggestion) cannot interleave with another one."""
        record = (
            await self._session.execute(
                select(OutlineNodeRecord)
                .where(OutlineNodeRecord.id == node_id)
                # FOR NO KEY UPDATE, not FOR UPDATE: inserting a card takes
                # FOR KEY SHARE on the node (foreign key), which must not wait
                # for this lock - a reply locks its thread root first, so
                # waiting here would deadlock with a save that then wants the root.
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if record is None or record.deleted_at is not None:
            return None
        return _to_domain(record)

    async def update(
        self,
        node: OutlineNode,
        *,
        fields: Sequence[str] | None = None,
        commit: bool = True,
    ) -> OutlineNode:
        """Write `node` (only `fields`, if given). `commit=False` leaves the
        transaction open (flushed) so the caller can make further writes -
        card re-anchoring, review rows - atomic with this one and commit via
        `commit()`."""
        await self._assert_live_parent(node.parent_id)
        record = await self._session.get(OutlineNodeRecord, node.id)
        if record is None:
            # The row disappeared between the caller's read and this write
            # (e.g. a concurrent hard delete) - a proper `NotFound` (404)
            # instead of a bare `AssertionError` (a 500 that, under
            # `python -O`, disappears entirely and lets the next line raise
            # a confusing `AttributeError` instead; issue #62).
            raise NotFound(f"outline node {node.id} does not exist")
        _apply_domain_to_record(node, record, fields=fields)
        if commit:
            await self._session.commit()
        else:
            await self._session.flush()
        await self._session.refresh(record)
        return _to_domain(record)

    async def delete_subtree(self, project_id: uuid.UUID, root_id: uuid.UUID) -> None:
        """Soft-delete `root_id` and every live descendant reachable from it
        - never a SQL `DELETE`. The `ON DELETE CASCADE` FKs on this table
        exist for when a *project* is actually hard-deleted, not for this
        path.

        The descendant set is recomputed here with a recursive CTE rather
        than trusting a precomputed id list from the caller's `flat`
        snapshot: a child inserted under `root_id` after that snapshot was
        read (e.g. a concurrent `POST /outline`, or the worker's
        `import_graph` subdividing a node) would otherwise survive as a live
        row under a now-deleted parent - the same bricked state issue #75
        also closes off in `assign_positions`/`add`/`update`.
        """
        await self.bump_version(project_id)
        anchor = select(OutlineNodeRecord.id, OutlineNodeRecord.parent_id).where(
            OutlineNodeRecord.project_id == project_id,
            OutlineNodeRecord.id == root_id,
            OutlineNodeRecord.deleted_at.is_(None),
        )
        subtree = anchor.cte("outline_subtree", recursive=True)
        children = select(
            OutlineNodeRecord.id, OutlineNodeRecord.parent_id
        ).where(
            OutlineNodeRecord.project_id == project_id,
            OutlineNodeRecord.deleted_at.is_(None),
            OutlineNodeRecord.parent_id == subtree.c.id,
        )
        subtree = subtree.union_all(children)
        await self._session.execute(
            update(OutlineNodeRecord)
            .where(OutlineNodeRecord.id.in_(select(subtree.c.id)))
            .values(deleted_at=datetime.now(timezone.utc))
        )
        await self._session.commit()

    async def get_many_including_deleted(
        self, project_id: uuid.UUID, node_ids: Sequence[uuid.UUID]
    ) -> list[OutlineNode]:
        """Nodes of `project_id` with these ids, live or soft-deleted - what
        `replace_all` can keep or revive."""
        if not node_ids:
            return []
        result = await self._session.execute(
            select(OutlineNodeRecord).where(
                OutlineNodeRecord.project_id == project_id,
                OutlineNodeRecord.id.in_(list(node_ids)),
            )
        )
        return [_to_domain(record) for record in result.scalars().all()]

    async def replace_all(
        self,
        project_id: uuid.UUID,
        nodes: Sequence[OutlineNode],
        *,
        expected_version: int | None = None,
        kept_fields: Mapping[uuid.UUID, Sequence[str]] | None = None,
    ) -> tuple[list[OutlineNode], int]:
        """Make `nodes` (pre-order, parents first) the project's whole live
        outline in one transaction (issue #185): a node whose id exists in
        this project - live or soft-deleted - is written in place (revived if
        it was deleted), keeping its content, comments and every column the
        caller did not change; any other id is inserted; every other live
        node is soft-deleted, never a SQL `DELETE`.

        Positions go through unique negative temporaries first (like
        `reorder`), so no intermediate state trips the sibling-order unique
        index on a backend that checks it per statement."""
        version = await self.bump_version(project_id, expected_version)
        ids = [node.id for node in nodes]
        now = datetime.now(timezone.utc)
        await self._session.execute(
            update(OutlineNodeRecord)
            .where(
                OutlineNodeRecord.project_id == project_id,
                OutlineNodeRecord.deleted_at.is_(None),
                OutlineNodeRecord.id.not_in(ids) if ids else sa_true(),
            )
            .values(deleted_at=now)
            .execution_options(synchronize_session=False)
        )
        existing = {
            record.id: record
            for record in (
                await self._session.execute(
                    select(OutlineNodeRecord)
                    .where(
                        OutlineNodeRecord.project_id == project_id,
                        OutlineNodeRecord.id.in_(ids),
                    )
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        } if ids else {}
        for offset, record in enumerate(existing.values(), start=1):
            record.order_index = -offset
            record.deleted_at = None
        await self._session.flush()
        records: list[OutlineNodeRecord] = []
        for node in nodes:
            record = existing.get(node.id)
            if record is None:
                record = OutlineNodeRecord(id=node.id)
                _apply_domain_to_record(node, record)
                record.created_at = node.created_at
                self._session.add(record)
            records.append(record)
        await self._session.flush()
        for node in nodes:
            if node.id in existing:
                fields = _REPLACE_FIELDS if kept_fields is None else kept_fields.get(node.id, ("parent_id", "order_index"))
                _apply_domain_to_record(node, existing[node.id], fields=fields)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise Conflict("the outline changed while it was being replaced; reload it") from exc
        for record in records:
            await self._session.refresh(record)
        return [_to_domain(record) for record in records], version

    async def reorder(
        self,
        project_id: uuid.UUID,
        parent_id: uuid.UUID | None,
        ordered_ids: Sequence[uuid.UUID],
        *,
        commit: bool = True,
    ) -> None:
        """Make `ordered_ids` exactly the members (and 0-based order) of the
        `parent_id` sibling group, moving any of them out of their current
        parent if needed. Goes through a temporary, guaranteed-unique
        negative `order_index` per row first, then assigns the final 0..n-1
        values - two statements per row rather than one - so a reorder or a
        parent move can never trip the `(project_id, parent_id, order_index)`
        unique constraint on a backend (SQLite, in tests) that checks it
        immediately rather than only at commit (as the deferrable Postgres
        constraint does).
        """
        if not ordered_ids:
            return
        await self.bump_version(project_id)
        result = await self._session.execute(
            select(OutlineNodeRecord).where(
                OutlineNodeRecord.project_id == project_id,
                OutlineNodeRecord.id.in_(list(ordered_ids)),
                OutlineNodeRecord.deleted_at.is_(None),
            )
        )
        records_by_id = {record.id: record for record in result.scalars().all()}
        for offset, node_id in enumerate(ordered_ids, start=1):
            record = records_by_id.get(node_id)
            if record is not None:
                record.parent_id = parent_id
                record.order_index = -offset
        await self._session.flush()
        for index, node_id in enumerate(ordered_ids):
            record = records_by_id.get(node_id)
            if record is not None:
                record.order_index = index
        if commit:
            await self._session.commit()
        else:
            await self._session.flush()

    async def clear_content_locked(self, project_id: uuid.UUID) -> int:
        """Clear `content_locked` on every live node of `project_id` in one
        `UPDATE` (issue #113's "Unlock all"; one statement, not a per-row
        round trip - see issue #51). Returns how many rows were locked."""
        result = await self._session.execute(
            update(OutlineNodeRecord)
            .where(
                OutlineNodeRecord.project_id == project_id,
                OutlineNodeRecord.deleted_at.is_(None),
                OutlineNodeRecord.content_locked.is_(True),
            )
            .values(content_locked=False, updated_at=datetime.now(timezone.utc))
        )
        await self._session.commit()
        return int(result.rowcount or 0)

    async def count(self, project_id: uuid.UUID) -> int:
        total = await self._session.scalar(
            select(func.count())
            .select_from(OutlineNodeRecord)
            .where(
                OutlineNodeRecord.project_id == project_id,
                OutlineNodeRecord.deleted_at.is_(None),
            )
        )
        return total or 0

    # ---- section history (issue #364) ---------------------------------------------------------

    @staticmethod
    def _version(record: SectionVersionRecord, author_name: str | None = None) -> SectionVersion:
        return SectionVersion(
            id=record.id,
            project_id=record.project_id,
            node_id=record.node_id,
            kind=VersionKind(record.kind),
            content_markdown=record.content_markdown,
            author_id=record.author_id,
            run_id=record.run_id,
            suggestion_id=record.suggestion_id,
            restored_from=record.restored_from,
            created_at=_as_aware_utc(record.created_at),
            updated_at=_as_aware_utc(record.updated_at),
            author_name=author_name,
            edit_session=record.edit_session,
        )

    async def latest_version(self, node_id: uuid.UUID) -> SectionVersion | None:
        record = (
            await self._session.execute(
                select(SectionVersionRecord)
                .where(
                    SectionVersionRecord.node_id == node_id,
                    SectionVersionRecord.deleted_at.is_(None),
                )
                .order_by(SectionVersionRecord.created_at.desc(), SectionVersionRecord.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return self._version(record) if record is not None else None

    async def add_version(self, version: SectionVersion) -> None:
        self._session.add(
            SectionVersionRecord(
                id=version.id,
                project_id=version.project_id,
                node_id=version.node_id,
                kind=version.kind.value,
                content_markdown=version.content_markdown,
                author_id=version.author_id,
                run_id=version.run_id,
                suggestion_id=version.suggestion_id,
                restored_from=version.restored_from,
                edit_session=version.edit_session,
                created_at=version.created_at,
                updated_at=version.updated_at,
            )
        )
        await self._session.flush()

    async def fold_into_version(
        self, version_id: uuid.UUID, content_markdown: str, updated_at: datetime
    ) -> None:
        await self._session.execute(
            update(SectionVersionRecord)
            .where(SectionVersionRecord.id == version_id)
            .values(content_markdown=content_markdown, updated_at=updated_at)
        )
        await self._session.flush()

    async def list_versions(self, node_id: uuid.UUID) -> list[SectionVersion]:
        rows = (
            await self._session.execute(
                select(SectionVersionRecord, UserRecord.display_name)
                .outerjoin(UserRecord, UserRecord.id == SectionVersionRecord.author_id)
                .where(
                    SectionVersionRecord.node_id == node_id,
                    SectionVersionRecord.deleted_at.is_(None),
                )
                .order_by(SectionVersionRecord.created_at, SectionVersionRecord.id)
            )
        ).all()
        return [self._version(record, name) for record, name in rows]

    async def list_all_review_rounds(self, node_id: uuid.UUID) -> list[ReviewRound]:
        rows = (
            await self._session.execute(
                select(NodeReviewRoundRecord)
                .where(NodeReviewRoundRecord.node_id == node_id)
                .order_by(NodeReviewRoundRecord.created_at, NodeReviewRoundRecord.round)
            )
        ).scalars().all()
        return [
            ReviewRound(
                id=r.id,
                project_id=r.project_id,
                node_id=r.node_id,
                run_id=r.run_id,
                round=r.round,
                before_markdown=r.before_markdown,
                after_markdown=r.after_markdown,
                summary=r.summary,
                issues=[],
                new_issues=[],
                hunks=[],
                kept=r.kept,
                created_at=_as_aware_utc(r.created_at),
            )
            for r in rows
        ]

    async def delete_versions(self, version_ids: Sequence[uuid.UUID]) -> None:
        if not version_ids:
            return
        await self._session.execute(
            sa_delete(SectionVersionRecord).where(SectionVersionRecord.id.in_(list(version_ids)))
        )
        await self._session.flush()

    async def delete_replaced_review_rounds(
        self,
        node_id: uuid.UUID,
        *,
        run_ids: Iterable[uuid.UUID],
        older_than: datetime,
        keep_run_ids: Iterable[uuid.UUID],
    ) -> None:
        doomed_runs, keep = list(run_ids), list(keep_run_ids)
        orphan = NodeReviewRoundRecord.created_at < older_than
        if keep:
            orphan = orphan & (
                NodeReviewRoundRecord.run_id.is_(None) | NodeReviewRoundRecord.run_id.not_in(keep)
            )
        which = (NodeReviewRoundRecord.run_id.in_(doomed_runs) | orphan) if doomed_runs else orphan
        await self._session.execute(
            sa_delete(NodeReviewRoundRecord).where(
                NodeReviewRoundRecord.node_id == node_id,
                NodeReviewRoundRecord.deleted_at.is_not(None),
                which,
            )
        )
        await self._session.flush()

    async def nodes_with_versions(self) -> list[uuid.UUID]:
        rows = await self._session.execute(select(SectionVersionRecord.node_id).distinct())
        return [row[0] for row in rows.all()]
