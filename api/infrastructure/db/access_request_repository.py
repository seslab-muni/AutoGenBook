"""Requests for an account from the public page (issue #355): `access_requests` rows."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.domain.models import AccessRequest, AccessRequestStatus
from api.domain.ports import AddOutcome
from api.infrastructure.db.models import AccessRequestRecord


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _to_domain(record: AccessRequestRecord) -> AccessRequest:
    return AccessRequest(
        id=record.id,
        email=record.email,
        display_name=record.display_name,
        note=record.note,
        status=AccessRequestStatus(record.status),
        created_at=_aware(record.created_at),  # type: ignore[arg-type]
        decided_at=_aware(record.decided_at),
        decided_by=record.decided_by,
        user_id=record.user_id,
    )


_NEW = AccessRequestRecord.status == AccessRequestStatus.new.value
# The key of the Postgres advisory lock that serialises `add` (any constant of our own).
_ADD_LOCK = 355_001


class SqlAlchemyAccessRequestRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        *,
        email: str,
        display_name: str,
        note: str | None,
        source: str,
        max_kept: int,
        max_per_source: int,
    ) -> AddOutcome:
        """A `new` request, unless the address has one waiting, the sender has `max_per_source`
        waiting, or `max_kept` requests (new or dismissed) are kept already. Checked and inserted
        under one lock on Postgres, so simultaneous requests cannot overshoot the caps (the unique
        index backs the per-address rule anywhere)."""
        try:
            if self._session.bind.dialect.name == "postgresql":
                await self._session.execute(select(func.pg_advisory_xact_lock(_ADD_LOCK)))
            if await self._session.scalar(
                select(AccessRequestRecord.id).where(_NEW, AccessRequestRecord.email == email).limit(1)
            ) is not None:
                return "waiting"
            if (await self._count(_NEW, AccessRequestRecord.source == source)) >= max_per_source:
                return "source_full"
            if (await self._count(AccessRequestRecord.status != AccessRequestStatus.approved.value)) >= max_kept:
                return "full"
            self._session.add(
                AccessRequestRecord(
                    id=uuid.uuid4(),
                    email=email,
                    display_name=display_name,
                    note=note,
                    status=AccessRequestStatus.new.value,
                    created_at=datetime.now(timezone.utc),
                    source=source,
                )
            )
            await self._session.commit()
            return "stored"
        except IntegrityError:
            await self._session.rollback()
            return "waiting"
        finally:
            if self._session.in_transaction():
                await self._session.rollback()

    async def _count(self, *conditions: ColumnElement[bool]) -> int:
        return int(await self._session.scalar(select(func.count()).where(*conditions)) or 0)

    async def delete_all(self, statuses: set[AccessRequestStatus]) -> int:
        """Delete every request with one of `statuses` (never `approved`); how many went."""
        if AccessRequestStatus.approved in statuses:
            raise ValueError("approved requests stay")
        result = await self._session.execute(
            delete(AccessRequestRecord).where(AccessRequestRecord.status.in_([s.value for s in statuses]))
        )
        await self._session.commit()
        return int(result.rowcount or 0)

    async def list(self) -> list[AccessRequest]:
        """Every request, the new ones first, then newest first."""
        records = await self._session.scalars(
            select(AccessRequestRecord).order_by(
                (AccessRequestRecord.status != AccessRequestStatus.new.value),
                AccessRequestRecord.created_at.desc(),
                AccessRequestRecord.id,
            )
        )
        return [_to_domain(record) for record in records]

    async def list_new(self) -> list[AccessRequest]:
        """The requests still waiting for a decision, newest first (issue #383: what the
        administrators' notifications list, and the count on the Accounts entry)."""
        records = await self._session.scalars(
            select(AccessRequestRecord)
            .where(_NEW)
            .order_by(AccessRequestRecord.created_at.desc(), AccessRequestRecord.id)
        )
        return [_to_domain(record) for record in records]

    async def get_for_update(self, request_id: uuid.UUID) -> AccessRequest | None:
        record = await self._session.scalar(
            select(AccessRequestRecord).where(AccessRequestRecord.id == request_id).with_for_update()
        )
        return _to_domain(record) if record is not None else None

    async def decide(
        self,
        request_id: uuid.UUID,
        status: AccessRequestStatus,
        *,
        by: uuid.UUID,
        user_id: uuid.UUID | None = None,
        commit: bool = True,
    ) -> AccessRequest:
        record = await self._session.get(AccessRequestRecord, request_id)
        if record is None:
            raise LookupError(request_id)
        record.status = status.value
        record.decided_at = datetime.now(timezone.utc)
        record.decided_by = by
        record.user_id = user_id
        if commit:
            await self._session.commit()
            await self._session.refresh(record)
        else:
            await self._session.flush()
        return _to_domain(record)

    async def delete(self, request_id: uuid.UUID) -> None:
        await self._session.execute(delete(AccessRequestRecord).where(AccessRequestRecord.id == request_id))
        await self._session.commit()
