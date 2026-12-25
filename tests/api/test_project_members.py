"""Project membership (issue #341): the schema, the membership service, the
admin CLI, who uploaded a file and who queued a source job, and migration 0044's
owner backfill."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from tests.api.conftest import TEST_OWNER_ID
from api.application.members import MembershipService
from api.core.errors import Conflict, NotFound, ValidationFailed
from api.core.settings import get_settings
from api.domain.models import File, ProjectRole, User
from api.infrastructure.db.member_repository import SqlAlchemyMemberRepository
from api.infrastructure.db.models import ProjectMemberRecord, ProjectRecord, SourceJobRecord
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from api.scripts import projects as projects_script
from tests.api.conftest import _seed_user, share

REPO_ROOT = Path(__file__).resolve().parents[2]
_PG_URL = os.getenv("TEST_DATABASE_URL", "sqlite+aiosqlite://")

PROJECT = {"title": "Membership", "subtitle": "s", "authors": ["A"], "topic": "roles"}


async def _project(client: AsyncClient) -> str:
    response = await client.post("/api/v1/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _service(session) -> MembershipService:
    return MembershipService(
        SqlAlchemyMemberRepository(session),
        SqlAlchemyProjectRepository(session),
        SqlAlchemyUserRepository(session),
    )


async def _user(session_factory, email: str, *, active: bool = True) -> User:
    user = await _seed_user(session_factory, email=email, name=email.split("@")[0], password="pw")
    if not active:
        async with session_factory() as session:
            user = await SqlAlchemyUserRepository(session).set_active(user.id, False)
    return user


async def test_share_role_change_and_removal(
    authed_client: AsyncClient, session_factory, seeded_user: User
) -> None:
    project_id = uuid.UUID(await _project(authed_client))
    reader = await _user(session_factory, "Reader@Example.com")
    async with session_factory() as session:
        service = _service(session)
        member = await service.share(project_id, email=" READER@example.com ", role="reader", by=seeded_user.id)
        assert (member.user_id, member.role, member.added_by) == (reader.id, ProjectRole.reader, seeded_user.id)
        assert (await service.set_role(project_id, reader.id, "editor")).role is ProjectRole.editor
        project, members = await service.list(project_id)
        assert project.owner_id == seeded_user.id
        assert [(m.email, m.role) for m in members] == [("reader@example.com", ProjectRole.editor)]

        await service.remove(project_id, reader.id, by=seeded_user.id)
        assert (await service.list(project_id))[1] == []
        # The removed row stays (soft delete); sharing again makes a new live one.
        again = await service.share(project_id, email=reader.email, role="reviewer", by=seeded_user.id)
        assert again.role is ProjectRole.reviewer
    async with session_factory() as session:
        rows = (await session.scalars(select(ProjectMemberRecord).order_by(ProjectMemberRecord.created_at))).all()
    assert [(row.role, row.deleted_at is None, row.removed_by) for row in rows] == [
        ("editor", False, seeded_user.id),
        ("reviewer", True, None),
    ]


async def test_share_refuses_unknown_inactive_owner_duplicate_and_bad_roles(
    authed_client: AsyncClient, session_factory, seeded_user: User
) -> None:
    project_id = uuid.UUID(await _project(authed_client))
    await _user(session_factory, "gone@example.com", active=False)
    member = await _user(session_factory, "member@example.com")
    async with session_factory() as session:
        service = _service(session)
        for email in ("nobody@example.com", "gone@example.com"):
            with pytest.raises(NotFound) as unknown:
                await service.share(project_id, email=email, role="reader", by=None)
            assert unknown.value.code == "user_not_found"
        with pytest.raises(ValidationFailed) as owner:
            await service.share(project_id, email=seeded_user.email, role="editor", by=None)
        assert owner.value.code == "already_owner"
        for role in ("owner", "admin"):
            with pytest.raises(ValidationFailed) as bad:
                await service.share(project_id, email=member.email, role=role, by=None)
            assert bad.value.code == "invalid_role"
        await service.share(project_id, email=member.email, role="reader", by=None)
        with pytest.raises(Conflict) as twice:
            await service.share(project_id, email=member.email, role="editor", by=None)
        assert twice.value.code == "already_member"
        with pytest.raises(Conflict) as leave:
            await service.remove(project_id, seeded_user.id, by=seeded_user.id)
        assert leave.value.code == "owner_cannot_leave"
        with pytest.raises(NotFound) as missing:
            await service.set_role(project_id, uuid.uuid4(), "reader")
        assert missing.value.code == "member_not_found"
        with pytest.raises(NotFound):
            await service.list(uuid.uuid4())


async def test_the_database_refuses_an_owner_row_and_two_live_rows(
    authed_client: AsyncClient, session_factory
) -> None:
    from sqlalchemy.exc import IntegrityError

    project_id = uuid.UUID(await _project(authed_client))
    member = await _user(session_factory, "twice@example.com")
    async with session_factory() as session:
        session.add(ProjectMemberRecord(project_id=project_id, user_id=member.id, role="owner"))
        with pytest.raises(IntegrityError):
            await session.commit()
    async with session_factory() as session:
        repo = SqlAlchemyMemberRepository(session)
        await repo.add(project_id, member.id, ProjectRole.reader, added_by=None)
        with pytest.raises(Conflict):
            await repo.add(project_id, member.id, ProjectRole.editor, added_by=None)


async def test_transfer_makes_the_previous_owner_an_editor(
    authed_client: AsyncClient, session_factory, seeded_user: User
) -> None:
    project_id = uuid.UUID(await _project(authed_client))
    editor = await _user(session_factory, "next@example.com")
    outsider = await _user(session_factory, "outsider@example.com")
    inactive = await _user(session_factory, "inactive@example.com", active=False)
    async with session_factory() as session:
        service = _service(session)
        with pytest.raises(NotFound):
            await service.transfer(project_id, outsider, by=seeded_user.id, require_member=True)
        with pytest.raises(ValidationFailed) as off:
            await service.transfer(project_id, inactive, by=None, require_member=False)
        assert off.value.code == "inactive_user"
        with pytest.raises(ValidationFailed):
            await service.transfer(project_id, seeded_user, by=None, require_member=False)
        await service.share(project_id, email=editor.email, role="editor", by=seeded_user.id)
        project = await service.transfer(project_id, editor, by=seeded_user.id, require_member=True)
        assert project.owner_id == editor.id
        _, members = await service.list(project_id)
        assert [(m.user_id, m.role) for m in members] == [(seeded_user.id, ProjectRole.editor)]
        # A transfer that read an owner who is no longer the owner loses (compare-and-set).
        with pytest.raises(Conflict) as stale:
            await SqlAlchemyMemberRepository(session).transfer(
                project_id, outsider.id, previous_owner_id=seeded_user.id, by=None
            )
        assert stale.value.code == "owner_changed"
        assert (await service.list(project_id))[0].owner_id == editor.id


async def test_cli_lists_fixes_and_shares(
    authed_client: AsyncClient, session_factory, seeded_user: User, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(projects_script, "get_sessionmaker", lambda: session_factory)
    project_id = uuid.UUID(await _project(authed_client))
    other = await _user(session_factory, "admin-fix@example.com")
    second_id = uuid.UUID(await _project(authed_client))

    await projects_script._list(inactive_owner=False)
    listing = capsys.readouterr().out
    assert str(project_id) in listing and str(second_id) in listing and seeded_user.email in listing

    await projects_script._set_owner(second_id, other.email)
    assert "now owns" in capsys.readouterr().out
    await projects_script._members(second_id)
    out = capsys.readouterr().out
    assert f"owner\t{other.email}" in out and f"editor\t{seeded_user.email}" in out

    await projects_script._share(project_id, other.email, "reviewer")
    await projects_script._members(project_id)
    out = capsys.readouterr().out
    assert f"owner\t{seeded_user.email}" in out and f"reviewer\t{other.email}" in out

    async with session_factory() as session:
        await SqlAlchemyUserRepository(session).set_active(seeded_user.id, False)
    await projects_script._list(inactive_owner=True)
    assert str(project_id) in capsys.readouterr().out

    await projects_script._unshare(project_id, other.email)
    capsys.readouterr()
    await projects_script._members(project_id)
    assert other.email not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        await projects_script._share(project_id, "nobody@example.com", "reader")
    assert "no active account" in capsys.readouterr().err
    assert projects_script._build_parser().parse_args(
        ["share", "--project", str(project_id), "--email", "x@y.z", "--role", "editor"]
    ).role == "editor"
    with pytest.raises(SystemExit):
        projects_script._build_parser().parse_args(
            ["share", "--project", str(project_id), "--email", "x@y.z", "--role", "owner"]
        )


async def test_uploads_record_the_uploader_and_jobs_their_requester(
    authed_client: AsyncClient, authed_client_2: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User
) -> None:
    upload = await authed_client.post(
        "/api/v1/files", files={"file": ("notes.md", b"# Notes\n\nSome text.", "text/markdown")}
    )
    assert upload.status_code == 201, upload.text
    file_id = uuid.UUID(upload.json()["id"])
    async with session_factory() as session:
        stored = await session.get(File, file_id)
    assert stored.uploaded_by == seeded_user.id

    project_id = await _project(authed_client)
    await share(session_factory, project_id, seeded_user_2, "editor")
    source = await authed_client.post(f"/api/v1/projects/{project_id}/sources", json={"fileId": str(file_id)})
    assert source.status_code == 201, source.text
    source_id = uuid.UUID(source.json()["id"])

    async def requesters() -> dict[str, uuid.UUID | None]:
        async with session_factory() as session:
            rows = (await session.scalars(select(SourceJobRecord).where(SourceJobRecord.source_id == source_id))).all()
        return {row.kind: row.requested_by for row in rows if row.status in ("queued", "running")}

    queued = await requesters()
    assert queued and set(queued.values()) == {seeded_user.id}
    # A re-queue while the job is still active returns that job, with its own requester.
    kind = next(iter(queued))
    again = await authed_client_2.post(
        f"/api/v1/projects/{project_id}/sources/{source_id}/jobs", json={"kind": kind}
    )
    assert again.status_code == 200, again.text
    assert (await requesters())[kind] == seeded_user.id

    async with session_factory() as session:
        await session.execute(
            SourceJobRecord.__table__.update()
            .where(SourceJobRecord.source_id == source_id)
            .values(status="failed", finished_at=datetime.now(timezone.utc))
        )
        await session.commit()
    requeued = await authed_client_2.post(
        f"/api/v1/projects/{project_id}/sources/{source_id}/jobs", json={"kind": kind}
    )
    assert requeued.status_code == 202, requeued.text
    assert (await requesters())[kind] == seeded_user_2.id

    copy = await authed_client_2.post(f"/api/v1/projects/{project_id}/duplicate")
    assert copy.status_code == 201, copy.text
    async with session_factory() as session:
        copied = (
            await session.scalars(
                select(SourceJobRecord.requested_by).where(
                    SourceJobRecord.project_id == uuid.UUID(copy.json()["id"])
                )
            )
        ).all()
    assert copied and set(copied) == {seeded_user_2.id}


@pytest.mark.skipif(not _PG_URL.startswith("postgresql"), reason="the migrations run on Postgres only")
def test_migration_0044_gives_every_project_an_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """A kept owner (active or not) stays; a NULL owner is filled by the first
    of: the fallback e-mail's account, the earliest run starter, the earliest
    comment author, the earliest active user. A second upgrade changes nothing;
    the downgrade drops the new table and columns and keeps the owners."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = _PG_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(REPO_ROOT / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    def owners() -> dict[str, uuid.UUID | None]:
        with engine.connect() as conn:
            return {
                title: owner
                for title, owner in conn.execute(sa.text("SELECT title, owner_id FROM projects")).all()
            }

    reset()
    try:
        command.upgrade(config, "0043_review_round_kept")
        users = {name: uuid.uuid4() for name in ("first", "inactive", "starter", "author", "fallback")}
        # `inactive` also started the earliest run of `by-runs`: skipped, it cannot sign in.
        with engine.begin() as conn:
            # `first` is the earliest active account; `inactive` is older but deactivated.
            for offset, name in enumerate(("inactive", "first", "starter", "author", "fallback")):
                conn.execute(
                    sa.text(
                        "INSERT INTO users (id, email, display_name, password_hash, is_active, created_at) "
                        "VALUES (:id, :email, :name, 'x', :active, now() + make_interval(secs => :offset))"
                    ),
                    {"id": users[name], "email": f"{name}@example.com", "name": name,
                     "active": name != "inactive", "offset": offset},
                )

            def project(title: str, owner: uuid.UUID | None, deleted: bool = False) -> uuid.UUID:
                pid = uuid.uuid4()
                conn.execute(sa.text(
                    "INSERT INTO projects (id, owner_id, title, subtitle, authors, topic, target_audience, "
                    "total_pages_budget, equation_frequency_level, do_consider_outline, "
                    "do_consider_previous_sections, output_format, max_outline_levels, llm_model, deleted_at) "
                    "VALUES (:id, :owner, :title, 's', '[]', 'x', 'graduate', 10, 1, true, true, 'markdown', 3, "
                    f"'m', {'now()' if deleted else 'NULL'})"
                ), {"id": pid, "owner": owner, "title": title})
                return pid

            project("kept", users["starter"])
            project("kept-inactive", users["inactive"])
            with_runs = project("by-runs", None)
            with_comments = project("by-comments", None, deleted=True)
            project("by-first-user", None)
            # Two runs: the earlier starter wins; a run with no starter is skipped.
            for offset, starter in ((0, None), (1, users["inactive"]), (2, users["starter"]), (3, users["author"])):
                conn.execute(sa.text(
                    "INSERT INTO runs (id, project_id, kind, work_dir, started_by, queued_at) "
                    "VALUES (:id, :pid, 'full', 'w', :starter, now() + make_interval(secs => :offset))"
                ), {"id": uuid.uuid4(), "pid": with_runs, "starter": starter, "offset": offset})
            node = uuid.uuid4()
            conn.execute(sa.text(
                "INSERT INTO outline_nodes (id, project_id, order_index, title, target_pages, word_budget, "
                "equation_density_level, math_level) VALUES (:id, :pid, 0, 'n', 1, 100, 1, 'applied')"
            ), {"id": node, "pid": with_comments})
            for offset, author in ((0, None), (1, users["author"])):
                cid = uuid.uuid4()
                conn.execute(sa.text(
                    "INSERT INTO node_comments (id, project_id, node_id, kind, status, thread_id, author_id, created_at) "
                    "VALUES (:id, :pid, :node, 'review', 'open', :id, :author, now() + make_interval(secs => :offset))"
                ), {"id": cid, "pid": with_comments, "node": node, "author": author, "offset": offset})

        command.upgrade(config, "0044_project_members")
        expected = {
            "kept": users["starter"],
            "kept-inactive": users["inactive"],
            "by-runs": users["starter"],
            "by-comments": users["author"],
            "by-first-user": users["first"],
        }
        assert owners() == expected
        command.upgrade(config, "head")
        assert owners() == expected

        command.downgrade(config, "0043_review_round_kept")
        assert owners() == expected
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT to_regclass('project_members')")).scalar() is None
            conn.execute(sa.text("UPDATE projects SET owner_id = NULL WHERE title LIKE 'by-%'"))
            conn.commit()

        # The fallback e-mail (any case) wins over every other rule.
        monkeypatch.setenv("PROJECT_OWNER_FALLBACK_EMAIL", " Fallback@Example.com ")
        command.upgrade(config, "0044_project_members")
        assert owners() == {**expected, "by-runs": users["fallback"], "by-comments": users["fallback"],
                            "by-first-user": users["fallback"]}
        command.downgrade(config, "0043_review_round_kept")
        with engine.connect() as conn:
            conn.execute(sa.text("UPDATE projects SET owner_id = NULL WHERE title = 'by-runs'"))
            conn.commit()
        # A fallback e-mail with no account falls through to the other rules.
        monkeypatch.setenv("PROJECT_OWNER_FALLBACK_EMAIL", "nobody@example.com")
        command.upgrade(config, "head")
        assert owners()["by-runs"] == users["starter"]
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.skipif(not _PG_URL.startswith("postgresql"), reason="the migrations run on Postgres only")
def test_migration_0045_makes_collaborators_editors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run starters, comment authors, source attachers and job requesters who do
    not own the project become editors; the owner, people with a membership row
    (also a removed one), other projects' people and NULL authors do not; twice
    changes nothing."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = _PG_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(REPO_ROOT / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    def members() -> set[tuple[str, str, str, bool]]:
        with engine.connect() as conn:
            return set(conn.execute(sa.text(
                "SELECT p.title, u.display_name, m.role, m.deleted_at IS NULL FROM project_members m "
                "JOIN projects p ON p.id = m.project_id JOIN users u ON u.id = m.user_id"
            )).all())

    reset()
    try:
        command.upgrade(config, "0044_project_members")
        names = ("owner", "starter", "author", "uploader", "requester", "removed", "elsewhere")
        users = {name: uuid.uuid4() for name in names}
        with engine.begin() as conn:
            for name, uid in users.items():
                conn.execute(sa.text(
                    "INSERT INTO users (id, email, display_name, password_hash) VALUES (:id, :e, :n, 'x')"
                ), {"id": uid, "e": f"{name}@example.com", "n": name})

            def project(title: str) -> uuid.UUID:
                pid = uuid.uuid4()
                conn.execute(sa.text(
                    "INSERT INTO projects (id, owner_id, title, subtitle, authors, topic, target_audience, "
                    "total_pages_budget, equation_frequency_level, do_consider_outline, "
                    "do_consider_previous_sections, output_format, max_outline_levels, llm_model) "
                    "VALUES (:id, :owner, :title, 's', '[]', 'x', 'graduate', 10, 1, true, true, 'markdown', 3, 'm')"
                ), {"id": pid, "owner": users["owner"], "title": title})
                return pid

            book, other = project("book"), project("other")
            for starter in (users["starter"], users["owner"], None):
                conn.execute(sa.text(
                    "INSERT INTO runs (id, project_id, kind, work_dir, started_by) VALUES (:id, :p, 'full', 'w', :s)"
                ), {"id": uuid.uuid4(), "p": book, "s": starter})
            conn.execute(sa.text(
                "INSERT INTO runs (id, project_id, kind, work_dir, started_by) VALUES (:id, :p, 'full', 'w', :s)"
            ), {"id": uuid.uuid4(), "p": other, "s": users["elsewhere"]})
            node = uuid.uuid4()
            conn.execute(sa.text(
                "INSERT INTO outline_nodes (id, project_id, order_index, title, target_pages, word_budget, "
                "equation_density_level, math_level) VALUES (:id, :p, 0, 'n', 1, 100, 1, 'applied')"
            ), {"id": node, "p": book})
            for author in (users["author"], users["removed"], None):
                cid = uuid.uuid4()
                conn.execute(sa.text(
                    "INSERT INTO node_comments (id, project_id, node_id, kind, status, thread_id, author_id) "
                    "VALUES (:id, :p, :n, 'comment', 'open', :id, :a)"
                ), {"id": cid, "p": book, "n": node, "a": author})
            fid, sid = uuid.uuid4(), uuid.uuid4()
            conn.execute(sa.text(
                "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, kb_eligible, "
                "created_at, uploaded_by) VALUES (:id, 'k', 'a.md', 'text/markdown', 1, :sha, 'upload', true, now(), :u)"
            ), {"id": fid, "sha": "0" * 64, "u": users["uploader"]})
            conn.execute(sa.text(
                "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at) "
                "VALUES (:id, :p, :f, 'md', 'ready', now())"
            ), {"id": sid, "p": book, "f": fid})
            conn.execute(sa.text(
                "INSERT INTO source_jobs (id, project_id, source_id, kind, status, max_attempts, requested_by) "
                "VALUES (:id, :p, :s, 'bibliography', 'succeeded', 3, :r)"
            ), {"id": uuid.uuid4(), "p": book, "s": sid, "r": users["requester"]})
            conn.execute(sa.text(
                "INSERT INTO project_members (id, project_id, user_id, role, deleted_at) "
                "VALUES (:id, :p, :u, 'reader', now())"
            ), {"id": uuid.uuid4(), "p": book, "u": users["removed"]})
            # Uploads from before 0044: one a project holds (adopted by its owner), one nobody holds.
            held, loose = uuid.uuid4(), uuid.uuid4()
            for fid_, key in ((held, "held"), (loose, "loose")):
                conn.execute(sa.text(
                    "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, "
                    "kb_eligible, created_at) VALUES (:id, :k, 'b.md', 'text/markdown', 1, :sha, 'upload', true, now())"
                ), {"id": fid_, "k": key, "sha": "1" * 64})
            conn.execute(sa.text(
                "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at) "
                "VALUES (:id, :p, :f, 'md', 'ready', now())"
            ), {"id": uuid.uuid4(), "p": other, "f": held})

        command.upgrade(config, "0045_project_collaborators")
        expected = {
            ("book", "starter", "editor", True), ("book", "author", "editor", True),
            ("book", "uploader", "editor", True), ("book", "requester", "editor", True),
            ("book", "removed", "reader", False), ("other", "elsewhere", "editor", True),
        }
        assert members() == expected
        with engine.connect() as conn:
            uploaders = dict(conn.execute(sa.text("SELECT storage_key, uploaded_by FROM files")).all())
        assert (uploaders["held"], uploaders["loose"], uploaders["k"]) == (users["owner"], None, users["uploader"])
        command.downgrade(config, "0044_project_members")
        command.upgrade(config, "head")
        assert members() == expected
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.skipif(not _PG_URL.startswith("postgresql"), reason="the migrations run on Postgres only")
def test_migration_0046_requires_an_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """An ownerless project left at 0045 is given an owner, then the column is NOT NULL and an
    owner's account cannot be deleted; with no active account at all the upgrade stops with a
    message naming the project; the downgrade restores the nullable column."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = _PG_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("PROJECT_OWNER_FALLBACK_EMAIL", raising=False)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(REPO_ROOT / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    def add_project(conn, deleted: bool = False) -> uuid.UUID:  # noqa: ANN001
        pid = uuid.uuid4()
        conn.execute(sa.text(
            "INSERT INTO projects (id, owner_id, title, subtitle, authors, topic, target_audience, "
            "total_pages_budget, equation_frequency_level, do_consider_outline, "
            "do_consider_previous_sections, output_format, max_outline_levels, llm_model, deleted_at) "
            "VALUES (:id, NULL, 't', 's', '[]', 'x', 'graduate', 10, 1, true, true, 'markdown', 3, 'm', "
            f"{'now()' if deleted else 'NULL'})"
        ), {"id": pid})
        return pid

    def on_delete() -> str:
        with engine.connect() as conn:
            return conn.execute(sa.text(
                "SELECT confdeltype FROM pg_constraint WHERE conname = 'fk_projects_owner_id_users'"
            )).scalar_one()

    reset()
    try:
        command.upgrade(config, "0045_project_collaborators")
        with engine.begin() as conn:
            orphan = add_project(conn)
            deleted_orphan = add_project(conn, deleted=True)  # soft-deleted projects too
        with pytest.raises(RuntimeError, match=str(orphan)):
            command.upgrade(config, "0046_project_owner_required")
        user = uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO users (id, email, display_name, password_hash) VALUES (:id, 'o@example.com', 'O', 'x')"
            ), {"id": user})
        command.upgrade(config, "head")
        assert on_delete() == "r"  # RESTRICT
        with engine.connect() as conn:
            for pid in (orphan, deleted_orphan):
                assert conn.execute(sa.text("SELECT owner_id FROM projects WHERE id = :id"), {"id": pid}).scalar() == user
            assert conn.execute(sa.text(
                "SELECT is_nullable FROM information_schema.columns WHERE table_name = 'projects' AND column_name = 'owner_id'"
            )).scalar() == "NO"
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM users WHERE id = :id"), {"id": user})
        command.downgrade(config, "0045_project_collaborators")
        assert on_delete() == "n"  # SET NULL again
        # The fallback e-mail (when it names an account) wins over the other rules.
        fallback = uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO users (id, email, display_name, password_hash) VALUES (:id, 'chosen@example.com', 'C', 'x')"
            ), {"id": fallback})
            again = add_project(conn)  # nullable again
        monkeypatch.setenv("PROJECT_OWNER_FALLBACK_EMAIL", "Chosen@Example.com")
        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT owner_id FROM projects WHERE id = :id"), {"id": again}).scalar() == fallback
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()
