"""The history of a section's text, with restore (issue #364)."""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy import select, update

from api.application.graph_import import import_graph
from api.domain.models import ReviewRound
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.models import OutlineNodeRecord, SectionVersionRecord
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from tests.api.conftest import share
from tests.api.test_revisions import BODY, _setup


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _url(project_id: str, node_id: str, tail: str = "") -> str:
    return f"/api/v1/projects/{project_id}/outline/{node_id}{tail}"


async def _history(client: AsyncClient, project_id: str, node_id: str) -> list[dict]:
    response = await client.get(_url(project_id, node_id, "/versions"))
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def _age_versions(session_factory, node_id: str, by: timedelta) -> None:
    """Move the node's versions back in time (an editing session that ended)."""
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(SectionVersionRecord).where(SectionVersionRecord.node_id == uuid.UUID(node_id))
            )
        ).scalars().all()
        for row in rows:
            row.created_at = row.created_at - by
            row.updated_at = row.updated_at - by
        await session.commit()


async def test_one_persons_autosaves_are_one_version_per_editing_session(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _url(project_id, node_id)
    session = {"editSession": "tab-1"}
    for suffix in (" a", " ab", " abc"):
        assert (await authed_client.patch(url, json={"contentMarkdown": BODY + suffix, **session})).status_code == 200
    items = await _history(authed_client, project_id, node_id)
    # The setup's save named no editor: a version of its own; this tab's three saves are one.
    assert [(i["kind"], i["current"]) for i in items] == [("edit", True), ("edit", False)]
    assert items[0]["authorName"] and items[0]["contentHash"] == _sha(BODY + " abc")

    # Idle for longer than a session: the next save starts a new version.
    await _age_versions(session_factory, node_id, timedelta(minutes=11))
    assert (await authed_client.patch(url, json={"contentMarkdown": BODY + " later", **session})).status_code == 200
    items = await _history(authed_client, project_id, node_id)
    assert [i["kind"] for i in items] == ["edit", "edit", "edit"]
    assert items[0]["current"] and not items[1]["current"]
    old = (await authed_client.get(_url(project_id, node_id, f"/versions/{items[1]['id']}"))).json()
    assert old["contentMarkdown"] == BODY + " abc"

    # Not a text change: nothing recorded.
    assert (await authed_client.patch(url, json={"title": "Renamed"})).status_code == 200
    assert len(await _history(authed_client, project_id, node_id)) == 3

    # The same person in another tab: its save is a version of its own (a "Keep mine" there must
    # not fold away the first tab's text), and so is a save that names no editor.
    other = await authed_client.patch(url, json={"contentMarkdown": BODY + " tab two", "editSession": "tab-2"})
    assert other.status_code == 200
    assert (await authed_client.patch(url, json={"contentMarkdown": BODY + " no session"})).status_code == 200
    items = await _history(authed_client, project_id, node_id)
    assert [i["kind"] for i in items] == ["edit"] * 5

    # A refused save records nothing.
    stale = await authed_client.patch(url, json={"contentMarkdown": "x", "expectedContentHash": _sha("y"), **session})
    assert stale.status_code == 409
    assert len(await _history(authed_client, project_id, node_id)) == 5


async def test_an_editing_session_ends_after_an_hour_of_saves(authed_client: AsyncClient, session_factory) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _url(project_id, node_id)
    session = {"editSession": "tab-1"}
    await authed_client.patch(url, json={"contentMarkdown": BODY + " a", **session})
    # Saved steadily (never idle), but started over an hour ago.
    async with session_factory() as db:
        rows = (await db.execute(select(SectionVersionRecord).where(SectionVersionRecord.node_id == uuid.UUID(node_id)))).scalars().all()
        for row in rows:
            row.created_at = row.created_at - timedelta(minutes=61)
        await db.commit()
    await authed_client.patch(url, json={"contentMarkdown": BODY + " b", **session})
    assert [i["kind"] for i in await _history(authed_client, project_id, node_id)] == ["edit", "edit", "edit"]


async def test_another_persons_save_is_a_version_of_its_own(
    authed_client: AsyncClient, session_factory, client_for
) -> None:
    project_id, node_id = await _setup(authed_client)
    editor, user = await client_for("k.editor@example.com", "Karel Editor")
    await share(session_factory, project_id, user, "editor")
    patched = await editor.patch(_url(project_id, node_id), json={"contentMarkdown": BODY + " by Karel"})
    assert patched.status_code == 200
    items = await _history(authed_client, project_id, node_id)
    assert [(i["kind"], i["authorName"]) for i in items][0] == ("edit", "Karel Editor")
    assert len(items) == 2 and items[1]["authorName"] != "Karel Editor"


async def test_the_text_before_history_began_is_kept(authed_client: AsyncClient, session_factory) -> None:
    project_id, node_id = await _setup(authed_client)
    # A section written before this history existed: its text is in no version.
    async with session_factory() as session:
        await session.execute(
            update(SectionVersionRecord)
            .where(SectionVersionRecord.node_id == uuid.UUID(node_id))
            .values(deleted_at=datetime.now(timezone.utc))
        )
        await session.commit()
    assert await _history(authed_client, project_id, node_id) == []
    await authed_client.patch(_url(project_id, node_id), json={"contentMarkdown": "New text."})
    items = await _history(authed_client, project_id, node_id)
    assert [i["kind"] for i in items] == ["edit", "earlier"]
    earlier = (await authed_client.get(_url(project_id, node_id, f"/versions/{items[1]['id']}"))).json()
    assert earlier["contentMarkdown"] == BODY and earlier["authorId"] is None


async def test_restore_is_a_new_version_guarded_like_a_save(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _url(project_id, node_id)
    await _age_versions(session_factory, node_id, timedelta(hours=2))
    await authed_client.patch(url, json={"contentMarkdown": "Rewritten completely."})
    items = await _history(authed_client, project_id, node_id)
    first = items[-1]

    stale = await authed_client.post(
        _url(project_id, node_id, f"/versions/{first['id']}/restore"),
        json={"expectedContentHash": _sha(BODY)},
    )
    assert stale.status_code == 409 and stale.json()["code"] == "content_conflict"

    restored = await authed_client.post(
        _url(project_id, node_id, f"/versions/{first['id']}/restore"),
        json={"expectedContentHash": _sha("Rewritten completely.")},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["contentMarkdown"] == BODY and restored.json()["contentHash"] == _sha(BODY)
    items = await _history(authed_client, project_id, node_id)
    assert [i["kind"] for i in items] == ["restore", "edit", "edit"]
    assert items[0]["restoredFrom"] == first["id"] and items[0]["current"]
    assert (await authed_client.get(_url(project_id, node_id, "/versions/nope"))).status_code == 404

    # The run guards apply: a regenerate writing the section refuses a restore.
    await authed_client.patch(url, json={"status": "drafting"})
    refused = await authed_client.post(
        _url(project_id, node_id, f"/versions/{items[1]['id']}/restore"), json={"expectedContentHash": _sha(BODY)}
    )
    assert refused.status_code == 409 and refused.json()["code"] == "node_generating"
    # The hash is required: a restore never replaces a text its author has not seen.
    assert (await authed_client.post(_url(project_id, node_id, f"/versions/{items[1]['id']}/restore"), json={})).status_code == 422


async def test_a_reader_sees_the_history_but_cannot_restore(
    authed_client: AsyncClient, session_factory, client_for
) -> None:
    project_id, node_id = await _setup(authed_client)
    reader, user = await client_for("r.reader@example.com")
    await share(session_factory, project_id, user, "reader")
    items = await _history(reader, project_id, node_id)
    assert len(items) == 1
    response = await reader.post(
        _url(project_id, node_id, f"/versions/{items[0]['id']}/restore"), json={"expectedContentHash": _sha(BODY)}
    )
    assert response.status_code == 403 and response.json()["code"] == "role_forbidden"


async def test_a_run_import_records_its_text_and_lists_the_draft_and_rounds(
    authed_client: AsyncClient, session_factory, tmp_path: Path
) -> None:
    from tests.api.test_graph_import import _write_structure_graph

    project_id, node_id = await _setup(authed_client)
    run_id = uuid.uuid4()
    async with session_factory() as session:
        await session.execute(
            update(OutlineNodeRecord).where(OutlineNodeRecord.id == uuid.UUID(node_id)).values(cli_key="1")
        )
        await session.commit()
    out = tmp_path / "out"
    (out / "sections").mkdir(parents=True)
    final = "Final text after the review."
    (out / "sections" / "1.md").write_text(final, encoding="utf-8")
    _write_structure_graph(out, {"1": {"title": "Stabilizers", "summary": "Groups."}}, [["book", "1"]])
    async with session_factory() as session:
        outline = SqlAlchemyOutlineRepository(session)
        project = await SqlAlchemyProjectRepository(session).get(uuid.UUID(project_id))
        await import_graph(
            project, tmp_path, outline, SqlAlchemySourceRepository(session),
            comment_repository=SqlAlchemyCommentRepository(session), run_id=run_id, author_id=project.owner_id,
        )
        comments = SqlAlchemyCommentRepository(session)
        now = datetime.now(timezone.utc)
        await comments.replace_review_rounds(
            uuid.UUID(project_id), uuid.UUID(node_id),
            [
                ReviewRound(id=uuid.uuid4(), project_id=uuid.UUID(project_id), node_id=uuid.UUID(node_id),
                            run_id=run_id, round=1, before_markdown="The run's draft.",
                            after_markdown="After round one.", summary="", issues=[], new_issues=[], hunks=[],
                            created_at=now),
                ReviewRound(id=uuid.uuid4(), project_id=uuid.UUID(project_id), node_id=uuid.UUID(node_id),
                            run_id=run_id, round=2, before_markdown="After round one.",
                            after_markdown=final, summary="", issues=[], new_issues=[], hunks=[],
                            created_at=now),
            ],
        )
        await session.commit()

    items = await _history(authed_client, project_id, node_id)
    assert [(i["kind"], i["round"]) for i in items] == [
        ("run", None), ("review", 1), ("draft", None), ("edit", None)
    ]
    assert items[0]["current"] and items[0]["runId"] == str(run_id)
    draft = (await authed_client.get(_url(project_id, node_id, f"/versions/{items[2]['id']}"))).json()
    assert draft["contentMarkdown"] == "The run's draft."
    # The draft can be restored like any version.
    restored = await authed_client.post(
        _url(project_id, node_id, f"/versions/{items[2]['id']}/restore"), json={"expectedContentHash": _sha(final)}
    )
    assert restored.status_code == 200 and restored.json()["contentMarkdown"] == "The run's draft."


async def test_an_accepted_suggestion_is_a_version_by_whoever_accepted_it(
    authed_client: AsyncClient, revision_runner
) -> None:
    from tests.api.test_suggestions import _accept, _range_suggestion

    project_id, node_id = await _setup(authed_client)
    done = await _range_suggestion(authed_client, revision_runner, project_id, node_id)
    response = await authed_client.post(_accept(done["id"]), json={"expectedContentHash": _sha(BODY)})
    assert response.status_code == 200, response.text
    items = await _history(authed_client, project_id, node_id)
    assert [i["kind"] for i in items] == ["suggestion", "edit"]
    assert items[0]["current"] and items[0]["authorName"]


async def test_a_regenerate_import_records_its_text(
    authed_client: AsyncClient, session_factory, tmp_path: Path
) -> None:
    from api.application.graph_import import import_single_node
    from tests.api.test_graph_import import _write_structure_graph

    project_id, node_id = await _setup(authed_client)
    async with session_factory() as session:
        await session.execute(
            update(OutlineNodeRecord).where(OutlineNodeRecord.id == uuid.UUID(node_id)).values(cli_key="1")
        )
        await session.commit()
    out = tmp_path / "out"
    (out / "sections").mkdir(parents=True)
    (out / "sections" / "1.md").write_text("Regenerated text.", encoding="utf-8")
    _write_structure_graph(out, {"1": {"title": "Stabilizers"}}, [["book", "1"]])
    run_id = uuid.uuid4()
    async with session_factory() as session:
        project = await SqlAlchemyProjectRepository(session).get(uuid.UUID(project_id))
        assert await import_single_node(
            project, tmp_path, uuid.UUID(node_id), SqlAlchemyOutlineRepository(session),
            comment_repository=SqlAlchemyCommentRepository(session), run_id=run_id, author_id=project.owner_id,
        )
    items = await _history(authed_client, project_id, node_id)
    assert [(i["kind"], i["current"]) for i in items] == [("run", True), ("edit", False)]
    assert items[0]["runId"] == str(run_id) and items[0]["authorName"]


async def test_a_section_locked_since_the_import_read_it_keeps_its_text(
    authed_client: AsyncClient, session_factory
) -> None:
    """Locked during the run to keep editing it: the run's import still syncs the
    title but never writes its text over the edit."""
    from api.application.graph_import import _write_node

    project_id, node_id = await _setup(authed_client)
    async with session_factory() as session:
        outline = SqlAlchemyOutlineRepository(session)
        snapshot = await outline.get(uuid.UUID(node_id))
    url = _url(project_id, node_id)
    assert (await authed_client.patch(url, json={"contentLocked": True})).status_code == 200
    assert (await authed_client.patch(url, json={"contentMarkdown": BODY + " edited under the lock"})).status_code == 200
    async with session_factory() as session:
        await _write_node(
            SqlAlchemyOutlineRepository(session), SqlAlchemyCommentRepository(session), snapshot,
            {"title": "Retitled by the run", "content_markdown": "The run's text.", "actual_words": 3},
            datetime.now(timezone.utc), issues=None,
        )
    node = (await authed_client.get(url)).json()
    assert node["title"] == "Retitled by the run"
    assert node["contentMarkdown"] == BODY + " edited under the lock" and node["contentLocked"] is True
    assert [i["kind"] for i in await _history(authed_client, project_id, node_id)] == ["edit", "edit"]
