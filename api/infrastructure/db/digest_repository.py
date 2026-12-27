"""Chapter digests and their history (issue #449): `chapter_digests`, `chapter_digest_versions`."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.domain.models import ChapterDigest, ChapterDigestVersion, DigestOrigin, DigestVersionKind
from api.infrastructure.db.models import ChapterDigestRecord, ChapterDigestVersionRecord, OutlineNodeRecord, UserRecord


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _digest(record: ChapterDigestRecord, name: str | None = None) -> ChapterDigest:
    return ChapterDigest(
        id=record.id,
        project_id=record.project_id,
        node_id=record.node_id,
        summary=record.summary or "",
        terms=[dict(t) for t in record.terms or [] if isinstance(t, dict)],
        origin=DigestOrigin(record.origin),
        edited_by=record.edited_by,
        edited_at=_aware(record.edited_at),
        basis=record.basis or "",
        checks=dict(record.checks or {}),
        run_id=record.run_id,
        created_at=_aware(record.created_at),  # type: ignore[arg-type]
        updated_at=_aware(record.updated_at),  # type: ignore[arg-type]
        deleted_at=_aware(record.deleted_at),
        edited_by_name=name,
    )


def _version(record: ChapterDigestVersionRecord, name: str | None = None) -> ChapterDigestVersion:
    return ChapterDigestVersion(
        id=record.id,
        digest_id=record.digest_id,
        project_id=record.project_id,
        kind=DigestVersionKind(record.kind),
        origin=DigestOrigin(record.origin),
        summary=record.summary or "",
        terms=[dict(t) for t in record.terms or [] if isinstance(t, dict)],
        author_id=record.author_id,
        run_id=record.run_id,
        edit_session=record.edit_session,
        created_at=_aware(record.created_at),  # type: ignore[arg-type]
        updated_at=_aware(record.updated_at),  # type: ignore[arg-type]
        author_name=name,
        basis=record.basis or "",
        checks=dict(record.checks or {}),
    )


class SqlAlchemyDigestRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self, project_id: uuid.UUID) -> list[ChapterDigest]:
        """The project's live digests of live nodes (whoever edited each one last named)."""
        rows = await self._session.execute(
            select(ChapterDigestRecord, UserRecord.display_name)
            .join(OutlineNodeRecord, OutlineNodeRecord.id == ChapterDigestRecord.node_id)
            .outerjoin(UserRecord, UserRecord.id == ChapterDigestRecord.edited_by)
            .where(
                ChapterDigestRecord.project_id == project_id,
                ChapterDigestRecord.deleted_at.is_(None),
                OutlineNodeRecord.deleted_at.is_(None),
            )
            .order_by(ChapterDigestRecord.created_at, ChapterDigestRecord.id)
        )
        return [_digest(record, name) for record, name in rows.all()]

    async def get_by_node(self, node_id: uuid.UUID) -> ChapterDigest | None:
        row = (
            await self._session.execute(
                select(ChapterDigestRecord, UserRecord.display_name)
                .outerjoin(UserRecord, UserRecord.id == ChapterDigestRecord.edited_by)
                .where(ChapterDigestRecord.node_id == node_id, ChapterDigestRecord.deleted_at.is_(None))
            )
        ).first()
        return _digest(row[0], row[1]) if row is not None else None

    async def get_by_node_for_update(self, node_id: uuid.UUID) -> ChapterDigest | None:
        """The chapter's live digest, its row locked until the transaction ends (Postgres): a
        check of its hash or origin and the write after it see the same row."""
        record = await self._session.scalar(
            select(ChapterDigestRecord)
            .where(ChapterDigestRecord.node_id == node_id, ChapterDigestRecord.deleted_at.is_(None))
            .with_for_update()
        )
        return _digest(record) if record is not None else None

    async def add(self, digest: ChapterDigest) -> ChapterDigest:
        self._session.add(
            ChapterDigestRecord(
                id=digest.id, project_id=digest.project_id, node_id=digest.node_id, summary=digest.summary,
                terms=digest.terms, origin=digest.origin.value, edited_by=digest.edited_by, edited_at=digest.edited_at,
                basis=digest.basis, checks=digest.checks, run_id=digest.run_id,
                created_at=digest.created_at, updated_at=digest.updated_at,
            )
        )
        await self._session.flush()
        return digest

    async def update(self, digest_id: uuid.UUID, values: dict[str, Any]) -> None:
        values = {k: (v.value if isinstance(v, DigestOrigin) else v) for k, v in values.items()}
        await self._session.execute(
            update(ChapterDigestRecord).where(ChapterDigestRecord.id == digest_id).values(**values)
        )
        await self._session.flush()

    async def versions(self, digest_id: uuid.UUID) -> list[ChapterDigestVersion]:
        """Newest first."""
        rows = await self._session.execute(
            select(ChapterDigestVersionRecord, UserRecord.display_name)
            .outerjoin(UserRecord, UserRecord.id == ChapterDigestVersionRecord.author_id)
            .where(ChapterDigestVersionRecord.digest_id == digest_id)
            .order_by(ChapterDigestVersionRecord.created_at.desc(), ChapterDigestVersionRecord.id)
        )
        return [_version(record, name) for record, name in rows.all()]

    async def versions_of(self, digest_ids: Iterable[uuid.UUID]) -> list[ChapterDigestVersion]:
        """Every version of these digests, oldest first."""
        ids = list(digest_ids)
        if not ids:
            return []
        rows = await self._session.execute(
            select(ChapterDigestVersionRecord, UserRecord.display_name)
            .outerjoin(UserRecord, UserRecord.id == ChapterDigestVersionRecord.author_id)
            .where(ChapterDigestVersionRecord.digest_id.in_(ids))
            .order_by(ChapterDigestVersionRecord.created_at, ChapterDigestVersionRecord.id)
        )
        return [_version(record, name) for record, name in rows.all()]

    async def add_version(self, version: ChapterDigestVersion) -> None:
        self._session.add(
            ChapterDigestVersionRecord(
                id=version.id, digest_id=version.digest_id, project_id=version.project_id, kind=version.kind.value,
                origin=version.origin.value, summary=version.summary, terms=version.terms, author_id=version.author_id,
                run_id=version.run_id, edit_session=version.edit_session, basis=version.basis, checks=version.checks,
                created_at=version.created_at, updated_at=version.updated_at,
            )
        )
        await self._session.flush()

    async def update_version(self, version_id: uuid.UUID, *, summary: str, terms: list[dict[str, Any]], at: datetime) -> None:
        await self._session.execute(
            update(ChapterDigestVersionRecord)
            .where(ChapterDigestVersionRecord.id == version_id)
            .values(summary=summary, terms=terms, updated_at=at)
        )
        await self._session.flush()

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()
