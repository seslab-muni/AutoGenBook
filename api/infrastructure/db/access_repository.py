"""The reads access decisions need (issue #341): a user's role in a live
project, and the project an id belongs to."""

from __future__ import annotations

import uuid

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.domain.models import File, ProjectRole
from api.infrastructure.db.models import (
    NodeCommentRecord,
    ProjectMemberRecord,
    ProjectRecord,
    RunArtifactRecord,
    RunRecord,
    SourceRecord,
)


def readable_by(user_id: uuid.UUID):
    """`ProjectRecord`'s live rows `user_id` owns or is a live member of."""
    return and_(
        ProjectRecord.deleted_at.is_(None),
        or_(
            ProjectRecord.owner_id == user_id,
            exists().where(
                ProjectMemberRecord.project_id == ProjectRecord.id,
                ProjectMemberRecord.user_id == user_id,
                ProjectMemberRecord.deleted_at.is_(None),
            ),
        ),
    )


class SqlAlchemyAccessRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def role(self, user_id: uuid.UUID, project_id: uuid.UUID) -> ProjectRole | None:
        row = (
            await self._session.execute(
                select(ProjectRecord.owner_id, ProjectMemberRecord.role)
                .outerjoin(
                    ProjectMemberRecord,
                    and_(
                        ProjectMemberRecord.project_id == ProjectRecord.id,
                        ProjectMemberRecord.user_id == user_id,
                        ProjectMemberRecord.deleted_at.is_(None),
                    ),
                )
                .where(ProjectRecord.id == project_id, ProjectRecord.deleted_at.is_(None))
            )
        ).first()
        if row is None:
            return None
        owner_id, member_role = row
        if owner_id == user_id:
            return ProjectRole.owner
        return ProjectRole(member_role) if member_role is not None else None

    async def project_exists(self, project_id: uuid.UUID) -> bool:
        return (
            await self._session.scalar(
                select(ProjectRecord.id).where(
                    ProjectRecord.id == project_id, ProjectRecord.deleted_at.is_(None)
                )
            )
        ) is not None

    async def project_of_run(self, run_id: uuid.UUID) -> uuid.UUID | None:
        return await self._session.scalar(select(RunRecord.project_id).where(RunRecord.id == run_id))

    async def project_of_comment(self, comment_id: uuid.UUID) -> uuid.UUID | None:
        """The project of a live card (comment, suggestion or review issue)."""
        return await self._session.scalar(
            select(NodeCommentRecord.project_id).where(
                NodeCommentRecord.id == comment_id, NodeCommentRecord.deleted_at.is_(None)
            )
        )

    async def file_uploader(self, file_id: uuid.UUID) -> tuple[bool, uuid.UUID | None]:
        """Whether the file exists, and who uploaded it."""
        row = (await self._session.execute(select(File.uploaded_by).where(File.id == file_id))).first()
        return (row is not None, row[0] if row is not None else None)

    async def file_readable_through_project(self, user_id: uuid.UUID, file_id: uuid.UUID) -> bool:
        """Whether a project `user_id` can read holds the file: as a live
        source, or as an artifact of one of its runs."""
        as_source = exists().where(
            SourceRecord.file_id == file_id,
            SourceRecord.deleted_at.is_(None),
            SourceRecord.project_id == ProjectRecord.id,
        )
        as_artifact = exists().where(
            RunArtifactRecord.file_id == file_id,
            RunArtifactRecord.run_id == RunRecord.id,
            RunRecord.project_id == ProjectRecord.id,
        )
        found = await self._session.scalar(
            select(ProjectRecord.id).where(readable_by(user_id), or_(as_source, as_artifact)).limit(1)
        )
        return found is not None
