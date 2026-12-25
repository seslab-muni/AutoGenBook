from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.errors import Conflict, NotFound
from api.domain.models import AccountSummary, User
from api.infrastructure.db.models import ProjectRecord, UserRecord


def _as_aware_utc(value: datetime) -> datetime:
    # SQLite drops tzinfo on round-trip (unlike Postgres); re-attach it, same
    # as every other repository in this package.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _to_domain(record: UserRecord) -> User:
    return User(
        id=record.id,
        email=record.email,
        display_name=record.display_name,
        password_hash=record.password_hash,
        is_active=record.is_active,
        password_changed_at=_as_aware_utc(record.password_changed_at),
        created_at=_as_aware_utc(record.created_at),
        updated_at=_as_aware_utc(record.updated_at),
        llm_api_key_encrypted=record.llm_api_key_encrypted,
        llm_api_key_last4=record.llm_api_key_last4,
        llm_api_key_updated_at=(
            _as_aware_utc(record.llm_api_key_updated_at)
            if record.llm_api_key_updated_at is not None
            else None
        ),
        is_admin=record.is_admin,
    )


class SqlAlchemyUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_email(self, email: str) -> User | None:
        record = await self._session.scalar(
            select(UserRecord).where(UserRecord.email == email.strip().lower())
        )
        return _to_domain(record) if record is not None else None

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        record = await self._session.get(UserRecord, user_id)
        return _to_domain(record) if record is not None else None

    async def add_new(self, user: User, *, commit: bool = True) -> User:
        """`add`, answering `409 account_exists` when the e-mail was taken meanwhile. With
        `commit=False` the row is only flushed, for the caller's own commit."""
        try:
            return await self.add(user, commit=commit)
        except IntegrityError:
            await self._session.rollback()
            raise Conflict("an account with this e-mail exists", code="account_exists") from None

    async def add(self, user: User, *, commit: bool = True) -> User:
        record = UserRecord(
            id=user.id,
            email=user.email.strip().lower(),
            display_name=user.display_name,
            password_hash=user.password_hash,
            is_active=user.is_active,
            password_changed_at=user.password_changed_at,
            created_at=user.created_at,
            updated_at=user.updated_at,
        )
        self._session.add(record)
        if commit:
            await self._session.commit()
            await self._session.refresh(record)
        else:
            await self._session.flush()
        return _to_domain(record)

    async def update_password(self, user_id: uuid.UUID, password_hash: str) -> User:
        record = await self._session.get(UserRecord, user_id)
        if record is None:
            raise NotFound(f"user {user_id} does not exist")
        now = datetime.now(timezone.utc)
        record.password_hash = password_hash
        # Bumping this invalidates every token issued before now - see
        # `AuthService.verify_token`'s `pca` check.
        record.password_changed_at = now
        record.updated_at = now
        await self._session.commit()
        await self._session.refresh(record)
        return _to_domain(record)

    async def set_active(self, user_id: uuid.UUID, is_active: bool) -> User:
        record = await self._session.get(UserRecord, user_id)
        if record is None:
            raise NotFound(f"user {user_id} does not exist")
        now = datetime.now(timezone.utc)
        record.is_active = is_active
        record.updated_at = now
        if not is_active:
            # Issue #348: the sessions end for good - reactivating must not bring back a cookie
            # issued before (a stolen one is often why an account is deactivated).
            record.password_changed_at = now
        await self._session.commit()
        await self._session.refresh(record)
        return _to_domain(record)

    async def set_llm_api_key(self, user_id: uuid.UUID, encrypted: str, last4: str) -> User:
        record = await self._session.get(UserRecord, user_id)
        if record is None:
            raise NotFound(f"user {user_id} does not exist")
        now = datetime.now(timezone.utc)
        record.llm_api_key_encrypted = encrypted
        record.llm_api_key_last4 = last4
        record.llm_api_key_updated_at = now
        record.updated_at = now
        await self._session.commit()
        await self._session.refresh(record)
        return _to_domain(record)

    async def clear_llm_api_key(self, user_id: uuid.UUID) -> User:
        record = await self._session.get(UserRecord, user_id)
        if record is None:
            raise NotFound(f"user {user_id} does not exist")
        record.llm_api_key_encrypted = None
        record.llm_api_key_last4 = None
        record.llm_api_key_updated_at = None
        record.updated_at = datetime.now(timezone.utc)
        await self._session.commit()
        await self._session.refresh(record)
        return _to_domain(record)

    async def list(self) -> list[User]:
        result = await self._session.execute(select(UserRecord).order_by(UserRecord.email))
        return [_to_domain(record) for record in result.scalars().all()]

    async def set_admin(self, user_id: uuid.UUID, is_admin: bool) -> User:
        record = await self._session.get(UserRecord, user_id)
        if record is None:
            raise NotFound(f"user {user_id} does not exist")
        record.is_admin = is_admin
        record.updated_at = datetime.now(timezone.utc)
        await self._session.commit()
        await self._session.refresh(record)
        return _to_domain(record)

    async def summaries(self) -> list[AccountSummary]:
        """Every account for the accounts screen, with how many live projects it owns, in
        one query; whether an LLM key is stored, never the key."""
        owned = (
            select(ProjectRecord.owner_id.label("owner_id"), func.count().label("owned"))
            .where(ProjectRecord.deleted_at.is_(None))
            .group_by(ProjectRecord.owner_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(UserRecord, func.coalesce(owned.c.owned, 0))
            .outerjoin(owned, owned.c.owner_id == UserRecord.id)
            .order_by(UserRecord.display_name, UserRecord.email)
        )
        return [
            AccountSummary(
                id=record.id,
                email=record.email,
                display_name=record.display_name,
                is_active=record.is_active,
                is_admin=record.is_admin,
                has_llm_key=record.llm_api_key_encrypted is not None,
                owned_projects=int(count),
                created_at=_as_aware_utc(record.created_at),
            )
            for record, count in rows.all()
        ]
