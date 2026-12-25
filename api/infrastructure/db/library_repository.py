"""Imported reference-library entries that no source is yet (issue #375): `library_entries`."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.domain.models import LibraryEntry
from api.infrastructure.db.models import LibraryEntryRecord


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _to_domain(record: LibraryEntryRecord) -> LibraryEntry:
    return LibraryEntry(
        id=record.id,
        project_id=record.project_id,
        record=dict(record.record or {}),
        created_by=record.created_by,
        created_at=_aware(record.created_at),  # type: ignore[arg-type]
        source_id=record.source_id,
        deleted_at=_aware(record.deleted_at),
    )


class SqlAlchemyLibraryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_project(self, project_id: uuid.UUID) -> None:
        """Serialise imports into one project until this transaction ends (Postgres), so two
        imports of the same file cannot both find an entry unlisted and list it twice."""
        if self._session.bind.dialect.name != "postgresql":
            return
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"library:{project_id}"}
        )

    async def list(self, project_id: uuid.UUID) -> list[LibraryEntry]:
        """The project's live entries, oldest first."""
        records = await self._session.scalars(
            select(LibraryEntryRecord)
            .where(LibraryEntryRecord.project_id == project_id, LibraryEntryRecord.deleted_at.is_(None))
            .order_by(LibraryEntryRecord.created_at, LibraryEntryRecord.id)
        )
        return [_to_domain(record) for record in records]

    async def get(self, project_id: uuid.UUID, entry_id: uuid.UUID) -> LibraryEntry | None:
        record = await self._session.scalar(
            select(LibraryEntryRecord).where(
                LibraryEntryRecord.id == entry_id,
                LibraryEntryRecord.project_id == project_id,
                LibraryEntryRecord.deleted_at.is_(None),
            )
        )
        return _to_domain(record) if record is not None else None

    async def add_many(
        self, project_id: uuid.UUID, records: Sequence[dict[str, Any]], *, created_by: uuid.UUID | None, commit: bool = True
    ) -> None:
        now = datetime.now(timezone.utc)
        for position, record in enumerate(records):
            # One microsecond apart: the list keeps the file's order.
            self._session.add(
                LibraryEntryRecord(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    record=record,
                    created_by=created_by,
                    created_at=now + timedelta(microseconds=position),
                )
            )
        if commit:
            await self._session.commit()
        else:
            await self._session.flush()

    async def remove(self, entry_id: uuid.UUID, *, source_id: uuid.UUID | None = None, commit: bool = True) -> bool:
        """Soft-delete a live entry (attached to `source_id`, or just removed); False when it was gone."""
        result = await self._session.execute(
            update(LibraryEntryRecord)
            .where(LibraryEntryRecord.id == entry_id, LibraryEntryRecord.deleted_at.is_(None))
            .values(deleted_at=datetime.now(timezone.utc), source_id=source_id)
        )
        if commit:
            await self._session.commit()
        return bool(result.rowcount)

    async def link(self, entry_id: uuid.UUID, source_id: uuid.UUID) -> None:
        """Name the source an attached (removed) entry became."""
        await self._session.execute(
            update(LibraryEntryRecord).where(LibraryEntryRecord.id == entry_id).values(source_id=source_id)
        )
        await self._session.commit()

    async def commit(self) -> None:
        await self._session.commit()
