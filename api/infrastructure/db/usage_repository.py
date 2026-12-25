from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.usage import UsageRecord
from api.domain.models import CommentKind
from api.infrastructure.db.models import (
    NodeCommentRecord,
    ProjectRecord,
    RunEventRecord,
    RunRecord,
    UserRecord,
)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class SqlAlchemyUsageRepository:
    """Reads usage where it is stored (`api.application.usage`): runs and the
    copilot's suggestions, with the person and the project's title. Soft-deleted
    projects are included - what they consumed was consumed."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def records(
        self,
        *,
        since: datetime | None,
        until: datetime | None,
        user_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
    ) -> list[UsageRecord]:
        return [
            *(await self._runs(since, until, user_id, project_id)),
            *(await self._suggestions(since, until, user_id, project_id)),
        ]

    async def _runs(self, since, until, user_id, project_id) -> list[UsageRecord]:
        when = func.coalesce(RunRecord.finished_at, RunRecord.started_at, RunRecord.queued_at)
        own_key = exists().where(
            and_(
                RunEventRecord.run_id == RunRecord.id,
                RunEventRecord.payload["llmKeySource"].as_string() == "user",
            )
        )
        statement = (
            select(
                RunRecord.started_by,
                UserRecord.display_name,
                RunRecord.project_id,
                ProjectRecord.title,
                RunRecord.total_tokens,
                RunRecord.total_cost_usd,
                own_key.label("own_key"),
            )
            .join(ProjectRecord, ProjectRecord.id == RunRecord.project_id)
            .outerjoin(UserRecord, UserRecord.id == RunRecord.started_by)
            .where(RunRecord.total_tokens.is_not(None) | RunRecord.total_cost_usd.is_not(None))
        )
        if since is not None:
            statement = statement.where(when >= since)
        if until is not None:
            statement = statement.where(when < until)
        if user_id is not None:
            statement = statement.where(RunRecord.started_by == user_id)
        if project_id is not None:
            statement = statement.where(RunRecord.project_id == project_id)
        rows = (await self._session.execute(statement)).all()
        return [
            UsageRecord(
                source="run",
                user_id=row.started_by,
                user_name=row.display_name,
                project_id=row.project_id,
                project_title=row.title,
                tokens=row.total_tokens,
                cost_usd=_number(row.total_cost_usd),
                own_key=bool(row.own_key),
            )
            for row in rows
        ]

    async def _suggestions(self, since, until, user_id, project_id) -> list[UsageRecord]:
        statement = (
            select(
                NodeCommentRecord.author_id,
                UserRecord.display_name,
                NodeCommentRecord.project_id,
                ProjectRecord.title,
                NodeCommentRecord.payload["usage"].label("usage"),
            )
            .join(ProjectRecord, ProjectRecord.id == NodeCommentRecord.project_id)
            .outerjoin(UserRecord, UserRecord.id == NodeCommentRecord.author_id)
            .where(NodeCommentRecord.kind == CommentKind.SUGGESTION.value)
        )
        if since is not None:
            statement = statement.where(NodeCommentRecord.created_at >= since)
        if until is not None:
            statement = statement.where(NodeCommentRecord.created_at < until)
        if user_id is not None:
            statement = statement.where(NodeCommentRecord.author_id == user_id)
        if project_id is not None:
            statement = statement.where(NodeCommentRecord.project_id == project_id)
        records: list[UsageRecord] = []
        for row in (await self._session.execute(statement)).all():
            usage = row.usage if isinstance(row.usage, dict) else None
            if not usage:
                continue
            tokens = usage.get("total_tokens")
            cost = _number(usage.get("total_cost_usd"))
            if not tokens and cost is None:
                continue
            records.append(
                UsageRecord(
                    source="suggestion",
                    user_id=row.author_id,
                    user_name=row.display_name,
                    project_id=row.project_id,
                    project_title=row.title,
                    tokens=int(tokens) if isinstance(tokens, (int, float)) else None,
                    cost_usd=cost,
                )
            )
        return records
