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
        "sections": 3, "drafted": 1, "revised": 1, "edited": 1, "byPeople": 1, "byAssistant": 0, "unknown": 1,
        "suggestions": 0, "runs": 1, "web": False, "models": ["qwen3.8-flash-next"], "editors": 1, "commenters": 1, "digests": 0, "digestsEdited": 0, "alts": 0, "altsConfirmed": 0,
    }
    assert (body["language"], body["enabled"]) == ("cs", False)
    assert body["statement"][0] == "## Jak text vznikl {.unnumbered}"
    assert "Systém navrhl 1 z 3 oddílů a jeho automatická kontrola z nich následně upravila 1." in body["statement"][2]
    assert body["statement"][-1] == "Za obsah textu odpovídají jeho autoři."  # the preview ends as the exports do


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



async def _versions(session_factory, pid, node, *rows) -> None:
    """Insert history rows `(kind, text, author_id, run_id, minutes_ago)` and set the node's text to the last."""
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        for kind, text, author, run_id, ago in rows:
            at = now - timedelta(minutes=ago)
            session.add(SectionVersionRecord(
                id=uuid.uuid4(), project_id=pid, node_id=node, kind=kind, content_markdown=text,
                author_id=author, run_id=run_id, created_at=at, updated_at=at,
            ))
        await session.execute(update(OutlineNodeRecord).where(OutlineNodeRecord.id == node).values(content_markdown=rows[-1][1]))
        await session.commit()


async def test_the_record_says_only_what_the_history_supports(
    authed_client: AsyncClient, session_factory, seeded_user: User, client_for
) -> None:
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    pid = uuid.UUID(project_id)
    restored, overwritten, assisted, reviewed, parent = [
        uuid.UUID(await _node(authed_client, project_id, t)) for t in ("Obnoveno", "Přepsáno", "Asistent", "Revize", "Rodič")
    ]
    child = uuid.UUID((await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Dítě", "parentId": str(parent)})).json()["id"])
    _, bob = await client_for("bob@example.com", "Bob")
    await share(session_factory, project_id, bob, "editor")
    run_id = uuid.uuid4()
    async with session_factory() as session:
        session.add(RunRecord(id=run_id, project_id=pid, kind=RunKind.full, status=RunStatus.succeeded, work_dir="/tmp/x",
                              started_by=seeded_user.id, queued_at=datetime.now(timezone.utc),
                              options={"outline": "project", "llm_model": "m", "enable_web_rag": True}))
        # A review imported without a run (NULL run_id) must not break anything.
        session.add(NodeReviewRoundRecord(id=uuid.uuid4(), project_id=pid, node_id=reviewed, run_id=None, round=1,
                                          before_markdown="a", after_markdown="b", kept=True,
                                          created_at=datetime.now(timezone.utc)))
        await session.execute(update(OutlineNodeRecord).where(OutlineNodeRecord.id == reviewed).values(content_markdown="b"))
        # An inner node with text of its own: not printed, not counted.
        await session.execute(update(OutlineNodeRecord).where(OutlineNodeRecord.id == parent).values(content_markdown="úvod rodiče"))
        await session.execute(update(OutlineNodeRecord).where(OutlineNodeRecord.id == child).values(content_markdown=""))
        await session.commit()
    # Edited and a suggestion accepted, then restored to the system's draft: not a change, nobody named.
    await _versions(session_factory, pid, restored, ("run", "návrh", seeded_user.id, run_id, 30),
                    ("edit", "úprava", bob.id, None, 20), ("suggestion", "návrh asistenta", bob.id, None, 15),
                    ("restore", "návrh", bob.id, None, 10))
    # Edited, then a later run replaced it: Bob's text is gone.
    await _versions(session_factory, pid, overwritten, ("edit", "Bobův", bob.id, None, 30), ("run", "nový", seeded_user.id, run_id, 10))
    # Only accepted copilot suggestions wrote it: the assistant, not people.
    await _versions(session_factory, pid, assisted, ("suggestion", "od asistenta", bob.id, None, 5))

    body = (await authed_client.get(f"/api/v1/projects/{project_id}/provenance")).json()
    by_title = {s["title"]: s for s in body["sections"]}
    assert set(by_title) == {"Obnoveno", "Přepsáno", "Asistent", "Revize"}
    assert (by_title["Obnoveno"]["changedAfterDraft"], by_title["Obnoveno"]["editors"], by_title["Obnoveno"]["suggestions"]) == (
        False, [], [],
    )
    assert (by_title["Přepsáno"]["origin"], by_title["Přepsáno"]["editors"]) == ("system", [])
    assert by_title["Asistent"]["origin"] == "assistant"
    assert (by_title["Revize"]["origin"], by_title["Revize"]["drafts"][0]["runId"]) == ("system", None)
    facts = body["facts"]
    assert (facts["drafted"], facts["byAssistant"], facts["byPeople"], facts["edited"], facts["web"], facts["editors"]) == (
        3, 1, 0, 0, True, 1,
    )


async def test_pruning_keeps_the_text_from_before_the_record(session_factory) -> None:
    """Issue #384: without its `earlier` version, a section a run drafted before history began
    would read as written by people."""
    from api.application.section_history import prune_history
    from api.domain.models import SectionVersion, VersionKind

    class Outline:
        def __init__(self, versions):
            self.versions, self.deleted = versions, []

        async def list_versions(self, node_id):
            return self.versions

        async def delete_versions(self, ids):
            self.deleted += ids

        async def delete_replaced_review_rounds(self, *args, **kwargs):
            return None

    now = datetime.now(timezone.utc)
    node = uuid.uuid4()

    def version(kind, i):
        return SectionVersion(id=uuid.uuid4(), project_id=uuid.uuid4(), node_id=node, kind=kind, content_markdown=str(i),
                              author_id=None, run_id=None, suggestion_id=None, restored_from=None,
                              created_at=now + timedelta(minutes=i), updated_at=now + timedelta(minutes=i))

    versions = [version(VersionKind.EARLIER, 0)] + [version(VersionKind.EDIT, i) for i in range(1, 6)]
    outline = Outline(versions)
    await prune_history(outline, node, "5", keep=2)
    assert versions[0].id not in outline.deleted and len(outline.deleted) == 3


async def test_sections_are_listed_in_outline_order_at_any_depth(authed_client: AsyncClient) -> None:
    """A 12-chapter book built the usual way (chapters first, then their sections): the record,
    the per-section record and the statement's counts follow the outline, not the order the rows
    were created in or their sibling index (issue #410: 1.1, 2.1, 1.2, 2.2)."""
    project_id = (await authed_client.post("/api/v1/projects", json={**PROJECT, "maxOutlineLevels": 3})).json()["id"]
    url = f"/api/v1/projects/{project_id}/outline"

    async def add(title: str, parent: str | None = None) -> str:
        response = await authed_client.post(url, json={"title": title, **({"parentId": parent} if parent else {})})
        assert response.status_code == 201, response.text
        return response.json()["id"]

    chapters = [await add(f"Kapitola {c}") for c in range(1, 13)]
    leaves: dict[str, str] = {}
    for c, chapter in enumerate(chapters, start=1):
        for s in (1, 2):
            leaves[f"{c}.{s}"] = await add(f"Oddíl {c}.{s}", chapter)
    for sub in (1, 2):  # 5.1 gets a third level: 5.1.1 and 5.1.2 print, 5.1 itself does not
        leaves[f"5.1.{sub}"] = await add(f"Pododdíl 5.1.{sub}", leaves["5.1"])
    del leaves["5.1"]
    for number, node_id in leaves.items():
        response = await authed_client.patch(f"{url}/{node_id}", json={"contentMarkdown": f"Text oddílu {number}."})
        assert response.status_code == 200, response.text

    body = (await authed_client.get(f"/api/v1/projects/{project_id}/provenance")).json()
    numbers = [s["number"] for s in body["sections"]]
    expected = sorted(leaves, key=lambda n: tuple(int(p) for p in n.split(".")))
    assert numbers == expected
    assert numbers[:4] == ["1.1", "1.2", "2.1", "2.2"] and numbers[8:11] == ["5.1.1", "5.1.2", "5.2"]
    assert [s["title"] for s in body["sections"]][9] == "Pododdíl 5.1.2"
    assert (body["facts"]["sections"], body["facts"]["byPeople"]) == (len(leaves), len(leaves))
    # The flat outline (the palette's book search, paging with limit/offset) reads in the same order.
    flat = (await authed_client.get(url, params={"format": "flat"})).json()["items"]
    flat_numbers = [n["sectionNumber"] for n in flat]
    assert flat_numbers == sorted(flat_numbers, key=lambda n: tuple(int(p) for p in n.split(".")))
    deep = (await authed_client.get(f"{url}/{leaves['5.1.2']}/provenance")).json()
    assert (deep["number"], deep["title"]) == ("5.1.2", "Pododdíl 5.1.2")
