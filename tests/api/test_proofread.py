"""Issue #200 phase 4: the on-demand proofread (`verb: "proofread"` and
`POST .../outline/{nodeId}/proofread`), against the engine's fake LLM whose
copy-editor fixes the planted typo `teh`."""
from __future__ import annotations

import pytest_asyncio
from httpx import AsyncClient

from api.application.revisions import RevisionRunner
from fake_llm import FakeLLM

PROJECT = {"title": "Kniha", "subtitle": "S", "authors": ["Ada"], "topic": "plánování", "language": "cs"}
BODY = 'Plánovač jde k kořenům a "citace" o teh procesech, které čekají ve frontě dlouho.\n\nDruhý odstavec je bez chyby a zůstává.\n'


@pytest_asyncio.fixture
async def session_factory(isolated_session_factory):
    yield isolated_session_factory


async def _project(client: AsyncClient) -> str:
    return (await client.post("/api/v1/projects", json=PROJECT)).json()["id"]


async def _node(client: AsyncClient, project_id: str, title: str, *, parent: str | None = None, content: str = "") -> str:
    body = {"title": title, "summary": "S."}
    if parent:
        body["parentId"] = parent
    node_id = (await client.post(f"/api/v1/projects/{project_id}/outline", json=body)).json()["id"]
    if content:
        patched = await client.patch(f"/api/v1/projects/{project_id}/outline/{node_id}", json={"contentMarkdown": content})
        assert patched.status_code == 200, patched.text
    return node_id


async def _finished(client: AsyncClient, runner: RevisionRunner, comment_id: str) -> dict:
    await runner.wait_idle(20)
    row = (await client.get(f"/api/v1/comments/{comment_id}")).json()
    assert row["status"] != "running", row
    return row


async def test_section_proofread_suggests_typography_and_copy_edits(
    authed_client: AsyncClient, revision_runner: RevisionRunner, fake_llm: FakeLLM
) -> None:
    project_id = await _project(authed_client)
    node_id = await _node(authed_client, project_id, "Plánování", content=BODY)
    started = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node_id}/revisions", json={"verb": "proofread"}
    )
    assert started.status_code == 202, started.text
    card = started.json()["suggestion"]
    assert card["payload"]["verb"] == "proofread" and card["payload"]["instruction"] == ""
    done = await _finished(authed_client, revision_runner, card["id"])
    assert done["status"] == "pending"
    payload = done["payload"]
    kinds = {h["removed"]: h["kind"] for h in payload["hunks"]}
    assert "typography" in kinds.values() and "spelling" in kinds.values()
    replacement = payload["replacementMarkdown"]
    assert "ke kořenům" in replacement and "„citace“" in replacement and "o the procesech" in replacement
    assert [c.model for c in fake_llm.chat_calls("CopyEdits")]  # the copy-editor was asked

    # accept only the copy-edit hunk
    index = next(i for i, h in enumerate(payload["hunks"]) if h["kind"] == "spelling")
    accepted = await authed_client.post(f"/api/v1/suggestions/{card['id']}/accept", json={"hunkIndexes": [index]})
    assert accepted.status_code == 200, accepted.text
    text = accepted.json()["node"]["contentMarkdown"]
    assert "o the procesech" in text and "k kořenům" in text and '"citace"' in text


async def test_range_proofread_and_validation(authed_client: AsyncClient, revision_runner: RevisionRunner) -> None:
    project_id = await _project(authed_client)
    node_id = await _node(authed_client, project_id, "Plánování", content=BODY)
    url = f"/api/v1/projects/{project_id}/outline/{node_id}/revisions"
    rejected = await authed_client.post(url, json={"verb": "proofread", "instruction": "Make it nicer."})
    assert rejected.status_code == 422
    quote = "o teh procesech"
    start = BODY.index(quote)
    anchor = {"quote": quote, "prefix": BODY[start - 20 : start], "suffix": BODY[start + len(quote) : start + len(quote) + 20],
              "start": start, "end": start + len(quote)}
    started = await authed_client.post(url, json={"verb": "proofread", "scope": "range", "anchor": anchor})
    assert started.status_code == 202, started.text
    done = await _finished(authed_client, revision_runner, started.json()["suggestion"]["id"])
    assert [h["removed"] for h in done["payload"]["hunks"]] and all(
        start <= h["start"] and h["end"] <= start + len(quote) for h in done["payload"]["hunks"]
    )


async def test_chapter_proofread_fans_out_to_its_sections(
    authed_client: AsyncClient, revision_runner: RevisionRunner, fake_llm: FakeLLM
) -> None:
    project_id = await _project(authed_client)
    chapter = await _node(authed_client, project_id, "Kapitola")
    first = await _node(authed_client, project_id, "První", parent=chapter, content=BODY)
    second = await _node(authed_client, project_id, "Druhá", parent=chapter, content=BODY.replace("teh", "the"))
    await _node(authed_client, project_id, "Prázdná", parent=chapter)
    response = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{chapter}/proofread")
    assert response.status_code == 202, response.text
    cards = response.json()["suggestions"]
    assert {c["nodeId"] for c in cards} == {first, second}
    assert all(c["status"] == "running" and c["payload"]["verb"] == "proofread" for c in cards)
    for card in cards:
        assert (await _finished(authed_client, revision_runner, card["id"]))["status"] == "pending"
    # a section with a proofread already running is skipped; nothing left: 409
    again = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{first}/proofread")
    assert again.status_code == 202
    empty = await _node(authed_client, project_id, "Bez textu")
    nothing = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{empty}/proofread")
    assert nothing.status_code == 409 and nothing.json()["code"] == "section_empty"
