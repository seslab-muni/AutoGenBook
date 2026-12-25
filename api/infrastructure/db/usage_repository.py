from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, exists, func, select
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


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class SqlAlchemyUsageRepository:
    """Reads usage where it is stored (`api.application.usage`): runs and the
    copilot's suggestions, summed in SQL per person, project and (for runs) key,
    with the person's name and the project's title. Soft-deleted projects are
    included - what they consumed was consumed."""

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
        # Only the setup stage ever carries the key source (`GenerationService._emit_user_key_event`):
        # bounding the subquery to it keeps it off a run's thousands of log events.
        own_key = exists().where(
            and_(
                RunEventRecord.run_id == RunRecord.id,
                RunEventRecord.stage == "setup",
                RunEventRecord.payload["llmKeySource"].as_string() == "user",
            )
        )
        # One row per run first (the key test is per run), then summed.
        per_run = (
            select(
                RunRecord.started_by.label("user_id"),
                RunRecord.project_id.label("project_id"),
                RunRecord.total_tokens.label("tokens"),
                RunRecord.total_cost_usd.label("cost"),
                case((own_key, 1), else_=0).label("own_key"),
            )
            .where(RunRecord.total_tokens.is_not(None) | RunRecord.total_cost_usd.is_not(None))
        )
        if since is not None:
            per_run = per_run.where(when >= since)
        if until is not None:
            per_run = per_run.where(when < until)
        if user_id is not None:
            per_run = per_run.where(RunRecord.started_by == user_id)
        if project_id is not None:
            per_run = per_run.where(RunRecord.project_id == project_id)
        runs = per_run.subquery()
        statement = (
            select(
                runs.c.user_id,
                UserRecord.display_name,
                runs.c.project_id,
                ProjectRecord.title,
                runs.c.own_key,
                func.count(),
                func.coalesce(func.sum(runs.c.tokens), 0),
                func.sum(runs.c.cost),
                func.sum(case((and_(runs.c.tokens > 0, runs.c.cost.is_(None)), 1), else_=0)),
            )
            .select_from(runs)
            .join(ProjectRecord, ProjectRecord.id == runs.c.project_id)
            .outerjoin(UserRecord, UserRecord.id == runs.c.user_id)
            .group_by(runs.c.user_id, UserRecord.display_name, runs.c.project_id, ProjectRecord.title, runs.c.own_key)
        )
        return [
            UsageRecord(
                source="run",
                user_id=started_by,
                user_name=name,
                project_id=pid,
                project_title=title,
                count=int(count),
                tokens=int(tokens or 0),
                cost_usd=_number(cost),
                unpriced=int(unpriced_count or 0),
                own_key=bool(own),
            )
            for started_by, name, pid, title, own, count, tokens, cost, unpriced_count in (
                await self._session.execute(statement)
            ).all()
        ]

    async def _suggestions(self, since, until, user_id, project_id) -> list[UsageRecord]:
        usage = NodeCommentRecord.payload["usage"]
        # As a float: the ledger writes integers, but a stray "1.0" must not fail the whole report.
        tokens = usage["total_tokens"].as_float()
        cost = usage["total_cost_usd"].as_float()
        statement = (
            select(
                NodeCommentRecord.author_id,
                UserRecord.display_name,
                NodeCommentRecord.project_id,
                ProjectRecord.title,
                func.count(NodeCommentRecord.id),
                func.coalesce(func.sum(tokens), 0),
                func.sum(cost),
                func.sum(case((and_(tokens > 0, cost.is_(None)), 1), else_=0)),
            )
            .join(ProjectRecord, ProjectRecord.id == NodeCommentRecord.project_id)
            .outerjoin(UserRecord, UserRecord.id == NodeCommentRecord.author_id)
            .where(
                NodeCommentRecord.kind == CommentKind.SUGGESTION.value,
                (tokens > 0) | cost.is_not(None),
            )
            .group_by(
                NodeCommentRecord.author_id, UserRecord.display_name, NodeCommentRecord.project_id, ProjectRecord.title
            )
        )
        if since is not None:
            statement = statement.where(NodeCommentRecord.created_at >= since)
        if until is not None:
            statement = statement.where(NodeCommentRecord.created_at < until)
        if user_id is not None:
            statement = statement.where(NodeCommentRecord.author_id == user_id)
        if project_id is not None:
            statement = statement.where(NodeCommentRecord.project_id == project_id)
        return [
            UsageRecord(
                source="suggestion",
                user_id=author,
                user_name=name,
                project_id=pid,
                project_title=title,
                count=int(count),
                tokens=int(total or 0),
                cost_usd=_number(spent),
                unpriced=int(unpriced_count or 0),
            )
            for author, name, pid, title, count, total, spent, unpriced_count in (
                await self._session.execute(statement)
            ).all()
        ]
