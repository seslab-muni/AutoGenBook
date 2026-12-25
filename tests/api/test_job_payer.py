"""Whose key a source job's model call uses (issue #341, "pays whoever starts
something"): the requester while they may still change the project's sources,
else the project's owner."""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy import select, update

from api.application.source_jobs import SourceJobContext
from api.core.settings import get_settings
from api.domain.models import ProjectRole, User
from api.infrastructure.db.member_repository import SqlAlchemyMemberRepository
from api.infrastructure.db.models import SourceJobRecord, UserRecord
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from tests.api.conftest import share

PROJECT = {"title": "Payer", "subtitle": "s", "authors": ["A"], "topic": "keys"}


async def _source_by(editor: AsyncClient, project_id: str) -> str:
    upload = await editor.post("/api/v1/files", files={"file": ("notes.md", b"# Notes\n\nText.", "text/markdown")})
    source = await editor.post(f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]})
    assert source.status_code == 201, source.text
    return source.json()["id"]


async def test_the_requester_pays_while_they_may_change_sources(
    authed_client: AsyncClient, seeded_user: User, session_factory, file_storage, client_for
) -> None:
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    editor, editor_user = await client_for("uploader@example.com")
    await share(session_factory, project_id, editor_user, "editor")
    source_id = await _source_by(editor, project_id)
    async with session_factory() as session:
        job = (await session.scalars(select(SourceJobRecord).where(SourceJobRecord.source_id == uuid.UUID(source_id)))).first()
    assert job.requested_by == editor_user.id

    async def payer() -> uuid.UUID | None:
        ctx = SourceJobContext(
            job=job, source=None, file=None, settings=get_settings(),  # type: ignore[arg-type]
            _storage=file_storage, _renew_lease=None, _session_factory=session_factory,  # type: ignore[arg-type]
        )
        user = await ctx.payer()
        return user.id if user is not None else None

    assert await payer() == editor_user.id
    async with session_factory() as session:
        await SqlAlchemyMemberRepository(session).set_role(uuid.UUID(project_id), editor_user.id, ProjectRole.reader)
    assert await payer() == seeded_user.id  # a reader may not change sources: the owner pays
    async with session_factory() as session:
        await SqlAlchemyMemberRepository(session).remove(uuid.UUID(project_id), editor_user.id, removed_by=None)
    assert await payer() == seeded_user.id
    await share(session_factory, project_id, editor_user, "editor")
    assert await payer() == editor_user.id
    async with session_factory() as session:
        await SqlAlchemyUserRepository(session).set_active(editor_user.id, False)
    assert await payer() == seeded_user.id  # a deactivated requester

    job.requested_by = None  # queued by a migration
    assert await payer() == seeded_user.id
    async with session_factory() as session:
        await session.execute(update(UserRecord).where(UserRecord.id == seeded_user.id).values(is_active=False))
        await session.commit()
    assert await payer() is None  # nobody: the deployment key, under LLM_KEY_POLICY


async def test_the_jobs_hand_the_payers_own_key_to_the_model(
    authed_client: AsyncClient, seeded_user: User, session_factory, file_storage, client_for, monkeypatch
) -> None:
    """Not just who pays, but that the payer's decrypted key is what the bibliography LLM step
    and the figure descriptions get - and that an editor's broken key never falls back to the
    owner's."""
    from api.application.bibliography import BibliographyJob
    from api.application.figure_job import FiguresJob
    from api.core.secrets import LlmKeyCipher

    fernet = "b" * 43 + "="
    settings = get_settings().model_copy(update={"llm_key_encryption_key": fernet})
    cipher = LlmKeyCipher(fernet)
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    editor, editor_user = await client_for("keyed@example.com")
    await share(session_factory, project_id, editor_user, "editor")
    source_id = await _source_by(editor, project_id)
    async with session_factory() as session:
        for user, key in ((seeded_user, "sk-owner"), (editor_user, "sk-editor")):
            await session.execute(
                update(UserRecord).where(UserRecord.id == user.id).values(llm_api_key_encrypted=cipher.encrypt(key))
            )
        await session.commit()
        jobs = (await session.scalars(select(SourceJobRecord).where(SourceJobRecord.source_id == uuid.UUID(source_id)))).all()

    def ctx(job):  # noqa: ANN001, ANN202
        return SourceJobContext(
            job=job, source=None, file=None, settings=settings,  # type: ignore[arg-type]
            _storage=file_storage, _renew_lease=None, _session_factory=session_factory,  # type: ignore[arg-type]
        )

    job = jobs[0]
    assert await BibliographyJob()._payer_key(ctx(job)) == (True, "sk-editor")
    assert (await FiguresJob()._describe_key(ctx(job))).api_key == "sk-editor"
    async with session_factory() as session:
        await session.execute(update(UserRecord).where(UserRecord.id == editor_user.id).values(llm_api_key_encrypted="garbage"))
        await session.commit()
    assert await BibliographyJob()._payer_key(ctx(job)) == (False, None)  # no owner's key in its place
    assert not (await FiguresJob()._describe_key(ctx(job))).allowed

    # A reviewer may not change sources: the owner pays; in observe mode the requester does.
    async with session_factory() as session:
        await SqlAlchemyMemberRepository(session).set_role(uuid.UUID(project_id), editor_user.id, ProjectRole.reviewer)
    assert await BibliographyJob()._payer_key(ctx(job)) == (True, "sk-owner")
    observing = settings.model_copy(update={"project_access": "observe"})
    observed = SourceJobContext(
        job=job, source=None, file=None, settings=observing,  # type: ignore[arg-type]
        _storage=file_storage, _renew_lease=None, _session_factory=session_factory,  # type: ignore[arg-type]
    )
    assert (await observed.payer()).id == editor_user.id  # type: ignore[union-attr]
