"""One-time links (issue #348): `account_tokens` rows, found by the hash of their token."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.domain.models import AccountToken, AccountTokenKind, ProjectRole
from api.infrastructure.db.models import AccountTokenRecord


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _to_domain(record: AccountTokenRecord) -> AccountToken:
    return AccountToken(
        id=record.id,
        kind=AccountTokenKind(record.kind),
        email=record.email,
        user_id=record.user_id,
        project_id=record.project_id,
        role=ProjectRole(record.role) if record.role else None,
        created_by=record.created_by,
        created_at=_aware(record.created_at),  # type: ignore[arg-type]
        expires_at=_aware(record.expires_at),  # type: ignore[arg-type]
        used_at=_aware(record.used_at),
        revoked_at=_aware(record.revoked_at),
    )


_PENDING = and_(AccountTokenRecord.used_at.is_(None), AccountTokenRecord.revoked_at.is_(None))


class SqlAlchemyAccountTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        *,
        kind: AccountTokenKind,
        token_hash: str,
        email: str,
        expires_at: datetime,
        created_by: uuid.UUID | None,
        user_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
        role: ProjectRole | None = None,
        commit: bool = True,
    ) -> AccountToken:
        record = AccountTokenRecord(
            id=uuid.uuid4(),
            kind=kind.value,
            token_hash=token_hash,
            email=email,
            user_id=user_id,
            project_id=project_id,
            role=role.value if role else None,
            created_by=created_by,
            created_at=datetime.now(timezone.utc),
            expires_at=expires_at,
        )
        self._session.add(record)
        if commit:
            await self._session.commit()
        else:
            await self._session.flush()
        return _to_domain(record)

    async def by_hash(self, token_hash: str) -> AccountToken | None:
        record = await self._session.scalar(
            select(AccountTokenRecord).where(AccountTokenRecord.token_hash == token_hash)
        )
        return _to_domain(record) if record is not None else None

    async def revoke_pending(
        self,
        *,
        kind: AccountTokenKind,
        user_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
        email: str | None = None,
        commit: bool = True,
    ) -> int:
        """Revoke the still-usable links of a kind, for an account or a project's e-mail."""
        statement = update(AccountTokenRecord).where(AccountTokenRecord.kind == kind.value, _PENDING)
        if user_id is not None:
            statement = statement.where(AccountTokenRecord.user_id == user_id)
        if project_id is not None:
            statement = statement.where(AccountTokenRecord.project_id == project_id)
        if email is not None:
            statement = statement.where(AccountTokenRecord.email == email)
        result = await self._session.execute(statement.values(revoked_at=datetime.now(timezone.utc)))
        if commit:
            await self._session.commit()
        return result.rowcount

    async def mark_used(self, token_id: uuid.UUID, *, commit: bool = True) -> bool:
        """Compare-and-set: True only for the one request that uses a still-usable link."""
        now = datetime.now(timezone.utc)
        result = await self._session.execute(
            update(AccountTokenRecord)
            .where(
                AccountTokenRecord.id == token_id,
                _PENDING,
                AccountTokenRecord.expires_at > now,
            )
            .values(used_at=now)
        )
        if commit:
            await self._session.commit()
        return result.rowcount == 1

    async def pending_invites(self, project_id: uuid.UUID) -> list[AccountToken]:
        """The project's invites that can still be used, newest first."""
        rows = await self._session.scalars(
            select(AccountTokenRecord)
            .where(
                AccountTokenRecord.kind == AccountTokenKind.invite.value,
                AccountTokenRecord.project_id == project_id,
                _PENDING,
                AccountTokenRecord.expires_at > datetime.now(timezone.utc),
            )
            .order_by(AccountTokenRecord.created_at.desc())
        )
        return [_to_domain(record) for record in rows.all()]

    async def revoke(self, token_id: uuid.UUID, *, project_id: uuid.UUID) -> bool:
        """Revoke one of the project's pending invites; False when there is none."""
        result = await self._session.execute(
            update(AccountTokenRecord)
            .where(
                AccountTokenRecord.id == token_id,
                AccountTokenRecord.project_id == project_id,
                AccountTokenRecord.kind == AccountTokenKind.invite.value,
                _PENDING,
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )
        await self._session.commit()
        return result.rowcount == 1

    async def commit(self) -> None:
        await self._session.commit()
