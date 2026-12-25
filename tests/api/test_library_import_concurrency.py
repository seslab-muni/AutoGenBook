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
