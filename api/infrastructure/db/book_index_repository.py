"""Storage of the passage index behind search in the book (issue #292):
`book_index_state`, `book_passages`, `book_passage_vectors`. Every write is
made by the lease holder (`lease`); the API only reads."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.infrastructure.db.models import (
    BookIndexStateRecord,
    BookPassageRecord,
    BookPassageVectorRecord,
    OutlineNodeRecord,
    ProjectRecord,
    RunRecord,
    UserRecord,
)
from api.domain.models import RunStatus


def aware(value: datetime | None) -> datetime | None:
    """SQLite hands timestamps back naive; they are UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class IndexCandidate:
    project_id: uuid.UUID
    changed: datetime  # newest outline row of the project, deleted rows included
    state: BookIndexStateRecord | None


@dataclass(frozen=True)
class StoredPassage:
    node_id: uuid.UUID
    position: int
    start: int
    end: int
    kind: str
    heading: list[str]
    text: str
    raw: str
    tokens: list[str]
    digest: str


class SqlAlchemyBookIndexRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def commit(self) -> None:
        await self._session.commit()

    # ------------------------------------------------------------ the loop
    async def candidates(self) -> list[IndexCandidate]:
        """Every live project with an outline, with its newest outline row and
        its index state (None: never indexed)."""
        changed = (
            select(OutlineNodeRecord.project_id, func.max(OutlineNodeRecord.updated_at).label("changed"))
            .group_by(OutlineNodeRecord.project_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(changed.c.project_id, changed.c.changed, BookIndexStateRecord)
            .join(ProjectRecord, ProjectRecord.id == changed.c.project_id)
            .outerjoin(BookIndexStateRecord, BookIndexStateRecord.project_id == changed.c.project_id)
            .where(ProjectRecord.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return [IndexCandidate(row[0], aware(row[1]), row[2]) for row in rows.all()]

    async def lease(self, project_id: uuid.UUID, worker_id: str, *, now: datetime, stale_before: datetime) -> bool:
        """Take the project's lease unless another worker holds a fresh one."""
        if await self._session.get(BookIndexStateRecord, project_id) is None:
            try:
                async with self._session.begin_nested():
                    await self._session.execute(insert(BookIndexStateRecord).values(project_id=project_id))
            except IntegrityError:
                pass  # created concurrently
        result = await self._session.execute(
            update(BookIndexStateRecord)
            .where(
                BookIndexStateRecord.project_id == project_id,
                or_(
                    BookIndexStateRecord.locked_by.is_(None),
                    BookIndexStateRecord.locked_by == worker_id,
                    BookIndexStateRecord.locked_at < stale_before,
                ),
            )
            .values(locked_by=worker_id, locked_at=now)
            .execution_options(synchronize_session=False)
        )
        await self._session.commit()
        return (result.rowcount or 0) == 1

    async def renew(self, project_id: uuid.UUID, worker_id: str, now: datetime) -> bool:
        result = await self._session.execute(
            update(BookIndexStateRecord)
            .where(BookIndexStateRecord.project_id == project_id, BookIndexStateRecord.locked_by == worker_id)
            .values(locked_at=now)
            .execution_options(synchronize_session=False)
        )
        await self._session.commit()
        return (result.rowcount or 0) == 1

    async def release(self, project_id: uuid.UUID, worker_id: str, **values: object) -> None:
        """Drop the lease, writing `values` (state columns) with it."""
        await self._session.execute(
            update(BookIndexStateRecord)
            .where(BookIndexStateRecord.project_id == project_id, BookIndexStateRecord.locked_by == worker_id)
            .values(locked_by=None, locked_at=None, **values)
            .execution_options(synchronize_session=False)
        )
        await self._session.commit()

    async def set_state(self, project_id: uuid.UUID, worker_id: str, *, bump: bool = False, **values: object) -> None:
        """Write state columns under the lease (no commit); `bump` grows `version`."""
        if bump:
            values["version"] = BookIndexStateRecord.version + 1
        await self._session.execute(
            update(BookIndexStateRecord)
            .where(BookIndexStateRecord.project_id == project_id, BookIndexStateRecord.locked_by == worker_id)
            .values(**values)
            .execution_options(synchronize_session=False)
        )

    async def newest_change(self, project_id: uuid.UUID) -> datetime | None:
        return aware(
            await self._session.scalar(
                select(func.max(OutlineNodeRecord.updated_at)).where(OutlineNodeRecord.project_id == project_id)
            )
        )

    # ------------------------------------------------------------ passages
    async def node_digests(self, project_id: uuid.UUID) -> dict[uuid.UUID, str]:
        rows = await self._session.execute(
            select(BookPassageRecord.node_id, BookPassageRecord.node_digest)
            .where(BookPassageRecord.project_id == project_id)
            .distinct()
        )
        return {node_id: digest for node_id, digest in rows.all()}

    async def replace_passages(
        self, project_id: uuid.UUID, drop: Iterable[uuid.UUID], rows: Sequence[dict[str, object]]
    ) -> None:
        """Delete the passages of the `drop` nodes and insert `rows` (no commit)."""
        drop = list(drop)
        if drop:
            await self._session.execute(
                delete(BookPassageRecord).where(
                    BookPassageRecord.project_id == project_id, BookPassageRecord.node_id.in_(drop)
                )
            )
        if rows:
            await self._session.execute(insert(BookPassageRecord), [{"project_id": project_id, **row} for row in rows])

    async def passages(self, project_id: uuid.UUID) -> list[StoredPassage]:
        rows = await self._session.execute(
            select(BookPassageRecord)
            .where(BookPassageRecord.project_id == project_id)
            .order_by(BookPassageRecord.node_id, BookPassageRecord.position)
        )
        return [
            StoredPassage(
                node_id=r.node_id, position=r.position, start=r.start, end=r.end, kind=r.kind,
                heading=list(r.heading or []), text=r.text, raw=r.raw, tokens=r.tokens.split(), digest=r.digest,
            )
            for r in rows.scalars().all()
        ]

    # ------------------------------------------------------------- vectors
    async def missing_vectors(self, project_id: uuid.UUID, model: str) -> list[tuple[str, list[str], str]]:
        """`(digest, heading, text)` of each passage digest without a vector of `model`."""
        have = select(BookPassageVectorRecord.digest).where(
            BookPassageVectorRecord.project_id == project_id, BookPassageVectorRecord.model == model
        )
        rows = await self._session.execute(
            select(BookPassageRecord.digest, BookPassageRecord.heading, BookPassageRecord.text)
            .where(BookPassageRecord.project_id == project_id, BookPassageRecord.digest.not_in(have))
            .order_by(BookPassageRecord.node_id, BookPassageRecord.position)
        )
        seen: set[str] = set()
        out: list[tuple[str, list[str], str]] = []
        for digest, heading, text in rows.all():
            if digest not in seen:
                seen.add(digest)
                out.append((digest, list(heading or []), text))
        return out

    async def add_vectors(self, project_id: uuid.UUID, model: str, dims: int, vectors: dict[str, bytes]) -> None:
        if not vectors:
            return
        existing = set(
            (
                await self._session.execute(
                    select(BookPassageVectorRecord.digest).where(
                        BookPassageVectorRecord.project_id == project_id,
                        BookPassageVectorRecord.model == model,
                        BookPassageVectorRecord.digest.in_(list(vectors)),
                    )
                )
            ).scalars()
        )
        rows = [
            {"project_id": project_id, "model": model, "digest": digest, "dims": dims, "vector": blob}
            for digest, blob in vectors.items()
            if digest not in existing
        ]
        if rows:
            await self._session.execute(insert(BookPassageVectorRecord), rows)

    async def vectors(self, project_id: uuid.UUID, model: str) -> dict[str, tuple[int, bytes]]:
        rows = await self._session.execute(
            select(BookPassageVectorRecord.digest, BookPassageVectorRecord.dims, BookPassageVectorRecord.vector).where(
                BookPassageVectorRecord.project_id == project_id, BookPassageVectorRecord.model == model
            )
        )
        return {digest: (dims, bytes(blob)) for digest, dims, blob in rows.all()}

    async def prune_vectors(self, project_id: uuid.UUID) -> int:
        """Vectors no passage of the project uses any more (no commit)."""
        used = select(BookPassageRecord.digest).where(BookPassageRecord.project_id == project_id)
        result = await self._session.execute(
            delete(BookPassageVectorRecord).where(
                BookPassageVectorRecord.project_id == project_id, BookPassageVectorRecord.digest.not_in(used)
            )
        )
        return int(result.rowcount or 0)

    # ---------------------------------------------------------------- reads
    async def state(self, project_id: uuid.UUID) -> BookIndexStateRecord | None:
        return await self._session.get(BookIndexStateRecord, project_id, populate_existing=True)

    async def running_runs_on_key(self, owner_id: uuid.UUID | None, *, any_run: bool) -> int:
        """Runs now running that use the key the index would use: any run
        (`any_run`, a dedicated embedding key every run embeds with), the
        owner's runs (their own key), else the runs started by users without
        a key of their own (the deployment key)."""
        query = select(func.count()).select_from(RunRecord).where(RunRecord.status == RunStatus.running)
        if not any_run:
            keyless = select(UserRecord.id).where(UserRecord.llm_api_key_encrypted.is_not(None))
            if owner_id is not None:
                query = query.where(RunRecord.started_by == owner_id)
            else:
                query = query.where(or_(RunRecord.started_by.is_(None), RunRecord.started_by.not_in(keyless)))
        return int(await self._session.scalar(query) or 0)
