"""Requests for an account from the public page (issue #355): `access_requests` rows."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.domain.models import AccessRequest, AccessRequestStatus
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


class SqlAlchemyAccessRequestRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def pending_count(self) -> int:
        return int(await self._session.scalar(select(func.count()).where(_NEW)) or 0)

    async def has_pending(self, email: str) -> bool:
        found = await self._session.scalar(
            select(AccessRequestRecord.id).where(_NEW, AccessRequestRecord.email == email).limit(1)
        )
        return found is not None

    async def add(self, *, email: str, display_name: str, note: str | None) -> bool:
        """A `new` request; False (nothing stored) when the address has one already - two
        simultaneous requests meet the unique index."""
        self._session.add(
            AccessRequestRecord(
                id=uuid.uuid4(),
                email=email,
                display_name=display_name,
                note=note,
                status=AccessRequestStatus.new.value,
                created_at=datetime.now(timezone.utc),
            )
        )
        try:
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            return False
        return True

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
