from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.core.errors import NotFound
from api.infrastructure.db.models import SourceRecord
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository

PROJECT_PAYLOAD = {
    "title": "Widgets 101",
    "subtitle": "An Introduction",
    "authors": ["Ada Lovelace"],
    "topic": "widgets",
}


async def _create_project(authed_client: AsyncClient, **overrides) -> dict:
    payload = {**PROJECT_PAYLOAD, **overrides}
    response = await authed_client.post("/api/v1/projects", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _upload_file(
    authed_client: AsyncClient,
    filename: str,
    content: bytes = b"content",
    content_type: str = "application/octet-stream",
) -> dict:
    response = await authed_client.post(
        "/api/v1/files", files={"file": (filename, content, content_type)}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_attach_list_get_update_detach_round_trip(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "paper.pdf")

    add_response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"fileId": file["id"], "authors": "Ada Lovelace", "year": "1843"},
    )
    assert add_response.status_code == 201, add_response.text
    source = add_response.json()
    assert source["fileId"] == file["id"]
    assert source["name"] == "paper.pdf"
    assert source["sizeBytes"] == file["sizeBytes"]
    assert source["type"] == "pdf"
    assert source["chunksCount"] is None
    assert source["status"] == "ready"
    assert source["uploadDate"] == file["createdAt"]
    assert source["authors"] == "Ada Lovelace"
    assert source["year"] == "1843"
    assert source["doi"] is None

    list_response = await authed_client.get(f"/api/v1/projects/{project['id']}/sources")
    assert list_response.status_code == 200
    page = list_response.json()
    assert page["total"] == 1
    assert [item["id"] for item in page["items"]] == [source["id"]]

    get_response = await authed_client.get(
        f"/api/v1/projects/{project['id']}/sources/{source['id']}"
    )
    assert get_response.status_code == 200
    assert get_response.json() == source

    project_response = await authed_client.get(f"/api/v1/projects/{project['id']}")
    assert project_response.status_code == 200
    assert project_response.json()["sourcesCount"] == 1
    assert "sources" not in project_response.json()

    summaries = await authed_client.get("/api/v1/projects")
    assert summaries.json()["items"][0]["sourcesCount"] == 1

    update_response = await authed_client.patch(
        f"/api/v1/projects/{project['id']}/sources/{source['id']}",
        json={"doi": "10.1/xyz"},
    )
    assert update_response.status_code == 200
    updated = update_response.json()
    assert updated["doi"] == "10.1/xyz"
    assert updated["authors"] == "Ada Lovelace"

    delete_response = await authed_client.delete(
        f"/api/v1/projects/{project['id']}/sources/{source['id']}"
    )
    assert delete_response.status_code == 204

    empty_list = await authed_client.get(f"/api/v1/projects/{project['id']}/sources")
    assert empty_list.json()["total"] == 0

    # Detaching a source does not delete the underlying file.
    file_get = await authed_client.get(f"/api/v1/files/{file['id']}")
    assert file_get.status_code == 200


async def _attach_source(authed_client: AsyncClient, project_id: str, filename: str) -> dict:
    file = await _upload_file(authed_client, filename)
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/sources", json={"fileId": file["id"]}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_list_sources_query_count_stays_flat_as_sources_grow(
    authed_client: AsyncClient, count_statements
) -> None:
    """Regression for issue #51: `SourceService.list` used to run one
    `SELECT files` per source (`_require_file` in a loop) on top of the
    page's own query, so `GET /projects/{id}/sources` cost grew linearly
    with the number of attached sources. `_pair_with_files` batches that
    into one `SELECT ... WHERE id IN (...)` instead, so the statement count
    for one page must stay flat regardless of how many sources are on it."""
    project = await _create_project(authed_client)
    await _attach_source(authed_client, project["id"], "one.txt")

    with count_statements() as statements:
        response = await authed_client.get(f"/api/v1/projects/{project['id']}/sources")
    assert response.status_code == 200
    assert response.json()["total"] == 1
    first_page_statement_count = len(statements)

    for i in range(9):
        await _attach_source(authed_client, project["id"], f"more-{i}.txt")

    with count_statements() as statements:
        response = await authed_client.get(f"/api/v1/projects/{project['id']}/sources")
    assert response.status_code == 200
    assert response.json()["total"] == 10
    assert len(statements) == first_page_statement_count


async def test_get_project_query_count_stays_flat_as_sources_grow(
    authed_client: AsyncClient, count_statements
) -> None:
    """Regression for issue #51: a project read stays a fixed number of
    statements however many sources it has (it carries only `sourcesCount`)."""
    project = await _create_project(authed_client)
    await _attach_source(authed_client, project["id"], "one.txt")

    with count_statements() as statements:
        response = await authed_client.get(f"/api/v1/projects/{project['id']}")
    assert response.status_code == 200
    assert response.json()["sourcesCount"] == 1
    first_get_statement_count = len(statements)

    for i in range(9):
        await _attach_source(authed_client, project["id"], f"more-{i}.txt")

    with count_statements() as statements:
        response = await authed_client.get(f"/api/v1/projects/{project['id']}")
    assert response.status_code == 200
    assert response.json()["sourcesCount"] == 10
    assert len(statements) == first_get_statement_count


async def test_add_source_defaults_type_from_extension(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    for filename, expected_type in [
        ("report.docx", "doc"),
        ("slides.pptx", "ppt"),
        ("notes.md", "md"),
        ("readme.txt", "txt"),
    ]:
        file = await _upload_file(authed_client, filename)
        response = await authed_client.post(
            f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
        )
        assert response.status_code == 201, response.text
        assert response.json()["type"] == expected_type


async def test_add_source_explicit_type_overrides_inference(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")

    response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"fileId": file["id"], "type": "book"},
    )

    assert response.status_code == 201
    assert response.json()["type"] == "book"


async def test_add_source_rejects_implausible_year(authed_client: AsyncClient) -> None:
    """Regression for issue #61: `year="banana"` (and other non-year
    strings) used to be accepted with no validation at all."""
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "paper.pdf")

    not_a_year = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"fileId": file["id"], "year": "banana"},
    )
    out_of_range = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"fileId": file["id"], "year": "0099"},
    )

    assert not_a_year.status_code == 422
    assert out_of_range.status_code == 422


async def test_update_source_rejects_implausible_year(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "paper.pdf")
    source = (
        await authed_client.post(
            f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
        )
    ).json()

    response = await authed_client.patch(
        f"/api/v1/projects/{project['id']}/sources/{source['id']}",
        json={"year": "banana"},
    )

    assert response.status_code == 422


async def test_update_source_type_persists(authed_client: AsyncClient) -> None:
    """Regression for issue #61: `SourceUpdate` had no `type` field at all,
    so a source's type could only ever be set at creation time."""
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "notes.md")
    source = (
        await authed_client.post(
            f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
        )
    ).json()
    assert source["type"] == "md"

    response = await authed_client.patch(
        f"/api/v1/projects/{project['id']}/sources/{source['id']}",
        json={"type": "dataset"},
    )

    assert response.status_code == 200
    assert response.json()["type"] == "dataset"

    get_response = await authed_client.get(
        f"/api/v1/projects/{project['id']}/sources/{source['id']}"
    )
    assert get_response.json()["type"] == "dataset"


async def test_add_source_unknown_project_returns_404(authed_client: AsyncClient) -> None:
    file = await _upload_file(authed_client, "notes.txt")

    response = await authed_client.post(
        f"/api/v1/projects/{uuid.uuid4()}/sources", json={"fileId": file["id"]}
    )

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"


async def test_add_source_unknown_file_returns_404(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)

    response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"fileId": str(uuid.uuid4())},
    )

    assert response.status_code == 404


async def test_add_source_ineligible_file_returns_422(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "refs.bib")
    assert file["kbEligible"] is False

    response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"


async def test_add_duplicate_file_in_same_project_returns_409(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")

    first = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )
    assert first.status_code == 201

    second = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )
    assert second.status_code == 409
    assert second.headers["content-type"] == "application/problem+json"


async def test_same_file_can_be_attached_to_different_projects(authed_client: AsyncClient) -> None:
    project_a = await _create_project(authed_client, title="A")
    project_b = await _create_project(authed_client, title="B")
    file = await _upload_file(authed_client, "book.pdf")

    first = await authed_client.post(
        f"/api/v1/projects/{project_a['id']}/sources", json={"fileId": file["id"]}
    )
    second = await authed_client.post(
        f"/api/v1/projects/{project_b['id']}/sources", json={"fileId": file["id"]}
    )

    assert first.status_code == 201
    assert second.status_code == 201


async def test_delete_file_referenced_by_source_returns_409(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")
    add_response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )
    assert add_response.status_code == 201

    delete_response = await authed_client.delete(f"/api/v1/files/{file['id']}")

    assert delete_response.status_code == 409
    assert delete_response.headers["content-type"] == "application/problem+json"


async def test_deleting_project_cascades_to_sources(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")
    add_response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )
    assert add_response.status_code == 201

    delete_response = await authed_client.delete(f"/api/v1/projects/{project['id']}")
    assert delete_response.status_code == 204

    # The file itself survives the project delete, and is no longer
    # referenced once its owning source row was cascade-deleted.
    file_get = await authed_client.get(f"/api/v1/files/{file['id']}")
    assert file_get.status_code == 200
    file_delete = await authed_client.delete(f"/api/v1/files/{file['id']}")
    assert file_delete.status_code == 204


async def test_get_update_delete_missing_source_return_404(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    missing_source_id = uuid.uuid4()

    get_response = await authed_client.get(
        f"/api/v1/projects/{project['id']}/sources/{missing_source_id}"
    )
    patch_response = await authed_client.patch(
        f"/api/v1/projects/{project['id']}/sources/{missing_source_id}",
        json={"year": "2020"},
    )
    delete_response = await authed_client.delete(
        f"/api/v1/projects/{project['id']}/sources/{missing_source_id}"
    )

    assert get_response.status_code == 404
    assert patch_response.status_code == 404
    assert delete_response.status_code == 404


async def test_sources_endpoints_404_for_unknown_project(authed_client: AsyncClient) -> None:
    missing_project_id = uuid.uuid4()

    response = await authed_client.get(f"/api/v1/projects/{missing_project_id}/sources")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"


async def test_create_project_with_sources_attaches_them_atomically(
    authed_client: AsyncClient,
) -> None:
    file = await _upload_file(authed_client, "book.pdf")

    response = await authed_client.post(
        "/api/v1/projects",
        json={**PROJECT_PAYLOAD, "sources": [{"fileId": file["id"], "authors": "Ada"}]},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["sourcesCount"] == 1
    listed = (await authed_client.get(f"/api/v1/projects/{body['id']}/sources")).json()["items"]
    assert len(listed) == 1
    assert listed[0]["fileId"] == file["id"]
    assert listed[0]["authors"] == "Ada"


async def test_create_project_with_invalid_source_rolls_back_project(
    authed_client: AsyncClient,
) -> None:
    response = await authed_client.post(
        "/api/v1/projects",
        json={**PROJECT_PAYLOAD, "sources": [{"fileId": str(uuid.uuid4())}]},
    )

    assert response.status_code == 404

    listing = await authed_client.get("/api/v1/projects")
    assert listing.json()["total"] == 0


async def test_duplicate_project_copies_sources_pointing_at_same_files(
    authed_client: AsyncClient,
) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")
    await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"fileId": file["id"], "authors": "Ada"},
    )

    response = await authed_client.post(f"/api/v1/projects/{project['id']}/duplicate")

    assert response.status_code == 201
    body = response.json()
    assert body["sourcesCount"] == 1
    [duplicated_source] = (
        await authed_client.get(f"/api/v1/projects/{body['id']}/sources")
    ).json()["items"]
    assert duplicated_source["fileId"] == file["id"]
    assert duplicated_source["authors"] == "Ada"

    [original_source] = (
        await authed_client.get(f"/api/v1/projects/{project['id']}/sources")
    ).json()["items"]
    assert duplicated_source["id"] != original_source["id"]


async def test_duplicate_project_does_not_copy_soft_deleted_sources(
    authed_client: AsyncClient,
) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")
    add_response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )
    source_id = add_response.json()["id"]
    await authed_client.delete(f"/api/v1/projects/{project['id']}/sources/{source_id}")

    response = await authed_client.post(f"/api/v1/projects/{project['id']}/duplicate")

    assert response.status_code == 201
    assert response.json()["sourcesCount"] == 0


async def test_removed_source_row_is_soft_deleted_not_erased(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")
    add_response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )
    source_id = add_response.json()["id"]

    delete_response = await authed_client.delete(
        f"/api/v1/projects/{project['id']}/sources/{source_id}"
    )
    assert delete_response.status_code == 204

    # Gone from the API...
    assert (
        await authed_client.get(f"/api/v1/projects/{project['id']}/sources/{source_id}")
    ).status_code == 404
    list_response = await authed_client.get(f"/api/v1/projects/{project['id']}/sources")
    assert list_response.json()["total"] == 0
    project_response = await authed_client.get(f"/api/v1/projects/{project['id']}")
    assert project_response.json()["sourcesCount"] == 0

    # ...but the row itself is still in the database, with `deleted_at` set.
    async with session_factory() as session:
        record = await session.get(SourceRecord, uuid.UUID(source_id))
        assert record is not None
        assert record.deleted_at is not None


async def test_reattaching_file_after_soft_delete_succeeds(authed_client: AsyncClient) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")

    first = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"fileId": file["id"], "authors": "First attempt"},
    )
    assert first.status_code == 201
    first_source_id = first.json()["id"]

    delete_response = await authed_client.delete(
        f"/api/v1/projects/{project['id']}/sources/{first_source_id}"
    )
    assert delete_response.status_code == 204

    second = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"fileId": file["id"], "authors": "Second attempt"},
    )

    assert second.status_code == 201
    assert second.json()["id"] != first_source_id
    assert second.json()["authors"] == "Second attempt"

    list_response = await authed_client.get(f"/api/v1/projects/{project['id']}/sources")
    assert list_response.json()["total"] == 1


async def test_file_with_only_soft_deleted_source_is_no_longer_referenced(
    authed_client: AsyncClient,
) -> None:
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "book.pdf")
    add_response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )
    source_id = add_response.json()["id"]

    # Still referenced while the source is active.
    still_referenced = await authed_client.delete(f"/api/v1/files/{file['id']}")
    assert still_referenced.status_code == 409

    remove_response = await authed_client.delete(
        f"/api/v1/projects/{project['id']}/sources/{source_id}"
    )
    assert remove_response.status_code == 204

    # No longer referenced once the only source link was soft-deleted.
    delete_response = await authed_client.delete(f"/api/v1/files/{file['id']}")
    assert delete_response.status_code == 204


async def test_source_repository_update_raises_not_found_when_row_vanishes(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """Regression for issue #62: `SqlAlchemySourceRepository.update` used to
    `assert record is not None` when the row disappeared between the
    caller's read and this write (e.g. a concurrent hard delete) - a bare
    `AssertionError` (an unhandled 500 that, under `python -O`, vanishes
    entirely and lets the next line raise a confusing `AttributeError`
    instead). Must raise a proper `NotFound` (404-mapped) error instead."""
    project = await _create_project(authed_client)
    file = await _upload_file(authed_client, "paper.pdf")
    add_response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources", json={"fileId": file["id"]}
    )
    assert add_response.status_code == 201, add_response.text
    source_id = uuid.UUID(add_response.json()["id"])
    project_id = uuid.UUID(project["id"])

    async with session_factory() as session:
        baseline = await SqlAlchemySourceRepository(session).get(project_id, source_id)
    assert baseline is not None

    async with session_factory() as session:
        record = await session.get(SourceRecord, source_id)
        assert record is not None
        await session.delete(record)
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(NotFound):
            await SqlAlchemySourceRepository(session).update(baseline)
