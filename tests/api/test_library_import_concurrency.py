"""Issue #375 follow-up: imports into one project take turns (a per-project advisory lock held
until the import commits), so two imports of the same file cannot both find an entry unlisted
and list it twice. Postgres only: SQLite has no advisory locks."""

from __future__ import annotations

import asyncio
import uuid

import pytest
import pytest_asyncio

from api.infrastructure.db.library_repository import SqlAlchemyLibraryRepository
from tests.api.conftest import TEST_DATABASE_URL

pytestmark = pytest.mark.skipif(TEST_DATABASE_URL.startswith("sqlite"), reason="needs Postgres")


@pytest_asyncio.fixture
async def session_factory(isolated_session_factory):
    yield isolated_session_factory


async def test_a_second_import_waits_for_the_first(session_factory) -> None:
    project, other = uuid.uuid4(), uuid.uuid4()
    async with session_factory() as first, session_factory() as second, session_factory() as third:
        await SqlAlchemyLibraryRepository(first).lock_project(project)
        waiting = asyncio.create_task(SqlAlchemyLibraryRepository(second).lock_project(project))
        await asyncio.sleep(0.3)
        assert not waiting.done()  # the same project waits
        await asyncio.wait_for(SqlAlchemyLibraryRepository(third).lock_project(other), 2)  # another does not
        await first.commit()
        await asyncio.wait_for(waiting, 2)
        await second.rollback()
        await third.rollback()


def _service(session):  # noqa: ANN001, ANN202
    from api.core.settings import get_settings
    from api.presentation.routers.sources import get_library_service, get_source_job_registry, get_source_service

    return get_library_service(session, get_source_service(session, get_settings(), get_source_job_registry()))


async def test_two_imports_of_one_file_at_once_list_each_entry_once(
    session_factory, authed_client, seeded_user, monkeypatch
) -> None:
    from pathlib import Path

    from api.application.library import Decision

    # Widen the window between reading the listed entries and writing new ones, so that without
    # the lock both imports would read an empty list and both write.
    read = SqlAlchemyLibraryRepository.list

    async def slow_list(self, project_id):  # noqa: ANN001, ANN202
        entries = await read(self, project_id)
        await asyncio.sleep(0.3)
        return entries

    monkeypatch.setattr(SqlAlchemyLibraryRepository, "list", slow_list)

    project_id = uuid.UUID(
        (await authed_client.post("/api/v1/projects", json={"title": "P", "subtitle": "", "authors": ["A"], "topic": "t"})).json()["id"]
    )
    text = (Path(__file__).parents[1] / "engine" / "fixtures" / "bibliography" / "library" / "czech-zotero.bib").read_text(encoding="utf-8")
    decisions = [Decision(index=i, source_id=None) for i in range(7)]

    async def run() -> int:
        async with session_factory() as session:
            result = await _service(session).apply(
                project_id, file_name="x.bib", text=text, decisions=decisions, by=seeded_user.id
            )
            return result.listed

    assert sorted(await asyncio.gather(run(), run())) == [0, 7]
    assert len((await authed_client.get(f"/api/v1/projects/{project_id}/library")).json()["items"]) == 7

    # An import refused after taking the lock (a source that does not exist) releases it.
    async with session_factory() as session:
        with pytest.raises(Exception):
            await _service(session).apply(
                project_id, file_name="x.bib", text=text,
                decisions=[Decision(index=0, source_id=uuid.uuid4())], by=seeded_user.id,
            )
    await asyncio.wait_for(run(), 5)
