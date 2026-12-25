"""Project membership (issue #341): `project_members` rows and the owner column
they complement (`projects.owner_id`)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.errors import Conflict

from api.domain.models import ProjectMember, ProjectOwnership, ProjectRole
from api.infrastructure.db.models import ProjectMemberRecord, ProjectRecord, UserRecord


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


_LIVE = ProjectMemberRecord.deleted_at.is_(None)


def _conflict(exc: IntegrityError) -> Conflict:
    """A 409 for a write a concurrent one beat: the partial unique index (the
    account became a member meanwhile) or a foreign key (the project or account
    went away)."""
    if "uq_project_members_active" in str(exc.orig) or "UNIQUE" in str(exc.orig):
        return Conflict("that account is already a member", code="already_member")
    return Conflict("the project or the account changed meanwhile", code="membership_conflict")


class SqlAlchemyMemberRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _select(self):
        return select(ProjectMemberRecord, UserRecord).join(
            UserRecord, UserRecord.id == ProjectMemberRecord.user_id
        )

    @staticmethod
    def _to_domain(record: ProjectMemberRecord, user: UserRecord) -> ProjectMember:
        return ProjectMember(
            project_id=record.project_id,
            user_id=record.user_id,
            role=ProjectRole(record.role),
            email=user.email,
            display_name=user.display_name,
            is_active=user.is_active,
            added_by=record.added_by,
            created_at=_aware(record.created_at),
            updated_at=_aware(record.updated_at),
        )

    async def list(self, project_id: uuid.UUID) -> list[ProjectMember]:
        """The project's live members, oldest first."""
        rows = await self._session.execute(
            self._select()
            .where(ProjectMemberRecord.project_id == project_id, _LIVE)
            .order_by(ProjectMemberRecord.created_at, ProjectMemberRecord.id)
        )
        return [self._to_domain(record, user) for record, user in rows.all()]

    async def get(self, project_id: uuid.UUID, user_id: uuid.UUID) -> ProjectMember | None:
        row = (
            await self._session.execute(
                self._select().where(
                    ProjectMemberRecord.project_id == project_id,
                    ProjectMemberRecord.user_id == user_id,
                    _LIVE,
                )
            )
        ).first()
        return self._to_domain(*row) if row is not None else None

    async def add(
        self,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        role: ProjectRole,
        *,
        added_by: uuid.UUID | None,
        commit: bool = True,
    ) -> None:
        now = datetime.now(timezone.utc)
        self._session.add(
            ProjectMemberRecord(
                id=uuid.uuid4(),
                project_id=project_id,
                user_id=user_id,
                role=role.value,
                added_by=added_by,
                created_at=now,
                updated_at=now,
            )
        )
        if commit:
            try:
                await self._session.commit()
            except IntegrityError as exc:
                await self._session.rollback()
                raise _conflict(exc) from exc

    async def set_role(self, project_id: uuid.UUID, user_id: uuid.UUID, role: ProjectRole) -> bool:
        result = await self._session.execute(
            update(ProjectMemberRecord)
            .where(
                ProjectMemberRecord.project_id == project_id,
                ProjectMemberRecord.user_id == user_id,
                _LIVE,
            )
            .values(role=role.value, updated_at=datetime.now(timezone.utc))
        )
        await self._session.commit()
        return result.rowcount > 0

    async def remove(
        self,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        removed_by: uuid.UUID | None,
        commit: bool = True,
    ) -> bool:
        """Soft-delete the live row; False when there was none."""
        now = datetime.now(timezone.utc)
        result = await self._session.execute(
            update(ProjectMemberRecord)
            .where(
                ProjectMemberRecord.project_id == project_id,
                ProjectMemberRecord.user_id == user_id,
                _LIVE,
            )
            .values(deleted_at=now, updated_at=now, removed_by=removed_by)
        )
        if commit:
            await self._session.commit()
        return result.rowcount > 0

    async def transfer(
        self,
        project_id: uuid.UUID,
        new_owner_id: uuid.UUID,
        *,
        previous_owner_id: uuid.UUID | None,
        by: uuid.UUID | None,
    ) -> None:
        """One transaction: `new_owner_id` owns the project and is no longer a
        member; the previous owner, if any, becomes an editor."""
        await self.remove(project_id, new_owner_id, removed_by=by, commit=False)
        # Compare-and-set on the owner the caller read: a concurrent transfer loses with a 409.
        moved = await self._session.execute(
            update(ProjectRecord)
            .where(
                ProjectRecord.id == project_id,
                ProjectRecord.owner_id.is_not_distinct_from(previous_owner_id),
            )
            .values(owner_id=new_owner_id, updated_at=datetime.now(timezone.utc))
        )
        if moved.rowcount == 0:
            await self._session.rollback()
            raise Conflict("the project's owner changed meanwhile", code="owner_changed")
        if previous_owner_id is not None:
            await self.add(
                project_id, previous_owner_id, ProjectRole.editor, added_by=by, commit=False
            )
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise _conflict(exc) from exc

    async def ownership(self) -> list[ProjectOwnership]:
        """Every live project with its owner account (None when it has none),
        for the admin CLI."""
        rows = await self._session.execute(
            select(ProjectRecord.id, ProjectRecord.title, UserRecord.email, UserRecord.is_active)
            .outerjoin(UserRecord, UserRecord.id == ProjectRecord.owner_id)
            .where(ProjectRecord.deleted_at.is_(None))
            .order_by(ProjectRecord.created_at, ProjectRecord.id)
        )
        return [
            ProjectOwnership(project_id=pid, title=title, owner_email=email, owner_active=active)
            for pid, title, email, active in rows.all()
        ]
