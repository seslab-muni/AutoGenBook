"""The reads behind a project's record of how its text came to be (issue #384): section history,
the runs and review rounds behind it, accepted suggestions, comments. Bulk queries, one per kind,
whatever the size of the book."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.domain.models import RunKind, RunStatus, VersionKind
from api.domain.provenance import CommentRow, ReviewRow, RunRow, SuggestionRow, VersionRow
from api.infrastructure.db.models import (
    NodeCommentRecord,
    NodeReviewRoundRecord,
    RunRecord,
    SectionVersionRecord,
    UserRecord,
)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


class SqlAlchemyProvenanceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def versions(self, project_id: uuid.UUID, node_id: uuid.UUID | None = None) -> list[VersionRow]:
        """Every recorded version of the project's sections (one section's with `node_id`),
        without their texts, oldest first."""
        rows = await self._session.execute(
            select(
                SectionVersionRecord.node_id,
                SectionVersionRecord.kind,
                SectionVersionRecord.author_id,
                UserRecord.display_name,
                SectionVersionRecord.run_id,
                SectionVersionRecord.suggestion_id,
                SectionVersionRecord.created_at,
            )
            .outerjoin(UserRecord, UserRecord.id == SectionVersionRecord.author_id)
            .where(
                SectionVersionRecord.project_id == project_id,
                SectionVersionRecord.deleted_at.is_(None),
                *([SectionVersionRecord.node_id == node_id] if node_id else []),
            )
            .order_by(SectionVersionRecord.created_at, SectionVersionRecord.id)
        )
        return [
            VersionRow(
                node_id=node_id, kind=VersionKind(kind), author_id=author_id, author_name=name,
                run_id=run_id, suggestion_id=suggestion_id, created_at=_aware(created_at),
            )
            for node_id, kind, author_id, name, run_id, suggestion_id, created_at in rows
        ]

    async def latest_run_texts(self, project_id: uuid.UUID, node_id: uuid.UUID | None = None) -> dict[uuid.UUID, str]:
        """Each section's newest run-written text (what the system drafted last)."""
        newest = (
            select(SectionVersionRecord.node_id, func.max(SectionVersionRecord.created_at).label("at"))
            .where(
                SectionVersionRecord.project_id == project_id,
                SectionVersionRecord.kind == VersionKind.RUN.value,
                SectionVersionRecord.deleted_at.is_(None),
                *([SectionVersionRecord.node_id == node_id] if node_id else []),
            )
            .group_by(SectionVersionRecord.node_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(SectionVersionRecord.node_id, SectionVersionRecord.content_markdown).join(
                newest,
                and_(
                    newest.c.node_id == SectionVersionRecord.node_id,
                    newest.c.at == SectionVersionRecord.created_at,
                    SectionVersionRecord.kind == VersionKind.RUN.value,
                ),
            ).where(SectionVersionRecord.project_id == project_id, SectionVersionRecord.deleted_at.is_(None))
        )
        return {node_id: text for node_id, text in rows}

    async def reviews(self, project_id: uuid.UUID, node_id: uuid.UUID | None = None) -> list[ReviewRow]:
        """Per section and run, the rounds of its live review and how many of them were kept."""
        rows = await self._session.execute(
            select(
                NodeReviewRoundRecord.node_id,
                NodeReviewRoundRecord.run_id,
                func.count(),
                func.sum(sa.cast(NodeReviewRoundRecord.kept, sa.Integer)),
                func.max(NodeReviewRoundRecord.created_at),
            )
            .where(
                NodeReviewRoundRecord.project_id == project_id,
                NodeReviewRoundRecord.deleted_at.is_(None),
                *([NodeReviewRoundRecord.node_id == node_id] if node_id else []),
            )
            .group_by(NodeReviewRoundRecord.node_id, NodeReviewRoundRecord.run_id)
        )
        return [
            ReviewRow(node_id=node_id, run_id=run_id, rounds=int(rounds), kept=int(kept or 0), at=_aware(at))
            for node_id, run_id, rounds, kept, at in rows
        ]

    async def runs(self, run_ids: set[uuid.UUID]) -> dict[uuid.UUID, RunRow]:
        if not run_ids:
            return {}
        rows = await self._session.execute(
            select(RunRecord.id, RunRecord.options, UserRecord.display_name, RunRecord.started_at, RunRecord.queued_at)
            .outerjoin(UserRecord, UserRecord.id == RunRecord.started_by)
            .where(RunRecord.id.in_(run_ids))
        )
        return {
            run_id: RunRow(
                id=run_id,
                model=str((options or {}).get("llm_model") or "") or None,
                web=bool((options or {}).get("enable_web_rag")),
                started_by_name=name,
                at=_aware(started or queued),
            )
            for run_id, options, name, started, queued in rows
        }

    async def suggestions(self, suggestion_ids: set[uuid.UUID]) -> dict[uuid.UUID, SuggestionRow]:
        if not suggestion_ids:
            return {}
        rows = await self._session.execute(
            select(NodeCommentRecord.id, UserRecord.display_name, NodeCommentRecord.payload)
            .outerjoin(UserRecord, UserRecord.id == NodeCommentRecord.author_id)
            .where(NodeCommentRecord.id.in_(suggestion_ids))
        )
        return {
            comment_id: SuggestionRow(
                id=comment_id, requested_by_name=name, model=str((payload or {}).get("model") or "") or None
            )
            for comment_id, name, payload in rows
        }

    async def generation_runs(self, project_id: uuid.UUID) -> int:
        """Succeeded runs that wrote text into the project (full and section runs) - also those
        from before the record began."""
        return int(
            await self._session.scalar(
                select(func.count()).where(
                    RunRecord.project_id == project_id,
                    RunRecord.status == RunStatus.succeeded,
                    RunRecord.kind.in_([RunKind.full, RunKind.regenerate_section]),
                )
            )
            or 0
        )

    async def commenters(self, project_id: uuid.UUID, node_id: uuid.UUID | None = None) -> list[CommentRow]:
        """Who wrote the project's live comments and replies, per section."""
        rows = await self._session.execute(
            select(NodeCommentRecord.node_id, UserRecord.display_name)
            .join(UserRecord, UserRecord.id == NodeCommentRecord.author_id)
            .where(
                NodeCommentRecord.project_id == project_id,
                NodeCommentRecord.kind == "comment",
                NodeCommentRecord.deleted_at.is_(None),
                *([NodeCommentRecord.node_id == node_id] if node_id else []),
            )
            .distinct()
        )
        return [CommentRow(node_id=node_id, author_name=name) for node_id, name in rows]

