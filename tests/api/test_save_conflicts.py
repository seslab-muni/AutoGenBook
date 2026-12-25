"""A save never silently replaces text its author has not seen (issue #364):
the section's text is refused while a run is about to replace it, the hash
precondition covers a LaTeX-only section too, and `POST .../compare` shows
what a save would change."""
from __future__ import annotations

import hashlib

from httpx import AsyncClient

from tests.api.test_revisions import BODY, _setup


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _node_url(project_id: str, node_id: str) -> str:
    return f"/api/v1/projects/{project_id}/outline/{node_id}"


async def test_a_text_write_is_refused_while_a_regenerate_run_writes_the_section(authed_client: AsyncClient) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _node_url(project_id, node_id)
    assert (await authed_client.patch(url, json={"status": "drafting"})).status_code == 200

    response = await authed_client.patch(url, json={"contentMarkdown": BODY + " typed"})
    assert response.status_code == 409 and response.json()["code"] == "node_generating"
    assert (await authed_client.get(url)).json()["contentMarkdown"] == BODY
    # Not a text change: nothing for the run to overwrite.
    assert (await authed_client.patch(url, json={"contentMarkdown": BODY})).status_code == 200
    assert (await authed_client.patch(url, json={"title": "Renamed"})).status_code == 200


async def test_a_text_write_is_refused_on_an_unlocked_section_while_a_full_run_is_active(
    authed_client: AsyncClient,
) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _node_url(project_id, node_id)
    run = await authed_client.post(f"/api/v1/projects/{project_id}/runs", json={"outline": "project"})
    assert run.status_code in (201, 202), run.text

    refused = await authed_client.patch(url, json={"contentMarkdown": BODY + " typed"})
    assert refused.status_code == 409 and refused.json()["code"] == "run_active"
    assert (await authed_client.get(url)).json()["contentMarkdown"] == BODY

    # A content-locked section is kept verbatim by the run: editing it is safe.
    assert (await authed_client.patch(url, json={"contentLocked": True})).status_code == 200
    kept = await authed_client.patch(url, json={"contentMarkdown": BODY + " typed"})
    assert kept.status_code == 200, kept.text
    # Locking in the same write counts too.
    assert (await authed_client.patch(url, json={"contentLocked": False})).status_code == 200
    both = await authed_client.patch(url, json={"contentMarkdown": BODY + " again", "contentLocked": True})
    assert both.status_code == 200 and both.json()["contentLocked"] is True


async def test_the_hash_precondition_covers_a_latex_only_section(authed_client: AsyncClient) -> None:
    project_id, node_id = await _setup(authed_client, content="")
    url = _node_url(project_id, node_id)
    latex = r"\section{A} Text."
    assert (await authed_client.patch(url, json={"contentLatex": latex})).status_code == 200

    ok = await authed_client.patch(url, json={"contentLatex": latex + " more", "expectedContentHash": _sha(latex)})
    assert ok.status_code == 200, ok.text
    stale = await authed_client.patch(url, json={"contentLatex": latex + " other", "expectedContentHash": _sha(latex)})
    assert stale.status_code == 409
    assert stale.json()["code"] == "content_conflict"
    assert stale.json()["currentContentHash"] == _sha(latex + " more")
    assert (await authed_client.get(url)).json()["contentLatex"] == latex + " more"
    # Compared with the LaTeX the editor edits.
    compared = (await authed_client.post(url + "/compare", json={"text": latex})).json()
    assert compared["content"] == latex + " more" and compared["contentHash"] == _sha(latex + " more")
    assert [(h["removed"], h["added"]) for h in compared["hunks"]] == [(" more", "")]


async def test_compare_returns_the_stored_text_and_the_edits_to_the_sent_one(authed_client: AsyncClient) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _node_url(project_id, node_id) + "/compare"
    mine = BODY.replace("pairwise commute", "commute in pairs").replace("syndromes", "syndromes, the measured parities,")
    assert mine != BODY

    response = await authed_client.post(url, json={"text": mine})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["content"] == BODY and body["contentHash"] == _sha(BODY)
    rebuilt = list(BODY)
    for hunk in sorted(body["hunks"], key=lambda h: h["start"], reverse=True):
        assert "".join(rebuilt[hunk["start"] : hunk["end"]]) == hunk["removed"]
        rebuilt[hunk["start"] : hunk["end"]] = list(hunk["added"])
    assert "".join(rebuilt) == mine

    same = (await authed_client.post(url, json={"text": BODY})).json()
    assert same["hunks"] == []
    # It writes nothing.
    assert (await authed_client.get(_node_url(project_id, node_id))).json()["contentMarkdown"] == BODY
    assert (await authed_client.post(url, json={})).status_code == 422
