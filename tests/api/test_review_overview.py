"""Issue #310: open review issues per node on the outline, and the book-wide
review overview (`GET /projects/{id}/review`)."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application.review_overview import MAX_DESCRIPTION, build_overview, type_group
from api.domain.models import CommentKind, CommentStatus, NodeComment
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository

T0 = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)


def _review(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    description: str,
    *,
    severity: str = "minor",
    issue_type: str = "coverage",
    status: CommentStatus = CommentStatus.OPEN,
    start: int | None = None,
    minutes: int = 0,
) -> NodeComment:
    row_id = uuid.uuid4()
    anchor = None if start is None else {"quote": "q", "prefix": "", "suffix": "", "start": start, "end": start + 1}
    when = T0 + timedelta(minutes=minutes)
    return NodeComment(
        id=row_id, project_id=project_id, node_id=node_id, kind=CommentKind.REVIEW, author_id=None,
        anchor=anchor, status=status, thread_id=row_id, parent_id=None, body_markdown=description,
        payload={"type": issue_type, "severity": severity, "requiredFix": "Fix it."},
        created_at=when, updated_at=when,
    )


def test_first_issue_is_the_first_major_in_reading_order() -> None:
    project, node = uuid.uuid4(), uuid.uuid4()
    rows = [
        _review(project, node, "minor, whole section", minutes=0),
        _review(project, node, "major, late in the text", severity="major", start=90, minutes=1),
        _review(project, node, "major, early in the text", severity="major", start=10, minutes=2),
        _review(project, node, "minor, early", start=1, minutes=3),
    ]
    overview = build_overview(rows)
    assert [s.first_issue.description for s in overview.sections] == ["major, early in the text"]
    assert overview.sections[0].first_issue.severity == "major"

    whole = _review(project, node, "major, whole section", severity="major", minutes=9)
    assert build_overview([*rows, whole]).sections[0].first_issue.description == "major, whole section"


def test_types_are_grouped_by_family_and_sorted_by_count() -> None:
    project, node = uuid.uuid4(), uuid.uuid4()
    rows = [
        _review(project, node, "a", issue_type="consistency:term", severity="major"),
        _review(project, node, "b", issue_type="Consistency"),
        _review(project, node, "c", issue_type="grounding", severity="major"),
        _review(project, node, "d", issue_type="style"),
        _review(project, node, "e", issue_type="  "),
    ]
    types = [(t.type, t.major, t.minor) for t in build_overview(rows).types]
    assert types == [("consistency", 1, 1), ("grounding", 1, 0), ("other", 0, 1), ("style", 0, 1)]
    assert type_group("consistency:term") == "consistency"


def test_a_missing_severity_is_minor() -> None:
    project, node = uuid.uuid4(), uuid.uuid4()
    row = _review(project, node, "No severity.")
    row.payload.pop("severity")
    overview = build_overview([row])
    assert overview.sections[0].first_issue.severity == "minor"
    assert [(t.major, t.minor) for t in overview.types] == [(0, 1)]


def test_a_long_description_is_cut() -> None:
    project, node = uuid.uuid4(), uuid.uuid4()
    first = build_overview([_review(project, node, "word " * 200)]).sections[0].first_issue
    assert len(first.description) == MAX_DESCRIPTION and first.description.endswith("…")
    assert build_overview([]).sections == [] and build_overview([]).types == []


async def _project_with_two_sections(client: AsyncClient) -> tuple[str, str, str]:
    project_id = (await client.post(
        "/api/v1/projects", json={"title": "T", "subtitle": "S", "authors": ["A"], "topic": "x"}
    )).json()["id"]
    chapter = (await client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()["id"]
    first = (await client.post(
        f"/api/v1/projects/{project_id}/outline", json={"title": "One", "parentId": chapter}
    )).json()["id"]
    second = (await client.post(
        f"/api/v1/projects/{project_id}/outline", json={"title": "Two", "parentId": chapter}
    )).json()["id"]
    return project_id, first, second


async def test_outline_counts_and_overview_over_http(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    project_id, first, second = await _project_with_two_sections(authed_client)
    pid, n1, n2 = uuid.UUID(project_id), uuid.UUID(first), uuid.UUID(second)
    async with session_factory() as session:
        repo = SqlAlchemyCommentRepository(session)
        rows = [
            _review(pid, n1, "Needs a proof.", severity="major", issue_type="grounding", start=4),
            _review(pid, n1, "Terse.", minutes=1),
            _review(pid, n1, "Quote gone.", status=CommentStatus.ORPHANED, minutes=2),
            _review(pid, n1, "Dismissed.", severity="major", status=CommentStatus.RESOLVED, minutes=3),
            _review(pid, n2, "Term differs.", issue_type="consistency:term", minutes=4),
        ]
        for row in rows:
            await repo.add(row)
        # Not counted: a superseded (soft-deleted) issue and a reply in an issue's thread.
        superseded = _review(pid, n2, "Superseded.", severity="major", minutes=5)
        await repo.add(superseded)
        await repo.supersede([superseded.id])
        reply_id = uuid.uuid4()
        await repo.add(NodeComment(
            id=reply_id, project_id=pid, node_id=n2, kind=CommentKind.REVIEW, author_id=None, anchor=None,
            status=CommentStatus.OPEN, thread_id=rows[4].id, parent_id=rows[4].id, body_markdown="A reply.",
            payload={"severity": "major"}, created_at=T0, updated_at=T0,
        ))

    items = (await authed_client.get(f"/api/v1/projects/{project_id}/outline")).json()["items"]
    counts = {n["id"]: (n["openMajorIssueCount"], n["openMinorIssueCount"]) for n in items}
    assert counts[first] == (1, 2) and counts[second] == (0, 1)
    # Review rows never count as comments.
    assert all(n["openCommentCount"] == 0 for n in items)
    # A parent carries only its own rows; the client rolls the tree up.
    assert [c for node_id, c in counts.items() if node_id not in (first, second)] == [(0, 0)]

    response = await authed_client.get(f"/api/v1/projects/{project_id}/review")
    assert response.status_code == 200
    body = response.json()
    sections = {s["nodeId"]: s["firstIssue"] for s in body["sections"]}
    assert set(sections) == {first, second}
    assert sections[first]["description"] == "Needs a proof." and sections[first]["severity"] == "major"
    assert sections[first]["commentId"] == str(rows[0].id) and sections[first]["type"] == "grounding"
    assert sections[second]["type"] == "consistency:term"
    assert body["types"] == [
        {"type": "coverage", "major": 0, "minor": 2},
        {"type": "grounding", "major": 1, "minor": 0},
        {"type": "consistency", "major": 0, "minor": 1},
    ]

    # Dismissing the last open issue of a section takes it out of both.
    await authed_client.post(f"/api/v1/comments/{rows[4].id}/resolve")
    body = (await authed_client.get(f"/api/v1/projects/{project_id}/review")).json()
    assert [s["nodeId"] for s in body["sections"]] == [first]
    node = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{second}")).json()
    assert (node["openMajorIssueCount"], node["openMinorIssueCount"]) == (0, 0)

    # A deleted section's issues are gone from the overview.
    await authed_client.delete(f"/api/v1/projects/{project_id}/outline/{first}")
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/review")).json() == {"sections": [], "types": [], "citations": {"checked": 0, "partial": 0, "flagged": 0, "unchecked": 0, "unsupportedClaims": 0}}


async def test_overview_of_an_unknown_project_is_404(authed_client: AsyncClient) -> None:
    response = await authed_client.get(f"/api/v1/projects/{uuid.uuid4()}/review")
    assert response.status_code == 404
