"""Issue #310: the engine's `section_revisions/<key>.json` becomes the
section's revision rounds (`node_review_rounds`), served per section."""
from __future__ import annotations

import dataclasses
import json
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application.graph_import import import_graph
from api.application.review_rounds import parse_rounds, round_counts
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from tests.api.test_review_import import BODY, Q1, _issue, _review, _write

BEFORE = "Stabilizer codes protect information.\n\nThe generators of S must pairwise commute.\n"


def _round(number: int, before: str, after: str, *outcomes: str, new: int = 0, kept: bool | None = None) -> dict:
    issues = [
        {"type": "coverage", "severity": "major", "description": f"Issue {n}.", "required_fix": "Fix.",
         "quote": "", "start": None, "end": None, "outcome": outcome, "note": "", "open_quote": "",
         "open_start": None, "open_end": None}
        for n, outcome in enumerate(outcomes, start=1)
    ]
    new_issues = [{"type": "redundancy", "severity": "critical", "description": "Repeats.", "required_fix": "Cut."}] * new
    out = {"round": number, "before": before, "after": after, "summary": "Revised.", "issues": issues, "new_issues": new_issues}
    return out if kept is None else {**out, "kept": kept}


def _write_rounds(work: Path, *rounds: dict) -> None:
    folder = work / "out" / "section_revisions"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "1.json").write_text(json.dumps({"version": 1, "rounds": list(rounds)}), encoding="utf-8")


def test_parse_rounds_computes_hunks_and_the_counts() -> None:
    rounds = parse_rounds({"rounds": [
        _round(2, BODY, BODY + "More.\n", "fixed"),
        _round(1, BEFORE, BODY, "fixed", "open", "bogus", new=1),
        {"round": 0}, "junk",
    ]})
    assert [r.round for r in rounds] == [1, 2]
    first = rounds[0]
    assert [i["outcome"] for i in first.issues] == ["fixed", "open", "unchecked"]
    assert first.new_issues[0]["severity"] == "major"
    # Applying the hunks to `before` gives `after`.
    text = first.before
    for hunk in sorted(first.hunks, key=lambda h: h["start"], reverse=True):
        assert text[hunk["start"]:hunk["end"]] == hunk["removed"]
        text = text[: hunk["start"]] + hunk["added"] + text[hunk["end"]:]
    assert text == first.after
    assert round_counts(rounds, 1) == {"revisionRounds": 2, "raisedIssues": 4, "fixedIssues": 2}
    assert round_counts([], 3) == {"revisionRounds": 0, "raisedIssues": 3, "fixedIssues": 0}


def test_an_undone_round_is_kept_as_what_happened_but_fixes_and_raises_nothing() -> None:
    """Issue #319: the engine undoes a round that left the section worse (`"kept": false`); the
    text stayed its `before`. Files from before it have no field: their rounds were kept."""
    undone, redo = parse_rounds({"rounds": [
        _round(1, BEFORE, BODY, "fixed", "open", new=1, kept=False),
        _round(2, BEFORE, BEFORE + "More.\n", "fixed", "fixed"),
    ]})
    assert (undone.kept, redo.kept) == (False, True)
    assert undone.after == BODY and undone.hunks  # what the discarded revision did, still shown
    assert round_counts([undone, redo], 0) == {"revisionRounds": 2, "raisedIssues": 2, "fixedIssues": 2}
    (legacy,) = parse_rounds({"rounds": [_round(1, BEFORE, BODY, "fixed")]})
    assert legacy.kept is True


async def test_rounds_are_imported_served_and_replaced_by_the_next_review(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    project_id = (await authed_client.post(
        "/api/v1/projects", json={"title": "T", "subtitle": "S", "authors": ["A"], "topic": "x"}
    )).json()["id"]
    node_id = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()["id"]
    work = tmp_path / "run"

    async def run_import() -> None:
        async with session_factory() as session:
            project = await SqlAlchemyProjectRepository(session).get(uuid.UUID(project_id))
            outline = SqlAlchemyOutlineRepository(session)
            node = await outline.get(uuid.UUID(node_id))
            assert project and node
            if node.cli_key != "1":
                await outline.update(dataclasses.replace(node, cli_key="1"), fields=("cli_key",))
            await import_graph(
                project, work, outline, SqlAlchemySourceRepository(session),
                comment_repository=SqlAlchemyCommentRepository(session), run_id=uuid.uuid4(),
            )

    # The revised review still has the issue the verifier found open: its card links to it.
    open_issue = _issue(description="Issue 2.", quote=Q1)
    _write(work, _review(open_issue), revised=True)
    _write_rounds(work, _round(1, BEFORE, BODY, "fixed", "open"))
    await run_import()

    url = f"/api/v1/projects/{project_id}/outline/{node_id}/review-rounds"
    rounds = (await authed_client.get(url)).json()["rounds"]
    assert len(rounds) == 1 and rounds[0]["before"] == BEFORE and rounds[0]["after"] == BODY
    assert rounds[0]["kept"] is True
    assert rounds[0]["hunks"] and {"start", "end", "removed", "added"} <= set(rounds[0]["hunks"][0])
    fixed, still_open = rounds[0]["issues"]
    assert fixed["outcome"] == "fixed" and fixed["commentId"] is None
    card = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}/comments?kind=review")).json()["items"][0]
    assert still_open["outcome"] == "open" and still_open["commentId"] == card["id"]
    assert still_open["commentStatus"] == "open" and still_open["requiredFix"] == "Fix."
    summary = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}")).json()["reviewSummary"]
    assert (summary["revisionRounds"], summary["raisedIssues"], summary["fixedIssues"]) == (1, 2, 1)
    node = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}")).json()
    assert summary["textHash"] == node["contentHash"]  # the text the run imported

    # The author's edit leaves the rounds alone.
    await authed_client.patch(f"/api/v1/projects/{project_id}/outline/{node_id}", json={"contentMarkdown": "Edited.\n"})
    assert len((await authed_client.get(url)).json()["rounds"]) == 1

    # A run without a review of the section leaves them too.
    (work / "out" / "section_reviews" / "1_revised.json").unlink()
    await run_import()
    assert len((await authed_client.get(url)).json()["rounds"]) == 1

    # A new review without a revision replaces them with none.
    _write(work, _review(ok=True), revised=False)
    (work / "out" / "section_revisions" / "1.json").unlink()
    await run_import()
    assert (await authed_client.get(url)).json() == {"rounds": []}
    summary = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}")).json()["reviewSummary"]
    assert summary["revisionRounds"] == 0 and summary["fixedIssues"] == 0

    assert (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{uuid.uuid4()}/review-rounds")).status_code == 404


def test_offsets_and_hunks_are_code_points() -> None:
    before = "The set \U0001d4ae is closed. Old words here.\n"
    after = "The set \U0001d4ae is closed. New words here.\n"
    raw = _round(1, before, after, "fixed")
    raw["issues"][0].update(quote="Old words", start=before.index("Old"), end=before.index("Old") + 9)
    (parsed,) = parse_rounds({"rounds": [raw]})
    issue = parsed.issues[0]
    assert before[issue["start"]:issue["end"]] == "Old words"
    (hunk,) = parsed.hunks
    assert before[hunk["start"]:hunk["end"]] == hunk["removed"] and "Old" in hunk["removed"]


async def test_a_malformed_or_missing_rounds_file_keeps_the_cards(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    from tests.api.test_review_import import _env

    session, env = await _env(session_factory, tmp_path)
    async with session:
        revised = {**_review(_issue()), "revision_rounds": 1}
        _write(env.work, revised, revised=True)
        folder = env.work / "out" / "section_revisions"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "1.json").write_text('{"rounds": [{"round": 1, "issues": 5}]}', encoding="utf-8")
        await env.full()
        assert len(await env.rows()) == 1
        node = await env.outline.get(env.node.id)
        # Revised, but no usable rounds: no numbers rather than wrong ones.
        assert node is not None and "fixedIssues" not in node.review_summary
        assert await env.comments.list_review_rounds(env.node.id) == []

        (folder / "1.json").unlink()
        await env.full()
        node = await env.outline.get(env.node.id)
        assert node is not None and "revisionRounds" not in node.review_summary


async def test_an_undone_round_is_served_with_kept_false_and_its_fixed_issue_keeps_its_card(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    project_id = (await authed_client.post(
        "/api/v1/projects", json={"title": "T", "subtitle": "S", "authors": ["A"], "topic": "x"}
    )).json()["id"]
    node_id = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()["id"]
    work = tmp_path / "run"
    # The undone round "fixed" issue 1 in a text that was not kept: the card is still open.
    _write(work, _review(_issue(description="Issue 1.", quote=Q1)), revised=True)
    _write_rounds(work, _round(1, BEFORE, BODY, "fixed", new=1, kept=False), _round(2, BEFORE, BODY, "open"))
    async with session_factory() as session:
        project = await SqlAlchemyProjectRepository(session).get(uuid.UUID(project_id))
        outline = SqlAlchemyOutlineRepository(session)
        node = await outline.get(uuid.UUID(node_id))
        assert project and node
        await outline.update(dataclasses.replace(node, cli_key="1"), fields=("cli_key",))
        await import_graph(
            project, work, outline, SqlAlchemySourceRepository(session),
            comment_repository=SqlAlchemyCommentRepository(session), run_id=uuid.uuid4(),
        )

    served, redo = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}/review-rounds")).json()["rounds"]
    assert redo["kept"] is True and redo["before"] == served["before"]
    card = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}/comments?kind=review")).json()["items"][0]
    assert served["kept"] is False and served["issues"][0]["outcome"] == "fixed"
    assert served["issues"][0]["commentId"] == card["id"]
    summary = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}")).json()["reviewSummary"]
    assert (summary["revisionRounds"], summary["raisedIssues"], summary["fixedIssues"]) == (2, 1, 0)


@pytest.mark.parametrize("respaced", [False, True])
async def test_a_removed_citation_is_not_fixed_and_links_to_the_claim_it_left(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path, respaced: bool
) -> None:
    """Issue #363: a round that removed a citation the check found unsupported and kept the
    sentence did not fix it. The sentence is an open `unsupported_claim` card, counted like any
    other open issue, and the round's issue links to it - also when a later pass changed the
    sentence's typography (`respaced`: the round's text has a double space the final one lost)."""
    project_id = (await authed_client.post(
        "/api/v1/projects", json={"title": "T", "subtitle": "S", "authors": ["A"], "topic": "x"}
    )).json()["id"]
    node_id = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()["id"]
    work = tmp_path / "run"
    sentence = "The generators of S must pairwise commute, otherwise the group contains minus identity."
    claim = _issue(type="unsupported_claim", description="The cited excerpt did not state this sentence.", quote=sentence)
    _write(work, _review(claim), revised=True)
    after = BODY.replace("must pairwise", "must  pairwise") if respaced else BODY
    in_after = sentence.replace("must pairwise", "must  pairwise") if respaced else sentence
    removed = _round(1, BEFORE, after, "citation_removed")
    removed["issues"][0].update(
        type="unsupported_citation", note="The citation was removed.", open_quote=in_after,
        open_start=after.index(in_after), open_end=after.index(in_after) + len(in_after),
    )
    _write_rounds(work, removed)
    async with session_factory() as session:
        project = await SqlAlchemyProjectRepository(session).get(uuid.UUID(project_id))
        outline = SqlAlchemyOutlineRepository(session)
        node = await outline.get(uuid.UUID(node_id))
        assert project and node
        await outline.update(dataclasses.replace(node, cli_key="1"), fields=("cli_key",))
        await import_graph(
            project, work, outline, SqlAlchemySourceRepository(session),
            comment_repository=SqlAlchemyCommentRepository(session), run_id=uuid.uuid4(),
        )

    base = f"/api/v1/projects/{project_id}/outline/{node_id}"
    (served,) = (await authed_client.get(f"{base}/review-rounds")).json()["rounds"]
    (issue,) = served["issues"]
    card = (await authed_client.get(f"{base}/comments?kind=review")).json()["items"][0]
    assert issue["outcome"] == "citation_removed" and issue["note"] == "The citation was removed."
    assert after[issue["openStart"] : issue["openEnd"]] == in_after
    assert issue["commentId"] == card["id"] and issue["commentStatus"] == "open"
    node = (await authed_client.get(base)).json()
    assert (node["reviewSummary"]["raisedIssues"], node["reviewSummary"]["fixedIssues"]) == (1, 0)
    outline_nodes = (await authed_client.get(f"/api/v1/projects/{project_id}/outline")).json()
    row = next(n for n in (outline_nodes["items"] if isinstance(outline_nodes, dict) else outline_nodes) if n["id"] == node_id)
    assert row["openMajorIssueCount"] == 1


def test_a_repaired_citation_keeps_its_outcome_and_what_changed() -> None:
    """A2b: the engine's repair of an unsupported citation (re-cited / rewritten) is a resolution of
    its own, with the sentence before and after and the key cited instead."""
    recited = _round(1, BEFORE, BODY, "recited", "rewritten")
    recited["issues"][0]["repair"] = {"before": "A claim [kb_a].", "after": "A claim [kb_b].", "keys": ["kb_a"], "new_key": "kb_b"}
    recited["issues"][1]["note"] = "Rewritten to what the cited excerpt states."
    (parsed,) = parse_rounds({"rounds": [recited]})
    first, second = parsed.issues
    assert first["outcome"] == "recited" and first["repair"] == {"before": "A claim [kb_a].", "after": "A claim [kb_b].", "newKey": "kb_b"}
    assert second["outcome"] == "rewritten" and "repair" not in second and second["note"]
