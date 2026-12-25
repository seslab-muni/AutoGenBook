"""In-app notifications (issue #383): `notifications` rows, and the reads that decide who
gets one."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone

from sqlalchemy import and_, delete, null, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from api.domain.models import (
    CommentStatus,
    NewNotification,
    Notification,
    NotificationKind,
    ProjectRole,
)
from api.infrastructure.db.models import (
    NodeCommentRecord,
    NotificationRecord,
    OutlineNodeRecord,
    ProjectMemberRecord,
    ProjectRecord,
    RunRecord,
    SectionVersionRecord,
    UserRecord,
)


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _uuid(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _same(column, value):  # noqa: ANN001, ANN202 - a column and the value it must hold
    return column.is_(None) if value is None else column == value


# Comments one folded line remembers (the newest); its count stops there.
MAX_FOLDED = 50


class SqlAlchemyNotificationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        notifications: Sequence[NewNotification],
        *,
        coalesce: bool,
        keep_per_user: int,
        since: datetime,
    ) -> None:
        """Store `notifications` and commit. With `coalesce` (comments only), one whose recipient
        has an unread row of the same kind, section and actor, created after `since`, moves that
        row to the top instead and adds its comment to the row's `payload.commentIds` (the read
        counts and shows only the ones still there): five replies from one person in one
        section are one line. Then each recipient keeps its `keep_per_user` newest rows."""
        if not notifications:
            return
        now = datetime.now(timezone.utc)
        for item in notifications:
            existing = None
            if coalesce:
                existing = await self._session.scalar(
                    select(NotificationRecord)
                    .where(
                        NotificationRecord.user_id == item.user_id,
                        NotificationRecord.kind == item.kind.value,
                        NotificationRecord.read_at.is_(None),
                        NotificationRecord.created_at > since,
                        _same(NotificationRecord.project_id, item.project_id),
                        _same(NotificationRecord.node_id, item.node_id),
                        _same(NotificationRecord.actor_id, item.actor_id),
                    )
                    .order_by(NotificationRecord.created_at.desc())
                    .limit(1)
                )
            if existing is not None:
                folded = list((existing.payload or {}).get("commentIds") or [])
                if not folded and existing.comment_id is not None:
                    folded = [str(existing.comment_id)]
                folded = [*folded, str(item.comment_id)][-MAX_FOLDED:]
                existing.payload = {**(existing.payload or {}), **item.payload, "commentIds": folded}
                existing.comment_id = item.comment_id
                existing.created_at = now
                continue
            self._session.add(
                NotificationRecord(
                    id=uuid.uuid4(),
                    user_id=item.user_id,
                    kind=item.kind.value,
                    project_id=item.project_id,
                    actor_id=item.actor_id,
                    node_id=item.node_id,
                    comment_id=item.comment_id,
                    run_id=item.run_id,
                    payload=(
                        {**item.payload, "commentIds": [str(item.comment_id)]}
                        if coalesce and item.comment_id is not None
                        else dict(item.payload)
                    ),
                    created_at=now,
                )
            )
        await self._session.flush()
        # A fixed order, so two fan-outs pruning the same people cannot deadlock.
        for user_id in sorted({item.user_id for item in notifications}, key=str):
            newest = (
                select(NotificationRecord.id)
                .where(NotificationRecord.user_id == user_id)
                .order_by(NotificationRecord.created_at.desc(), NotificationRecord.id.desc())
                .limit(keep_per_user)
            )
            await self._session.execute(
                delete(NotificationRecord).where(
                    NotificationRecord.user_id == user_id, NotificationRecord.id.not_in(newest)
                )
            )
        await self._session.commit()

    async def list_for(
        self, user_id: uuid.UUID, *, unread_only: bool, since: datetime, bodies: bool = True
    ) -> list[Notification]:
        """The user's rows created after `since`, newest first, each with what the read joins in:
        the user's role in the live project now, the section's title and whether it is live,
        the comment's state and text, whether the run exists, the actor's name."""
        member = aliased(ProjectMemberRecord)
        actor = aliased(UserRecord)
        conditions = [NotificationRecord.user_id == user_id, NotificationRecord.created_at > since]
        if unread_only:
            conditions.append(NotificationRecord.read_at.is_(None))
        rows = (
            await self._session.execute(
                select(
                    NotificationRecord,
                    ProjectRecord.owner_id,
                    ProjectRecord.deleted_at,
                    ProjectRecord.title,
                    member.role,
                    OutlineNodeRecord.title,
                    OutlineNodeRecord.deleted_at,
                    NodeCommentRecord.deleted_at,
                    NodeCommentRecord.status,
                    NodeCommentRecord.body_markdown if bodies else null(),
                    RunRecord.id,
                    actor.display_name,
                )
                .outerjoin(ProjectRecord, ProjectRecord.id == NotificationRecord.project_id)
                .outerjoin(
                    member,
                    and_(
                        member.project_id == NotificationRecord.project_id,
                        member.user_id == user_id,
                        member.deleted_at.is_(None),
                    ),
                )
                .outerjoin(OutlineNodeRecord, OutlineNodeRecord.id == NotificationRecord.node_id)
                .outerjoin(NodeCommentRecord, NodeCommentRecord.id == NotificationRecord.comment_id)
                .outerjoin(RunRecord, RunRecord.id == NotificationRecord.run_id)
                .outerjoin(actor, actor.id == NotificationRecord.actor_id)
                .where(*conditions)
                .order_by(NotificationRecord.created_at.desc(), NotificationRecord.id.desc())
            )
        ).all()
        result: list[Notification] = []
        for (
            record,
            owner_id,
            project_deleted,
            project_title,
            member_role,
            node_title,
            node_deleted,
            comment_deleted,
            comment_status,
            comment_body,
            run_id,
            actor_name,
        ) in rows:
            role: ProjectRole | None = None
            if owner_id is not None and project_deleted is None:
                if owner_id == user_id:
                    role = ProjectRole.owner
                elif member_role is not None:
                    role = ProjectRole(member_role)
            result.append(
                Notification(
                    id=record.id,
                    user_id=record.user_id,
                    kind=NotificationKind(record.kind),
                    created_at=_aware(record.created_at),  # type: ignore[arg-type]
                    read_at=_aware(record.read_at),
                    project_id=record.project_id,
                    actor_id=record.actor_id,
                    node_id=record.node_id,
                    comment_id=record.comment_id,
                    run_id=record.run_id,
                    payload=dict(record.payload or {}),
                    role=role,
                    project_title=project_title if role is not None else None,
                    node_title=node_title,
                    node_live=record.node_id is not None and node_title is not None and node_deleted is None,
                    comment_live=(
                        record.comment_id is not None
                        and comment_status is not None
                        and comment_deleted is None
                    ),
                    comment_status=CommentStatus(comment_status) if comment_status is not None else None,
                    comment_body=comment_body,
                    run_live=run_id is not None,
                    actor_name=actor_name,
                )
            )
        await self._resolve_folded(result, bodies=bodies)
        return result

    async def _resolve_folded(self, rows: list[Notification], *, bodies: bool) -> None:
        """A folded line stands for the comments of `payload.commentIds` still there: it points
        at the newest of them, quotes it and counts them; with none left it is gone."""
        folded = {r.id: [i for i in map(_uuid, r.payload.get("commentIds") or []) if i] for r in rows}
        wanted = {i for ids in folded.values() for i in ids}
        if not wanted:
            return
        live = {
            row[0]: row[1]
            for row in await self._session.execute(
                select(
                    NodeCommentRecord.id,
                    NodeCommentRecord.body_markdown if bodies else null(),
                ).where(NodeCommentRecord.id.in_(wanted), NodeCommentRecord.deleted_at.is_(None))
            )
        }
        for row in rows:
            ids = [i for i in folded.get(row.id, []) if i in live]
            if not folded.get(row.id):
                continue
            row.payload = {k: v for k, v in row.payload.items() if k != "commentIds"} | {"count": len(ids) or 1}
            if not ids:
                row.comment_live = False
                continue
            row.comment_id, row.comment_body, row.comment_live = ids[-1], live[ids[-1]], True

    async def mark_read(
        self, user_id: uuid.UUID, ids: Sequence[uuid.UUID] | None, *, read: bool
    ) -> int:
        conditions = [NotificationRecord.user_id == user_id]
        if ids is not None:
            conditions.append(NotificationRecord.id.in_(list(ids)))
        conditions.append(
            NotificationRecord.read_at.is_(None) if read else NotificationRecord.read_at.is_not(None)
        )
        result = await self._session.execute(
            update(NotificationRecord)
            .where(*conditions)
            .values(read_at=datetime.now(timezone.utc) if read else None)
        )
        await self._session.commit()
        return int(result.rowcount or 0)

    async def prune(self, before: datetime) -> int:
        result = await self._session.execute(
            delete(NotificationRecord).where(NotificationRecord.created_at < before)
        )
        await self._session.commit()
        return int(result.rowcount or 0)

    async def owner_of(self, project_id: uuid.UUID) -> uuid.UUID | None:
        return await self._session.scalar(
            select(ProjectRecord.owner_id).where(
                ProjectRecord.id == project_id, ProjectRecord.deleted_at.is_(None)
            )
        )

    async def roles(
        self, project_id: uuid.UUID, user_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, ProjectRole]:
        wanted = set(user_ids)
        if not wanted:
            return {}
        owner_id = await self.owner_of(project_id)
        if owner_id is None:
            return {}
        roles: dict[uuid.UUID, ProjectRole] = {}
        rows = await self._session.execute(
            select(ProjectMemberRecord.user_id, ProjectMemberRecord.role).where(
                ProjectMemberRecord.project_id == project_id,
                ProjectMemberRecord.user_id.in_(wanted),
                ProjectMemberRecord.deleted_at.is_(None),
            )
        )
        for member_id, role in rows:
            roles[member_id] = ProjectRole(role)
        if owner_id in wanted:
            roles[owner_id] = ProjectRole.owner
        return roles

    async def thread_people(self, thread_id: uuid.UUID) -> set[uuid.UUID]:
        rows = await self._session.scalars(
            select(NodeCommentRecord.author_id).where(
                NodeCommentRecord.thread_id == thread_id,
                NodeCommentRecord.deleted_at.is_(None),
                NodeCommentRecord.author_id.is_not(None),
            )
        )
        return set(rows)

    async def section_writers(self, node_id: uuid.UUID) -> set[uuid.UUID]:
        rows = await self._session.scalars(
            select(SectionVersionRecord.author_id)
            .where(
                SectionVersionRecord.node_id == node_id,
                SectionVersionRecord.deleted_at.is_(None),
                SectionVersionRecord.author_id.is_not(None),
            )
            .distinct()
        )
        return set(rows)

    async def rollback(self) -> None:
        await self._session.rollback()
