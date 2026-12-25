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

    # A content-locked section is kept verbatim by the run: editing it is safe, and locking in
    # the same write counts.
    both = await authed_client.patch(url, json={"contentMarkdown": BODY + " typed", "contentLocked": True})
    assert both.status_code == 200 and both.json()["contentLocked"] is True
    kept = await authed_client.patch(url, json={"contentMarkdown": BODY + " again"})
    assert kept.status_code == 200, kept.text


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


async def test_no_lock_is_lifted_while_a_full_run_is_active(authed_client: AsyncClient) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _node_url(project_id, node_id)
    assert (await authed_client.patch(url, json={"contentLocked": True})).status_code == 200
    run = await authed_client.post(f"/api/v1/projects/{project_id}/runs", json={"outline": "project"})
    assert run.status_code in (201, 202), run.text
    assert (await authed_client.patch(url, json={"contentMarkdown": BODY + " edited"})).status_code == 200

    # The import reads the lock when the run finishes: lifting it now would let the run's text
    # replace the edit just made.
    unlock = await authed_client.patch(url, json={"contentLocked": False})
    assert unlock.status_code == 409 and unlock.json()["code"] == "run_active"
    blank = await authed_client.patch(url, json={"contentMarkdown": ""})
    assert blank.status_code == 409 and blank.json()["code"] == "run_active"
    all_ = await authed_client.post(f"/api/v1/projects/{project_id}/outline/unlock-all")
    assert all_.status_code == 409 and all_.json()["code"] == "run_active"
    node = (await authed_client.get(url)).json()
    assert node["contentLocked"] is True and node["contentMarkdown"] == BODY + " edited"

    assert (await authed_client.post(f"/api/v1/runs/{run.json()['id']}/cancel")).status_code in (200, 202)
    assert (await authed_client.patch(url, json={"contentLocked": False})).status_code == 200


async def test_compare_needs_read_access_and_bounds_the_text(
    authed_client: AsyncClient, authed_client_2: AsyncClient
) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _node_url(project_id, node_id) + "/compare"
    assert (await authed_client_2.post(url, json={"text": "x"})).status_code == 404
    assert (await authed_client.post(url, json={"text": "x" * 2_000_001})).status_code == 422


async def test_a_regenerate_run_targeting_the_section_refuses_text_writes_whatever_its_status(
    authed_client: AsyncClient, session_factory
) -> None:
    """`status` is client-settable: the guard asks the runs, not only the flag."""
    import uuid as _uuid
    from datetime import datetime, timezone

    from api.domain.models import Run, RunKind, RunOptions, RunStatus
    from api.infrastructure.db.run_repository import SqlAlchemyRunRepository

    project_id, node_id = await _setup(authed_client)
    async with session_factory() as session:
        await SqlAlchemyRunRepository(session).add(
            Run(
                id=_uuid.uuid4(), project_id=_uuid.UUID(project_id), kind=RunKind.regenerate_section,
                status=RunStatus.queued, options=RunOptions(outline="project"), base_run_id=None,
                target_node_id=_uuid.UUID(node_id), target_node_previous_status=None, work_dir="/tmp/x",
                exit_code=None, error=None, cancel_requested=False, locked_by=None, heartbeat_at=None,
                queued_at=datetime.now(timezone.utc), started_at=None, finished_at=None,
                total_tokens=None, total_cost_usd=None, started_by=None,
            )
        )
    response = await authed_client.patch(_node_url(project_id, node_id), json={"contentMarkdown": BODY + " x"})
    assert response.status_code == 409 and response.json()["code"] == "node_generating"


async def test_a_second_full_run_cannot_lift_the_locks_of_an_active_one(authed_client: AsyncClient) -> None:
    project_id, node_id = await _setup(authed_client)
    url = _node_url(project_id, node_id)
    assert (await authed_client.patch(url, json={"contentLocked": True})).status_code == 200
    first = await authed_client.post(f"/api/v1/projects/{project_id}/runs", json={"outline": "project"})
    assert first.status_code in (201, 202), first.text
    second = await authed_client.post(
        f"/api/v1/projects/{project_id}/runs", json={"outline": "project", "unlockAll": True}
    )
    assert second.status_code == 409 and second.json()["code"] == "run_active"
    assert (await authed_client.get(url)).json()["contentLocked"] is True
