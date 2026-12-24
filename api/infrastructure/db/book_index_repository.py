"""Storage of the passage index behind search in the book (issue #292):
`book_index_state`, `book_passages`, `book_passage_vectors`. The worker's
book-index loop writes (one replica at a time); the API only reads."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.domain.models import RunStatus
from api.infrastructure.db.models import (
    BookIndexStateRecord,
    BookPassageRecord,
    BookPassageVectorRecord,
    OutlineNodeRecord,
    ProjectRecord,
    RunRecord,
    UserRecord,
)


def aware(value: datetime | None) -> datetime | None:
    """SQLite hands timestamps back naive; they are UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class IndexCandidate:
    project_id: uuid.UUID
    owner_id: uuid.UUID | None
    # The newest outline row of the project (deleted rows included) or the
    # project row itself (its language), whichever changed last.
    changed: datetime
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
        """Every live project with an outline, with the time it last changed
        and its index state (None: never indexed)."""
        newest = (
            select(OutlineNodeRecord.project_id, func.max(OutlineNodeRecord.updated_at).label("changed"))
            .group_by(OutlineNodeRecord.project_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(ProjectRecord.id, ProjectRecord.owner_id, ProjectRecord.updated_at, newest.c.changed, BookIndexStateRecord)
            .join(newest, newest.c.project_id == ProjectRecord.id)
            .outerjoin(BookIndexStateRecord, BookIndexStateRecord.project_id == ProjectRecord.id)
            .where(ProjectRecord.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        out = []
        for project_id, owner_id, project_changed, outline_changed, state in rows.all():
            changed = max(t for t in (aware(project_changed), aware(outline_changed)) if t is not None)
            out.append(IndexCandidate(project_id, owner_id, changed, state))
        return out

    async def save_state(self, project_id: uuid.UUID, *, bump: bool = False, **values: object) -> None:
        """Write state columns, creating the row on first use (no commit);
        `bump` grows `version`."""
        if await self._session.get(BookIndexStateRecord, project_id) is None:
            await self._session.execute(insert(BookIndexStateRecord).values(project_id=project_id))
        if bump:
            values["version"] = BookIndexStateRecord.version + 1
        if values:
            await self._session.execute(
                update(BookIndexStateRecord)
                .where(BookIndexStateRecord.project_id == project_id)
                .values(**values)
                .execution_options(synchronize_session=False)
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
        """Store vectors by digest (no commit); one already stored is kept."""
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

    async def vectors(self, project_id: uuid.UUID, model: str) -> dict[str, bytes]:
        rows = await self._session.execute(
            select(BookPassageVectorRecord.digest, BookPassageVectorRecord.vector).where(
                BookPassageVectorRecord.project_id == project_id, BookPassageVectorRecord.model == model
            )
        )
        return {digest: bytes(blob) for digest, blob in rows.all()}

    async def prune_vectors(self, project_id: uuid.UUID) -> int:
        """Delete the vectors no passage of the project uses any more, of any
        model (no commit)."""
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

    async def running_runs_on_key(self, owner_id: uuid.UUID | None) -> int:
        """Runs now running on the key the index would use: the owner's runs
        when `owner_id` (their own key), else the runs started by users without
        a key of their own (the deployment key)."""
        query = select(func.count()).select_from(RunRecord).where(RunRecord.status == RunStatus.running)
        if owner_id is not None:
            query = query.where(RunRecord.started_by == owner_id)
        else:
            with_key = select(UserRecord.id).where(UserRecord.llm_api_key_encrypted.is_not(None))
            query = query.where(or_(RunRecord.started_by.is_(None), RunRecord.started_by.not_in(with_key)))
        return int(await self._session.scalar(query) or 0)
