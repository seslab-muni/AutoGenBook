"""Outline import preview, reconciling replace, ETag and budgets (issue #185)."""

from __future__ import annotations

import io
import uuid

from httpx import AsyncClient

PROJECT = {"title": "Widgets", "subtitle": "", "authors": ["Ada"], "topic": "widgets", "totalPagesBudget": 100}


async def _project(client: AsyncClient, **overrides) -> str:
    response = await client.post("/api/v1/projects", json={**PROJECT, **overrides})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _outline(client: AsyncClient, project_id: str) -> tuple[list[dict], str]:
    response = await client.get(f"/api/v1/projects/{project_id}/outline")
    assert response.status_code == 200, response.text
    return response.json()["items"], response.headers["ETag"]


async def _put(client: AsyncClient, project_id: str, tree: list[dict], **headers: str):
    return await client.put(f"/api/v1/projects/{project_id}/outline", json=tree, headers=headers)


def _by_title(items: list[dict]) -> dict[str, dict]:
    return {item["title"]: item for item in items}


async def test_parse_text_previews_an_all_added_draft_and_writes_nothing(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/parse",
        json={"text": "Week 1: Basics (10 pages)\n  What widgets are.\nWeek 2: Advanced"},
    )
    assert response.status_code == 200, response.text
    draft = response.json()
    assert [(n["title"], n["state"], n["targetPages"], n["id"]) for n in draft["nodes"]] == [
        ("Basics", "added", 10.0, None),
        ("Advanced", "added", None, None),
    ]
    assert draft["nodes"][0]["summary"] == "What widgets are."
    assert draft["warnings"] == []
    items, etag = await _outline(authed_client, project_id)
    assert items == [] and response.headers["ETag"] == etag


async def test_parse_diffs_against_the_current_outline(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    assert (await _put(authed_client, project_id, [{"title": "Basics"}, {"title": "Appendix"}])).status_code == 200
    items, _ = await _outline(authed_client, project_id)
    ids = {item["title"]: item["id"] for item in items}
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/parse", json={"text": "- Basic\n- Extras"}
    )
    nodes = response.json()["nodes"]
    assert [(n["title"], n["state"], n["id"], n["renamedFrom"]) for n in nodes] == [
        ("Basic", "matched", ids["Basics"], "Basics"),
        ("Appendix", "removed", ids["Appendix"], None),
        ("Extras", "added", None, None),
    ]


async def test_parse_rejects_both_or_neither_input(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    url = f"/api/v1/projects/{project_id}/outline/parse"
    assert (await authed_client.post(url, json={})).status_code == 422
    assert (await authed_client.post(url, json={"text": "x", "fileId": str(uuid.uuid4())})).status_code == 422


async def _upload(client: AsyncClient, filename: str, content: bytes, content_type: str) -> str:
    response = await client.post("/api/v1/files", files={"file": (filename, content, content_type)})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def test_parse_an_uploaded_docx(authed_client: AsyncClient) -> None:
    from docx import Document

    document = Document()
    document.add_paragraph("Statistics", style="Title")
    document.add_paragraph("Descriptive statistics", style="Heading 1")
    document.add_paragraph("Inference", style="Heading 1")
    buffer = io.BytesIO()
    document.save(buffer)
    project_id = await _project(authed_client)
    file_id = await _upload(
        authed_client,
        "syllabus.docx",
        buffer.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response = await authed_client.post(f"/api/v1/projects/{project_id}/outline/parse", json={"fileId": file_id})
    assert response.status_code == 200, response.text
    assert [n["title"] for n in response.json()["nodes"]] == ["Descriptive statistics", "Inference"]


async def test_parse_rejects_unsupported_and_unreadable_files(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    url = f"/api/v1/projects/{project_id}/outline/parse"
    png = await _upload(authed_client, "photo.png", b"\x89PNG\r\n", "image/png")
    response = await authed_client.post(url, json={"fileId": png})
    assert response.status_code == 415 and response.json()["code"] == "unsupported_outline_file"
    broken = await _upload(authed_client, "broken.docx", b"not a zip", "application/octet-stream")
    response = await authed_client.post(url, json={"fileId": broken})
    assert response.status_code == 422 and response.json()["code"] == "unreadable_outline_file"
    assert (await authed_client.post(url, json={"fileId": str(uuid.uuid4())})).status_code == 404


async def test_replace_fills_missing_budgets_from_the_project_budget(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    response = await _put(
        authed_client,
        project_id,
        [
            {"title": "A", "targetPages": 40, "children": [{"title": "A1"}, {"title": "A2"}]},
            {"title": "B", "children": [{"title": "B1"}, {"title": "B2"}]},
            {"title": "C"},
        ],
    )
    assert response.status_code == 200, response.text
    pages = {item["title"]: item["targetPages"] for item in response.json()["items"]}
    assert pages == {"A": 40, "A1": 20, "A2": 20, "B": 40, "B1": 20, "B2": 20, "C": 20}
    assert _by_title(response.json()["items"])["C"]["wordBudget"] == 20 * 350


async def test_replace_keeps_nodes_by_id_with_content_and_comments(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    await _put(authed_client, project_id, [{"title": "Old", "children": [{"title": "Leaf"}]}, {"title": "Gone"}])
    items, _ = await _outline(authed_client, project_id)
    nodes = _by_title(items)
    leaf_id = nodes["Leaf"]["id"]
    await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{leaf_id}",
        json={"contentMarkdown": "Kept text.", "subPrompt": "Be brief.", "targetPages": 3},
    )
    comment = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{leaf_id}/comments", json={"bodyMarkdown": "Nice."}
    )
    assert comment.status_code == 201, comment.text

    response = await _put(
        authed_client,
        project_id,
        [{"title": "New chapter", "children": [{"id": leaf_id, "title": "Leaf renamed"}]}, {"id": nodes["Old"]["id"], "title": "Old"}],
    )
    assert response.status_code == 200, response.text
    after = _by_title(response.json()["items"])
    assert set(after) == {"New chapter", "Leaf renamed", "Old"}
    leaf = after["Leaf renamed"]
    assert leaf["id"] == leaf_id and leaf["parentId"] == after["New chapter"]["id"]
    assert (leaf["contentMarkdown"], leaf["subPrompt"], leaf["targetPages"]) == ("Kept text.", "Be brief.", 3)
    assert leaf["openCommentCount"] == 1
    threads = await authed_client.get(f"/api/v1/projects/{project_id}/outline/{leaf_id}/comments")
    assert threads.status_code == 200 and threads.json()["total"] == 1


async def test_replace_revives_a_soft_deleted_node_for_undo(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    await _put(authed_client, project_id, [{"title": "Keep"}, {"title": "Delete me"}])
    items, _ = await _outline(authed_client, project_id)
    snapshot = [{"id": item["id"], "title": item["title"]} for item in items]
    victim = _by_title(items)["Delete me"]["id"]
    await authed_client.patch(f"/api/v1/projects/{project_id}/outline/{victim}", json={"contentMarkdown": "Text."})
    assert (await authed_client.delete(f"/api/v1/projects/{project_id}/outline/{victim}")).status_code == 204

    response = await _put(authed_client, project_id, snapshot)
    assert response.status_code == 200, response.text
    restored = _by_title(response.json()["items"])["Delete me"]
    assert (restored["id"], restored["contentMarkdown"]) == (victim, "Text.")


async def test_replace_rejects_unknown_foreign_and_duplicate_ids(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    other_id = await _project(authed_client)
    await _put(authed_client, other_id, [{"title": "Foreign"}])
    foreign = (await _outline(authed_client, other_id))[0][0]["id"]
    for tree in (
        [{"id": str(uuid.uuid4()), "title": "X"}],
        [{"id": foreign, "title": "X"}],
    ):
        assert (await _put(authed_client, project_id, tree)).status_code == 422
    await _put(authed_client, project_id, [{"title": "Mine"}])
    mine = (await _outline(authed_client, project_id))[0][0]["id"]
    duplicate = [{"id": mine, "title": "A"}, {"id": mine, "title": "B"}]
    assert (await _put(authed_client, project_id, duplicate)).status_code == 422


async def test_if_match_guards_replace_and_every_structural_write_bumps_the_etag(
    authed_client: AsyncClient,
) -> None:
    project_id = await _project(authed_client)
    _, etag0 = await _outline(authed_client, project_id)
    created = await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "A"})
    _, etag1 = await _outline(authed_client, project_id)
    assert etag1 != etag0
    await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{created.json()['id']}", json={"title": "Renamed"}
    )
    assert (await _outline(authed_client, project_id))[1] == etag1  # a rename is not structural

    stale = await _put(authed_client, project_id, [{"title": "Z"}], **{"If-Match": etag0})
    assert stale.status_code == 412 and stale.json()["code"] == "outline_changed"
    assert [i["title"] for i in (await _outline(authed_client, project_id))[0]] == ["Renamed"]

    fresh = await _put(authed_client, project_id, [{"title": "Z"}], **{"If-Match": etag1})
    assert fresh.status_code == 200 and fresh.headers["ETag"] != etag1
    created2 = await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Y"})
    assert created2.headers["ETag"] == (await _outline(authed_client, project_id))[1]
    assert (await _put(authed_client, project_id, [], **{"If-Match": "nonsense"})).status_code == 412


async def test_create_accepts_a_client_id_once(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    node_id = str(uuid.uuid4())
    url = f"/api/v1/projects/{project_id}/outline"
    first = await authed_client.post(url, json={"id": node_id, "title": "Optimistic"})
    assert first.status_code == 201 and first.json()["id"] == node_id
    assert (await authed_client.post(url, json={"id": node_id, "title": "Again"})).status_code == 409


async def test_fit_budget_rescales_legacy_one_page_outlines_only_on_request(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client, totalPagesBudget=60)
    url = f"/api/v1/projects/{project_id}/outline"
    # A project from before issue #185: every node created with one page.
    chapter = (await authed_client.post(url, json={"title": "A", "targetPages": 1})).json()
    await authed_client.post(url, json={"title": "A1", "parentId": chapter["id"], "targetPages": 1})
    await authed_client.post(url, json={"title": "B", "targetPages": 1})
    items, _ = await _outline(authed_client, project_id)
    assert {i["targetPages"] for i in items} == {1}  # never rescaled silently

    response = await authed_client.post(f"{url}/fit-budget")
    assert response.status_code == 200, response.text
    pages = {i["title"]: i["targetPages"] for i in response.json()["items"]}
    assert pages == {"A": 30, "A1": 30, "B": 30}


async def test_replace_swaps_kept_siblings_and_moves_a_kept_node_under_a_new_one(
    authed_client: AsyncClient,
) -> None:
    project_id = await _project(authed_client)
    await _put(authed_client, project_id, [{"title": "A"}, {"title": "B"}, {"title": "C"}])
    ids = {i["title"]: i["id"] for i in (await _outline(authed_client, project_id))[0]}
    response = await _put(
        authed_client,
        project_id,
        [
            {"id": ids["B"], "title": "B"},
            {"title": "New", "children": [{"id": ids["C"], "title": "C"}]},
            {"id": ids["A"], "title": "A"},
        ],
    )
    assert response.status_code == 200, response.text
    after = _by_title(response.json()["items"])
    assert [after[t]["sectionNumber"] for t in ("B", "New", "C", "A")] == ["1", "2", "2.1", "3"]
    assert after["C"]["id"] == ids["C"] and after["C"]["parentId"] == after["New"]["id"]
    assert (await _outline(authed_client, project_id))[1] == response.headers["ETag"]


async def test_replace_refuses_children_under_a_kept_content_locked_leaf(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    await _put(authed_client, project_id, [{"title": "Leaf"}])
    leaf = (await _outline(authed_client, project_id))[0][0]["id"]
    url = f"/api/v1/projects/{project_id}/outline/{leaf}"
    await authed_client.patch(url, json={"contentMarkdown": "Text."})
    assert (await authed_client.patch(url, json={"contentLocked": True})).status_code == 200
    response = await _put(authed_client, project_id, [{"id": leaf, "title": "Leaf", "children": [{"title": "Kid"}]}])
    assert response.status_code == 409


async def test_replace_caps_the_outline_size(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    response = await _put(authed_client, project_id, [{"title": f"N{i}"} for i in range(2001)])
    assert response.status_code == 422


async def test_parse_rejects_a_file_over_the_import_limit(authed_client: AsyncClient, monkeypatch) -> None:
    from api.core.settings import get_settings

    monkeypatch.setattr(get_settings(), "outline_import_max_mb", 0)
    project_id = await _project(authed_client)
    file_id = await _upload(authed_client, "plan.md", b"- A\n- B", "text/markdown")
    response = await authed_client.post(f"/api/v1/projects/{project_id}/outline/parse", json={"fileId": file_id})
    assert response.status_code == 413 and response.json()["code"] == "outline_file_too_large"


async def test_nodes_added_one_by_one_keep_the_outline_adding_up(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client, totalPagesBudget=60)
    url = f"/api/v1/projects/{project_id}/outline"
    a = (await authed_client.post(url, json={"title": "A"})).json()
    assert a["targetPages"] == 60
    b = (await authed_client.post(url, json={"title": "B"})).json()
    c = (await authed_client.post(url, json={"title": "C"})).json()
    assert (b["targetPages"], c["targetPages"]) == (30, 20)
    items, _ = await _outline(authed_client, project_id)
    assert sum(i["targetPages"] for i in items if i["parentId"] is None) == 60
    a1 = (await authed_client.post(url, json={"title": "A1", "parentId": a["id"]})).json()
    a2 = (await authed_client.post(url, json={"title": "A2", "parentId": a["id"]})).json()
    chapter = _by_title((await _outline(authed_client, project_id))[0])
    assert a1["targetPages"] == chapter["A"]["targetPages"]  # a first child takes the whole chapter
    assert round(chapter["A1"]["targetPages"] + a2["targetPages"], 1) == chapter["A"]["targetPages"]


async def test_making_room_for_a_new_chapter_rescales_the_chapters_sections(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client, totalPagesBudget=100)
    await _put(authed_client, project_id, [{"title": "A", "children": [{"title": "A1"}, {"title": "A2"}]}])
    await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "B"})
    pages = {i["title"]: i["targetPages"] for i in (await _outline(authed_client, project_id))[0]}
    assert pages == {"A": 50, "A1": 25, "A2": 25, "B": 50}
