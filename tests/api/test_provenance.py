"""How the text came to be (issue #384): the record per book and per section, built from the
section history, and the facts and statement an export closes with."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy import update

from api.domain.models import RunKind, RunStatus, User
from api.infrastructure.cli import book_command
from api.infrastructure.db.models import (
    NodeReviewRoundRecord,
    OutlineNodeRecord,
    RunRecord,
    SectionVersionRecord,
)
from tests.api.conftest import share

PROJECT = {"title": "Služby", "subtitle": "", "authors": ["K. Novotná"], "topic": "služby", "language": "cs"}


async def _node(client: AsyncClient, project_id: str, title: str) -> str:
    return (await client.post(f"/api/v1/projects/{project_id}/outline", json={"title": title})).json()["id"]


async def _book(authed_client: AsyncClient, session_factory, seeded_user: User, client_for) -> dict:
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    pid = uuid.UUID(project_id)
    upload = await authed_client.post("/api/v1/files", files={"file": ("vargo2004.md", b"# Vargo\n\nText.", "text/markdown")})
    source = (await authed_client.post(f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]})).json()
    drafted, written, old, empty = [
        await _node(authed_client, project_id, t) for t in ("Hodnota", "Ekosystémy", "Úvod", "Prázdná")
    ]
    editor, editor_user = await client_for("editor@example.com", "Jiří Dvořák")
    reviewer, reviewer_user = await client_for("reviewer@example.com", "Žofie Řeháková")
    await share(session_factory, project_id, editor_user, "editor")
    await share(session_factory, project_id, reviewer_user, "reviewer")

    draft = f"Hodnota vzniká při užití [kb_{source['kbSourceId']}_page_2]."
    run_id = uuid.uuid4()
    earlier = datetime.now(timezone.utc) - timedelta(hours=2)
    async with session_factory() as session:
        session.add(RunRecord(
            id=run_id, project_id=pid, kind=RunKind.full, status=RunStatus.succeeded, work_dir="/tmp/x",
            started_by=seeded_user.id, queued_at=earlier, started_at=earlier, finished_at=earlier,
            options={"outline": "project", "llm_model": "qwen3.8-flash-next"},
        ))
        await session.flush()
        session.add(SectionVersionRecord(
            id=uuid.uuid4(), project_id=pid, node_id=uuid.UUID(drafted), kind="run", content_markdown=draft,
            author_id=seeded_user.id, run_id=run_id, created_at=earlier, updated_at=earlier,
        ))
        for number, kept in ((1, True), (2, False)):
            session.add(NodeReviewRoundRecord(
                id=uuid.uuid4(), project_id=pid, node_id=uuid.UUID(drafted), run_id=run_id, round=number,
                before_markdown="návrh", after_markdown=draft, kept=kept, created_at=earlier,
            ))
        await session.execute(update(OutlineNodeRecord).where(OutlineNodeRecord.id == uuid.UUID(drafted)).values(content_markdown=draft))
        # Text from before the record began: no version at all.
        await session.execute(update(OutlineNodeRecord).where(OutlineNodeRecord.id == uuid.UUID(old)).values(content_markdown="Starý text."))
        await session.commit()
    url = f"/api/v1/projects/{project_id}/outline"
    assert (await editor.patch(f"{url}/{drafted}", json={"contentMarkdown": draft + " Upraveno."})).status_code == 200
    assert (await editor.patch(f"{url}/{written}", json={"contentMarkdown": "Napsáno člověkem."})).status_code == 200
    await reviewer.post(f"{url}/{drafted}/comments", json={"bodyMarkdown": "Doplňte zdroj."})
    return {"project_id": project_id, "drafted": drafted, "written": written, "old": old, "empty": empty,
            "editor": editor, "reviewer": reviewer}


async def test_the_book_record_and_its_statement(
    authed_client: AsyncClient, session_factory, seeded_user: User, client_for
) -> None:
    book = await _book(authed_client, session_factory, seeded_user, client_for)
    response = await book["reviewer"].get(f"/api/v1/projects/{book['project_id']}/provenance")  # any member reads it
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(s["title"], s["origin"]) for s in body["sections"]] == [
        ("Hodnota", "system"), ("Ekosystémy", "people"), ("Úvod", "unknown"),
    ]
    drafted = body["sections"][0]
    assert drafted["drafts"] == [{
        "runId": drafted["drafts"][0]["runId"], "at": drafted["drafts"][0]["at"], "startedBy": seeded_user.display_name,
        "model": "qwen3.8-flash-next", "reviewRounds": 2, "revisedRounds": 1, "sources": ["vargo2004.md"],
    }]
    assert (drafted["changedAfterDraft"], drafted["editors"], drafted["commenters"]) == (
        True, ["Jiří Dvořák"], ["Žofie Řeháková"],
    )
    assert body["facts"] == {
        "sections": 3, "drafted": 1, "revised": 1, "edited": 1, "byPeople": 1, "unknown": 1, "suggestions": 0,
        "models": ["qwen3.8-flash-next"], "editors": ["Jiří Dvořák"], "commenters": ["Žofie Řeháková"],
    }
    assert (body["language"], body["enabled"]) == ("cs", False)
    assert body["statement"][0] == "## Jak text vznikl {.unnumbered}"
    assert "Systém navrhl 1 z 3 oddílů a jeho automatická kontrola z nich následně upravila 1." in body["statement"][2]


async def test_the_section_record_and_who_may_read_it(
    authed_client: AsyncClient, session_factory, seeded_user: User, client_for
) -> None:
    book = await _book(authed_client, session_factory, seeded_user, client_for)
    base = f"/api/v1/projects/{book['project_id']}/outline"
    section = (await authed_client.get(f"{base}/{book['written']}/provenance")).json()
    assert (section["origin"], section["editors"], section["drafts"]) == ("people", ["Jiří Dvořák"], [])
    assert (await authed_client.get(f"{base}/{book['empty']}/provenance")).status_code == 204
    other = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    assert (await authed_client.get(f"/api/v1/projects/{other}/outline/{book['written']}/provenance")).status_code == 404
    stranger, _ = await client_for("stranger@example.com")
    assert (await stranger.get(f"/api/v1/projects/{book['project_id']}/provenance")).status_code == 404


async def test_the_setting_and_the_facts_an_export_receives(
    authed_client: AsyncClient, session_factory, seeded_user: User, client_for, tmp_path: Path
) -> None:
    from api.application.provenance import build_record
    from api.core.settings import get_settings
    from api.domain.models import RunOptions
    from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
    from api.infrastructure.db.provenance_repository import SqlAlchemyProvenanceRepository

    book = await _book(authed_client, session_factory, seeded_user, client_for)
    changed = await authed_client.patch(f"/api/v1/projects/{book['project_id']}", json={"aiStatement": True})
    assert changed.json()["aiStatement"] is True
    assert (await authed_client.get(f"/api/v1/projects/{book['project_id']}/provenance")).json()["enabled"] is True
    async with session_factory() as session:
        nodes = await SqlAlchemyOutlineRepository(session).list(uuid.UUID(book["project_id"]))
        record = await build_record(SqlAlchemyProvenanceRepository(session), uuid.UUID(book["project_id"]), nodes, [])
    assert (record.facts.drafted, record.facts.sections) == (1, 3)
    assert record.sections[0].drafts[0].sources == []  # without the sources' names nothing is named
    # The CLI gets the facts only when the option is on and the export wrote them.
    facts = tmp_path / book_command.AI_USE_FILENAME
    on = RunOptions(outline="project", ai_statement=True)
    assert "--ai-use" not in book_command.build_command(tmp_path, on, get_settings())[0]
    facts.write_text(json.dumps({"sections": 1}), encoding="utf-8")
    argv = book_command.build_command(tmp_path, on, get_settings())[0]
    assert argv[argv.index("--ai-use") + 1] == str(facts)
    off = RunOptions(outline="project")
    assert "--ai-use" not in book_command.build_command(tmp_path, off, get_settings())[0]
