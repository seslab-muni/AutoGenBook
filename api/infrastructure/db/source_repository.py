from __future__ import annotations

import uuid
from datetime import datetime, timezone

from collections.abc import Iterable
from typing import Any

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.errors import NotFound
from api.domain.models import BibStatus, Source
from api.infrastructure.db.models import SourceRecord


def _as_aware_utc(value: datetime | None) -> datetime | None:
    # All timestamps are written in UTC; SQLite (unlike Postgres) drops the
    # tzinfo on round-trip, so re-attach it for consistent serialization.
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _to_domain(record: SourceRecord) -> Source:
    return Source(
        id=record.id,
        project_id=record.project_id,
        file_id=record.file_id,
        source_type=record.source_type,
        authors=record.authors,
        year=record.year,
        doi=record.doi,
        url=record.url,
        description=record.description,
        chunks_count=record.chunks_count,
        status=record.status,
        created_at=_as_aware_utc(record.created_at),
        deleted_at=_as_aware_utc(record.deleted_at),
        bib_record=record.bib_record,
        bib_status=BibStatus(record.bib_status),
        bib_source=record.bib_source,
        bib_resolved_at=_as_aware_utc(record.bib_resolved_at),
        own_work=record.own_work,
        locator_count=record.locator_count,
    )


_UPDATABLE = (
    "file_id", "source_type", "authors", "year", "doi", "url", "description", "chunks_count",
    "status", "deleted_at", "bib_record", "bib_status", "bib_source", "bib_resolved_at", "own_work",
    "locator_count",
)


class SqlAlchemySourceRepository:
    """Sources are soft-deleted (`deleted_at`): `get`, `get_by_project_and_file`,
    `list`, and `list_all` only ever see active (non-deleted) rows, so a removed
    source disappears from the API and its file becomes re-attachable/deletable
    again. `update` is also how a removal is persisted (it sets `deleted_at`)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, source: Source, *, commit: bool = True) -> Source:
        record = SourceRecord(
            id=source.id,
            project_id=source.project_id,
            file_id=source.file_id,
            source_type=source.source_type,
            authors=source.authors,
            year=source.year,
            doi=source.doi,
            url=source.url,
            description=source.description,
            chunks_count=source.chunks_count,
            status=source.status,
            created_at=source.created_at,
            deleted_at=source.deleted_at,
            bib_record=source.bib_record,
            bib_status=source.bib_status.value,
            bib_source=source.bib_source,
            bib_resolved_at=source.bib_resolved_at,
            own_work=source.own_work,
            locator_count=source.locator_count,
        )
        self._session.add(record)
        if commit:
            await self._session.commit()
        else:
            await self._session.flush()
        await self._session.refresh(record)
        return _to_domain(record)

    async def get(self, project_id: uuid.UUID, source_id: uuid.UUID) -> Source | None:
        record = await self._session.scalar(
            select(SourceRecord).where(
                SourceRecord.id == source_id,
                SourceRecord.project_id == project_id,
                SourceRecord.deleted_at.is_(None),
            )
        )
        return _to_domain(record) if record is not None else None

    async def get_by_project_and_file(
        self, project_id: uuid.UUID, file_id: uuid.UUID
    ) -> Source | None:
        record = await self._session.scalar(
            select(SourceRecord).where(
                SourceRecord.project_id == project_id,
                SourceRecord.file_id == file_id,
                SourceRecord.deleted_at.is_(None),
            )
        )
        return _to_domain(record) if record is not None else None

    async def list(
        self, project_id: uuid.UUID, limit: int, offset: int
    ) -> tuple[list[Source], int]:
        total = await self.count(project_id)
        result = await self._session.execute(
            select(SourceRecord)
            .where(SourceRecord.project_id == project_id, SourceRecord.deleted_at.is_(None))
            .order_by(SourceRecord.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        records = result.scalars().all()
        return [_to_domain(record) for record in records], total

    async def list_all(self, project_id: uuid.UUID) -> list[Source]:
        result = await self._session.execute(
            select(SourceRecord)
            .where(SourceRecord.project_id == project_id, SourceRecord.deleted_at.is_(None))
            .order_by(SourceRecord.created_at.desc())
        )
        return [_to_domain(record) for record in result.scalars().all()]

    async def count(self, project_id: uuid.UUID) -> int:
        total = await self._session.scalar(
            select(func.count())
            .select_from(SourceRecord)
            .where(SourceRecord.project_id == project_id, SourceRecord.deleted_at.is_(None))
        )
        return int(total or 0)

    async def lock_statuses(self, project_id: uuid.UUID, source_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, BibStatus]:
        """The record status of each live source of `source_ids`, its row locked until the
        transaction ends (Postgres), so a job cannot store a record between this read and the
        caller's write (issue #375: an import that checks what the author saw)."""
        ids = list(source_ids)
        if not ids:
            return {}
        query = select(SourceRecord.id, SourceRecord.bib_status).where(
            SourceRecord.project_id == project_id, SourceRecord.id.in_(ids), SourceRecord.deleted_at.is_(None)
        ).order_by(SourceRecord.id)  # one order for every locker
        if self._session.bind.dialect.name == "postgresql":
            query = query.with_for_update()
        return {row[0]: BibStatus(row[1]) for row in await self._session.execute(query)}

    async def update(self, source: Source, *, fields: Iterable[str] | None = None, commit: bool = True) -> Source:
        """Persist `source`; with `fields`, only those attributes (so a PATCH
        of one field never writes back a stale copy of the others, e.g. a
        bibliographic record a job stored meanwhile)."""
        record = await self._session.get(SourceRecord, source.id)
        if record is None:
            # The row disappeared between the caller's read and this write
            # (e.g. a concurrent hard delete) - a proper `NotFound` (404)
            # instead of a bare `AssertionError` (a 500 that, under
            # `python -O`, disappears entirely and lets the next line raise
            # a confusing `AttributeError` instead; issue #62).
            raise NotFound(f"source {source.id} does not exist")
        for name in _UPDATABLE if fields is None else fields:
            if name not in _UPDATABLE:
                raise ValueError(f"source field {name!r} cannot be updated")
            value = getattr(source, name)
            setattr(record, name, value.value if isinstance(value, BibStatus) else value)
        if commit:
            await self._session.commit()
        else:
            await self._session.flush()
        return _to_domain(record)

    async def confirm_bibliography(
        self, project_id: uuid.UUID, source_id: uuid.UUID, resolved_at: datetime
    ) -> bool:
        """`suggested` -> `manual`, only for the suggestion stored at
        `resolved_at` (compare-and-set); True when it changed."""
        outcome = await self._session.execute(
            update(SourceRecord)
            .where(
                SourceRecord.id == source_id,
                SourceRecord.project_id == project_id,
                SourceRecord.deleted_at.is_(None),
                SourceRecord.bib_status == BibStatus.suggested.value,
                SourceRecord.bib_resolved_at == resolved_at,
            )
            .values(bib_status=BibStatus.manual.value)
            .execution_options(synchronize_session=False)
        )
        await self._session.commit()
        return outcome.rowcount == 1

    async def set_locator_count(self, project_id: uuid.UUID, source_id: uuid.UUID, count: int | None) -> None:
        """The file's page (slide) count, as the bibliography job read it."""
        await self._session.execute(
            update(SourceRecord)
            .where(SourceRecord.id == source_id, SourceRecord.project_id == project_id)
            .values(locator_count=count)
            .execution_options(synchronize_session=False)
        )
        await self._session.commit()

    async def store_resolved_bibliography(
        self,
        project_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        record: dict[str, Any] | None,
        status: BibStatus,
        bib_source: str | None,
        legacy: dict[str, str | None],
    ) -> bool:
        """Store a resolver result on a live source unless its record is
        `manual` (a user's record is never overwritten by a job), and never
        replace a record with none: compare-and-set in one `UPDATE`, so a
        user's edit that lands while the job runs always wins. `legacy`
        fills `authors`/`year`/`doi`/`url` from the record only where they
        are empty (never over what a user typed). True when the row was
        written."""
        conditions = [
            SourceRecord.id == source_id,
            SourceRecord.project_id == project_id,
            SourceRecord.deleted_at.is_(None),
            SourceRecord.bib_status != BibStatus.manual.value,
        ]
        if record is None:
            conditions.append(SourceRecord.bib_record.is_(None))
        outcome = await self._session.execute(
            update(SourceRecord)
            .where(*conditions)
            .values(
                bib_record=record,
                bib_status=status.value,
                bib_source=bib_source,
                # Written from here, not the DB clock: it is the version a
                # confirm compares against, so it must round-trip exactly.
                bib_resolved_at=datetime.now(timezone.utc),
                **{
                    column: case(
                        (or_(getattr(SourceRecord, column).is_(None), getattr(SourceRecord, column) == ""), value),
                        else_=getattr(SourceRecord, column),
                    )
                    for column, value in legacy.items()
                },
            )
            .execution_options(synchronize_session=False)
        )
        await self._session.commit()
        return outcome.rowcount == 1
