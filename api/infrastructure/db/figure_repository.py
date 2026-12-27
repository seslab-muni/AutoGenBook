"""`source_figures` (issue #187): figures mined from project sources."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.errors import NotFound
from api.domain.models import SourceFigure
from api.infrastructure.db.models import SourceFigureRecord, SourceRecord

_COLUMNS = (
    "project_id", "source_id", "figure_key", "locator", "number", "position", "label",
    "caption_original", "caption", "context", "description", "kind", "origin", "width", "height",
    "sha256", "phash", "confidence", "mined_excluded", "mined_exclude_reason", "user_excluded",
    "bbox", "storage_key", "thumb_storage_key", "source_sha256", "miner", "created_at",
    "updated_at", "deleted_at", "table_rows", "table_check",
    "alt_text", "alt_state", "alt_drafted", "alt_by", "alt_at",
)
# The user's decisions. Re-mining (`save_many`) writes them only for new rows
# and the user's edits (`update_user_fields`) write nothing else, so a PATCH
# racing a re-mine of the same source is never lost and never undoes it.
_USER_COLUMNS = ("caption", "user_excluded", "alt_text", "alt_state", "alt_drafted", "alt_by", "alt_at")
_MINER_COLUMNS = tuple(name for name in _COLUMNS if name not in _USER_COLUMNS)


def _kept() -> sa.ColumnElement[bool]:
    return func.coalesce(
        SourceFigureRecord.user_excluded, SourceFigureRecord.mined_excluded
    ).is_(False)


def _aware(value: datetime | None) -> datetime | None:
    # SQLite drops tzinfo on round-trip; every timestamp is written in UTC.
    if value is None:
        return None
    # In UTC either way: psycopg gives `timestamptz` in the session's time zone.
    return value.astimezone(timezone.utc) if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _to_domain(record: SourceFigureRecord) -> SourceFigure:
    values = {name: getattr(record, name) for name in _COLUMNS}
    for name in ("created_at", "updated_at", "deleted_at", "alt_at"):
        values[name] = _aware(values[name])
    return SourceFigure(id=record.id, **values)


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SqlAlchemySourceFigureRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _active(self) -> Select[tuple[SourceFigureRecord]]:
        """Active figures of active sources."""
        return (
            select(SourceFigureRecord)
            .join(SourceRecord, SourceRecord.id == SourceFigureRecord.source_id)
            .where(SourceFigureRecord.deleted_at.is_(None), SourceRecord.deleted_at.is_(None))
        )

    @staticmethod
    def _ordered(query: Select[tuple[SourceFigureRecord]]) -> Select[tuple[SourceFigureRecord]]:
        return query.order_by(
            SourceFigureRecord.source_id,
            SourceFigureRecord.number.asc().nulls_first(),
            SourceFigureRecord.position,
        )

    async def list_for_source(
        self, project_id: uuid.UUID, source_id: uuid.UUID
    ) -> list[SourceFigure]:
        rows = await self._session.scalars(
            self._ordered(
                self._active().where(
                    SourceFigureRecord.project_id == project_id,
                    SourceFigureRecord.source_id == source_id,
                )
            )
        )
        return [_to_domain(row) for row in rows]

    async def list_for_sources(
        self, source_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[SourceFigure]]:
        if not source_ids:
            return {}
        rows = await self._session.scalars(
            self._ordered(self._active().where(SourceFigureRecord.source_id.in_(source_ids)))
        )
        grouped: dict[uuid.UUID, list[SourceFigure]] = {}
        for row in rows:
            grouped.setdefault(row.source_id, []).append(_to_domain(row))
        return grouped

    async def get(
        self, project_id: uuid.UUID, source_id: uuid.UUID, figure_id: uuid.UUID
    ) -> SourceFigure | None:
        row = await self._session.scalar(
            self._active().where(
                SourceFigureRecord.id == figure_id,
                SourceFigureRecord.project_id == project_id,
                SourceFigureRecord.source_id == source_id,
            )
        )
        return _to_domain(row) if row is not None else None

    async def get_by_key(self, project_id: uuid.UUID, figure_key: str) -> SourceFigure | None:
        row = await self._session.scalar(
            self._active()
            .where(
                SourceFigureRecord.project_id == project_id,
                SourceFigureRecord.figure_key == figure_key,
            )
            .limit(1)
        )
        return _to_domain(row) if row is not None else None

    async def search(
        self, project_id: uuid.UUID, query: str | None, *, limit: int, offset: int
    ) -> tuple[list[SourceFigure], int]:
        statement = self._active().where(
            SourceFigureRecord.project_id == project_id, _kept()
        )
        for word in (query or "").split():
            pattern = f"%{_escape_like(word.lower())}%"
            statement = statement.where(
                or_(
                    *(
                        func.lower(column).like(pattern, escape="\\")
                        for column in (
                            func.coalesce(SourceFigureRecord.caption, SourceFigureRecord.caption_original),
                            SourceFigureRecord.label,
                            SourceFigureRecord.description,
                        )
                    )
                )
            )
        total = await self._session.scalar(
            select(func.count()).select_from(statement.subquery())
        )
        rows = await self._session.scalars(self._ordered(statement).limit(limit).offset(offset))
        return [_to_domain(row) for row in rows], total or 0

    async def kept_counts(self, source_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not source_ids:
            return {}
        result = await self._session.execute(
            select(SourceFigureRecord.source_id, func.count())
            .where(
                SourceFigureRecord.source_id.in_(source_ids),
                SourceFigureRecord.deleted_at.is_(None),
                _kept(),
            )
            .group_by(SourceFigureRecord.source_id)
        )
        return {source_id: count for source_id, count in result.all()}

    async def list_for_sync(self, source_id: uuid.UUID) -> list[SourceFigure]:
        rows = await self._session.scalars(
            select(SourceFigureRecord)
            .where(SourceFigureRecord.source_id == source_id)
            .order_by(SourceFigureRecord.created_at)
        )
        return [_to_domain(row) for row in rows]

    async def save_many(self, figures: Sequence[SourceFigure]) -> None:
        """Insert `figures` that are new and update the miner columns of the
        others (by id), in one transaction; see `_USER_COLUMNS`."""
        existing = {}
        ids = [figure.id for figure in figures]
        if ids:
            rows = await self._session.scalars(
                select(SourceFigureRecord).where(SourceFigureRecord.id.in_(ids))
            )
            existing = {row.id: row for row in rows}
        for figure in figures:
            record = existing.get(figure.id)
            columns = _MINER_COLUMNS
            if record is None:
                record = SourceFigureRecord(id=figure.id)
                self._session.add(record)
                columns = _COLUMNS
            elif record.sha256 != figure.sha256 and record.alt_state == "confirmed":
                # Issue #459: the picture changed under a confirmed text alternative - it
                # describes the old picture until a person looks again.
                record.alt_state = "drafted"
            for name in columns:
                setattr(record, name, getattr(figure, name))
        await self._session.commit()

    async def list_with_alt(self, project_id: uuid.UUID) -> list[SourceFigure]:
        """The project's live figures that have a text alternative (issue #459)."""
        records = await self._session.scalars(
            self._active().where(
                SourceFigureRecord.project_id == project_id, SourceFigureRecord.alt_text.is_not(None)
            )
        )
        return [_to_domain(record) for record in records]

    async def update_user_fields(
        self, figure_id: uuid.UUID, changes: dict[str, Any], updated_at: datetime
    ) -> SourceFigure:
        """Set `changes` (keys among `caption`, `user_excluded`) and nothing
        else, in one UPDATE."""
        unknown = set(changes) - set(_USER_COLUMNS)
        if unknown:
            raise ValueError(f"not user columns: {sorted(unknown)}")
        result = await self._session.execute(
            update(SourceFigureRecord)
            .where(SourceFigureRecord.id == figure_id)
            .values(**changes, updated_at=updated_at)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 0:
            raise NotFound(f"figure {figure_id} does not exist")
        await self._session.commit()
        record = await self._session.get(SourceFigureRecord, figure_id, populate_existing=True)
        assert record is not None
        return _to_domain(record)
