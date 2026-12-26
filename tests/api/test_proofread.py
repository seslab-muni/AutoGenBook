"""Issue #200 phase 4: the on-demand proofread (`verb: "proofread"` and
`POST .../outline/{nodeId}/proofread`), against the engine's fake LLM whose
copy-editor fixes the planted typo `teh`."""
from __future__ import annotations

import pytest_asyncio
from httpx import AsyncClient

from api.application.revisions import RevisionRunner
from api.core.settings import get_settings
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
    for body in ({"instruction": "Make it nicer."}, {"params": {"shorter": True}}, {"threadId": node_id}):
        rejected = await authed_client.post(url, json={"verb": "proofread", **body})
        assert rejected.status_code == 422, body
    quote = "o teh procesech"
    start = BODY.index(quote)
    anchor = {"quote": quote, "prefix": BODY[start - 20 : start], "suffix": BODY[start + len(quote) : start + len(quote) + 20],
              "start": start, "end": start + len(quote)}
    started = await authed_client.post(url, json={"verb": "proofread", "scope": "range", "anchor": anchor})
    assert started.status_code == 202, started.text
    card_id = started.json()["suggestion"]["id"]
    done = await _finished(authed_client, revision_runner, card_id)
    hunks = done["payload"]["hunks"]
    assert hunks and all(start <= h["start"] and h["end"] <= start + len(quote) for h in hunks)
    # a range proofread accepts hunk by hunk like a section one
    accepted = await authed_client.post(f"/api/v1/suggestions/{card_id}/accept", json={"hunkIndexes": [0]})
    assert accepted.status_code == 200, accepted.text
    assert "o the procesech" in accepted.json()["node"]["contentMarkdown"]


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
    empty = await _node(authed_client, project_id, "Bez textu")
    nothing = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{empty}/proofread")
    assert nothing.status_code == 409 and nothing.json()["code"] == "section_empty"
    await authed_client.patch(f"/api/v1/projects/{project_id}/outline/{second}", json={"status": "drafting"})
    generating = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{second}/proofread")
    assert generating.status_code == 409 and generating.json()["code"] == "node_generating"


async def test_running_sections_are_skipped_and_proofreads_have_their_own_cap(
    app, authed_client: AsyncClient, revision_runner: RevisionRunner, fake_llm: FakeLLM
) -> None:
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"proofread_max_sections": 3, "revision_max_per_user": 1}
    )
    fake_llm.latency_s = 3.0
    project_id = await _project(authed_client)
    chapter = await _node(authed_client, project_id, "Kapitola")
    sections = [await _node(authed_client, project_id, f"Oddíl {i}", parent=chapter, content=BODY) for i in range(4)]
    one = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{sections[0]}/proofread")
    assert one.status_code == 202
    # the running section is skipped; the other three exceed the cap of 3 with the one running
    over = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{chapter}/proofread")
    assert over.status_code == 429 and over.json()["code"] == "too_many_proofreads"
    two = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{sections[1]}/proofread")
    assert two.status_code == 202
    # running proofreads do not count against the revision cap
    other = await _node(authed_client, project_id, "Jinde", content=BODY)
    revise = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{other}/revisions", json={"instruction": "Add a sentence."}
    )
    assert revise.status_code == 202, revise.text
    await revision_runner.wait_idle(30)


async def test_a_queued_proofread_waits_for_a_slot_then_times_out_on_its_own_clock(
    app, authed_client: AsyncClient, revision_runner: RevisionRunner, fake_llm: FakeLLM
) -> None:
    revision_runner._settings = revision_runner._settings.model_copy(
        update={"proofread_concurrency": 1, "proofread_timeout_s": 1.5}
    )
    revision_runner._proofread_slots = None
    fake_llm.latency_s = 3.0
    project_id = await _project(authed_client)
    chapter = await _node(authed_client, project_id, "Kapitola")
    for i in range(2):
        await _node(authed_client, project_id, f"Oddíl {i}", parent=chapter, content=BODY)
    cards = (await authed_client.post(f"/api/v1/projects/{project_id}/outline/{chapter}/proofread")).json()["suggestions"]
    await revision_runner.wait_idle(30)
    rows = [(await authed_client.get(f"/api/v1/comments/{c['id']}")).json() for c in cards]
    # each failed on its own 1.5 s clock (the second waited ~1.5 s in the queue first, which did not count)
    assert [r["status"] for r in rows] == ["failed", "failed"]
    assert all(r["payload"]["error"]["code"] == "timeout" for r in rows)


def test_malformed_polish_settings_fall_back_and_keep_the_model(revision_runner: RevisionRunner) -> None:
    revision_runner._env = {"AUTOGENBOOK_POLISH_MAX_TOKENS": "lots", "AUTOGENBOOK_PROOFREAD_MODEL": "editor-model"}
    revision_runner._polish = None
    settings = revision_runner.polish_settings()
    assert settings.proofread_models == ("editor-model",) and settings.max_tokens == 6000


async def test_a_retired_deployment_proofread_model_gives_way_to_the_projects(
    authed_client: AsyncClient, revision_runner: RevisionRunner, fake_llm: FakeLLM
) -> None:
    """Issue #433: `AUTOGENBOOK_PROOFREAD_MODEL` the endpoint no longer offers - the
    project's model proofreads, and the card says which one did."""
    revision_runner._env = {**(revision_runner._env or {}), "AUTOGENBOOK_PROOFREAD_MODEL": "retired-editor"}
    revision_runner._polish = None
    created = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()
    fake_llm.served_models = (created["llmModel"],)
    node_id = await _node(authed_client, created["id"], "Plánování", content=BODY)
    started = await authed_client.post(
        f"/api/v1/projects/{created['id']}/outline/{node_id}/revisions", json={"verb": "proofread"}
    )
    assert started.status_code == 202, started.text
    done = await _finished(authed_client, revision_runner, started.json()["suggestion"]["id"])
    assert done["status"] == "pending", done["payload"].get("error")
    assert done["payload"]["model"] == created["llmModel"]
    assert any("retired-editor" in w and created["llmModel"] in w for w in done["payload"]["warnings"])
    assert "o the procesech" in done["payload"]["replacementMarkdown"]
