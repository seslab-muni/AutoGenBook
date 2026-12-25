"""Importing a reference library (issue #375): preview, import what the author decided, the
"no file yet" entries and attaching a file to one."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy import update

from api.domain.models import User
from api.infrastructure.db.models import SourceRecord
from tests.api.conftest import share

FIXTURES = Path(__file__).parents[1] / "engine" / "fixtures" / "bibliography" / "library"
PROJECT = {"title": "Služby", "subtitle": "s", "authors": ["A"], "topic": "služby"}


async def _project(client: AsyncClient) -> str:
    return (await client.post("/api/v1/projects", json=PROJECT)).json()["id"]


async def _upload(client: AsyncClient, filename: str) -> str:
    response = await client.post("/api/v1/files", files={"file": (filename, b"# Text\n\nObsah.\n", "text/markdown")})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _attach(client: AsyncClient, project_id: str, filename: str, **extra) -> dict:
    response = await client.post(
        f"/api/v1/projects/{project_id}/sources", json={"fileId": await _upload(client, filename), **extra}
    )
    assert response.status_code == 201, response.text
    return response.json()


def _file(name: str) -> dict:
    return {"fileName": name, "text": (FIXTURES / name).read_text(encoding="utf-8")}


def _url(project_id: str, tail: str = "") -> str:
    return f"/api/v1/projects/{project_id}/library{tail}"


async def _set_record(session_factory, source_id: str, record: dict, status: str = "verified") -> None:
    async with session_factory() as session:
        await session.execute(
            update(SourceRecord)
            .where(SourceRecord.id == uuid.UUID(source_id))
            .values(bib_record=record, bib_status=status, bib_source="doi")
        )
        await session.commit()


async def test_preview_import_and_no_file_yet(authed_client: AsyncClient, session_factory) -> None:
    project_id = await _project(authed_client)
    # A source with a verified record under another title but the same DOI.
    doi_source = await _attach(authed_client, project_id, "cermak.md")
    await _set_record(session_factory, doi_source["id"], {"id": "x", "type": "article-journal", "title": "Jiný název", "DOI": "10.5555/er.2021.0012"})
    # A source with no record whose file name is the thesis' title.
    thesis = await _attach(authed_client, project_id, "Kvalita_digitalnich_sluzeb_ve_verejne_sprave.md")

    preview = await authed_client.post(_url(project_id, "/preview"), json=_file("czech-zotero.bib"))
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert (body["format"], body["skipped"], len(body["entries"])) == ("bibtex", 1, 7)
    by_title = {e["record"]["title"]: e for e in body["entries"]}
    article = by_title["Spoluvytváření hodnoty ve veřejných službách"]
    assert article["match"] == {"sourceId": doi_source["id"], "basis": "doi", "sure": True}
    assert article["source"]["bibStatus"] == "verified" and article["source"]["bibRecord"]["title"] == "Jiný název"
    thesis_entry = by_title["Kvalita digitálních služeb ve veřejné správě"]
    assert thesis_entry["match"] == {"sourceId": thesis["id"], "basis": "file_name", "sure": False}
    report = by_title["Metodika hodnocení výzkumných organizací"]
    assert report["match"] is None and report["record"]["author"] == [{"literal": "Rada pro výzkum, vývoj a inovace"}]

    decisions = [
        {"index": article["index"], "sourceId": doi_source["id"]},
        {"index": thesis_entry["index"], "sourceId": thesis["id"]},
        {"index": report["index"]},
        {"index": by_title["Strategie podpory aplikovaného výzkumu"]["index"]},
    ]
    imported = await authed_client.post(_url(project_id, "/import"), json={**_file("czech-zotero.bib"), "decisions": decisions})
    assert imported.json() == {"updated": 2, "listed": 2, "alreadyListed": 0}, imported.text
    source = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{doi_source['id']}")).json()
    assert (source["bibStatus"], source["bibSource"], source["bibRecord"]["title"]) == (
        "manual", "import", "Spoluvytváření hodnoty ve veřejných službách"
    )
    assert source["bibRecord"]["id"] != "cermak_spoluvytvareni_2021"  # the source's own citation key

    listed = (await authed_client.get(_url(project_id))).json()["items"]
    assert [e["record"]["title"] for e in listed] == [
        "Metodika hodnocení výzkumných organizací", "Strategie podpory aplikovaného výzkumu",
    ]
    # The same entries again, from the other format: already listed, not twice.
    again = await authed_client.post(_url(project_id, "/preview"), json=_file("czech-zotero.json"))
    listed_ids = {e["record"]["title"]: e["listedEntryId"] for e in again.json()["entries"]}
    assert listed_ids["Metodika hodnocení výzkumných organizací"] == listed[0]["id"]
    second = await authed_client.post(
        _url(project_id, "/import"),
        json={**_file("czech-zotero.json"), "decisions": [
            {"index": i} for i, e in enumerate(again.json()["entries"]) if e["listedEntryId"]
        ]},
    )
    assert second.json() == {"updated": 0, "listed": 0, "alreadyListed": 2}

    # A file attached to a listed entry: a source with its record, and the entry leaves the list.
    attached = await _attach(authed_client, project_id, "metodika.md", libraryEntryId=listed[0]["id"])
    assert (attached["bibStatus"], attached["bibSource"]) == ("manual", "import")
    assert attached["bibRecord"]["author"] == [{"literal": "Rada pro výzkum, vývoj a inovace"}]
    assert [e["id"] for e in (await authed_client.get(_url(project_id))).json()["items"]] == [listed[1]["id"]]
    # Its `bibliography` job only counts the file's pages: the record is the author's (`manual`).
    again_attach = await authed_client.post(
        f"/api/v1/projects/{project_id}/sources",
        json={"fileId": await _upload(authed_client, "x.md"), "libraryEntryId": listed[0]["id"]},
    )
    assert (again_attach.status_code, again_attach.json()["code"]) == (404, "library_entry_not_found")

    assert (await authed_client.delete(_url(project_id, f"/{listed[1]['id']}"))).status_code == 204
    assert (await authed_client.get(_url(project_id))).json()["items"] == []
    assert (await authed_client.delete(_url(project_id, f"/{listed[1]['id']}"))).status_code == 404


async def test_three_hundred_entries_and_refusals(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    for name in ("zotero-group-lib-300.bib", "zotero-group-lib-300.json", "zotero-group-lib-300.ris"):
        response = await authed_client.post(_url(project_id, "/preview"), json=_file(name))
        assert response.status_code == 200, response.text
        assert len(response.json()["entries"]) == 300
    file = _file("czech-zotero.bib")
    for decisions, code in (
        ([{"index": 99}], "library_entry_out_of_range"),
        ([{"index": 0}, {"index": 0}], "library_decision_twice"),
    ):
        response = await authed_client.post(_url(project_id, "/import"), json={**file, "decisions": decisions})
        assert (response.status_code, response.json()["code"]) == (422, code)
    unknown = await authed_client.post(
        _url(project_id, "/import"), json={**file, "decisions": [{"index": 0, "sourceId": str(uuid.uuid4())}]}
    )
    assert unknown.status_code == 404
    unreadable = await authed_client.post(_url(project_id, "/preview"), json={"fileName": "x.txt", "text": "hello"})
    assert (unreadable.status_code, unreadable.json()["code"]) == (422, "library_unreadable")
    broken = await authed_client.post(_url(project_id, "/preview"), json={"fileName": "x.json", "text": json.dumps({"a": 1})[:-1]})
    assert broken.status_code == 422


async def test_who_may_import(authed_client: AsyncClient, session_factory, client_for) -> None:
    project_id = await _project(authed_client)
    other_project = await _project(authed_client)
    source = await _attach(authed_client, other_project, "cizi.md")
    reviewer, reviewer_user = await client_for("reviewer@example.com")
    stranger, _ = await client_for("stranger@example.com")
    await share(session_factory, project_id, reviewer_user, "reviewer")
    file = _file("czech-zotero.bib")
    assert (await reviewer.post(_url(project_id, "/preview"), json=file)).status_code == 403
    assert (await reviewer.get(_url(project_id))).status_code == 200
    assert (await stranger.post(_url(project_id, "/preview"), json=file)).status_code == 404
    assert (await stranger.get(_url(project_id))).status_code == 404
    # Another project's source cannot be given a record through this one.
    response = await authed_client.post(
        _url(project_id, "/import"), json={**file, "decisions": [{"index": 0, "sourceId": source["id"]}]}
    )
    assert response.status_code == 404


async def test_a_record_changed_since_the_preview_is_not_replaced(authed_client: AsyncClient, session_factory) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id, "cermak.md")
    file = _file("czech-zotero.bib")
    preview = (await authed_client.post(_url(project_id, "/preview"), json=file)).json()
    index = next(e["index"] for e in preview["entries"] if e["record"]["title"].startswith("Spoluvytváření"))
    # A lookup finishes between the preview (the author saw `missing`) and the import.
    await _set_record(session_factory, source["id"], {"id": "x", "type": "book", "title": "Found by DOI"})
    response = await authed_client.post(_url(project_id, "/import"), json={
        **file, "decisions": [{"index": index, "sourceId": source["id"], "expectedStatus": "missing"}, {"index": 0}],
    })
    assert (response.status_code, response.json()["code"]) == (409, "library_source_changed")
    after = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()
    assert after["bibRecord"]["title"] == "Found by DOI"
    assert (await authed_client.get(_url(project_id))).json()["items"] == []  # nothing of it happened


async def test_a_listed_entry_leaves_when_its_record_goes_to_a_source(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    file = _file("czech-zotero.bib")
    preview = (await authed_client.post(_url(project_id, "/preview"), json=file)).json()
    index = next(e["index"] for e in preview["entries"] if e["record"]["title"].startswith("Metodika"))
    await authed_client.post(_url(project_id, "/import"), json={**file, "decisions": [{"index": index}]})
    assert len((await authed_client.get(_url(project_id))).json()["items"]) == 1
    source = await _attach(authed_client, project_id, "metodika.md")
    await authed_client.post(_url(project_id, "/import"), json={**file, "decisions": [{"index": index, "sourceId": source["id"]}]})
    assert (await authed_client.get(_url(project_id))).json()["items"] == []


async def test_entries_stay_in_their_project(authed_client: AsyncClient, monkeypatch) -> None:
    import api.application.library as library_module

    first, second = await _project(authed_client), await _project(authed_client)
    file = _file("czech-zotero.bib")
    await authed_client.post(_url(first, "/import"), json={**file, "decisions": [{"index": 2}]})
    entry = (await authed_client.get(_url(first))).json()["items"][0]
    upload = await _upload(authed_client, "cizi.md")
    across = await authed_client.post(f"/api/v1/projects/{second}/sources", json={"fileId": upload, "libraryEntryId": entry["id"]})
    assert (across.status_code, across.json()["code"]) == (404, "library_entry_not_found")
    assert (await authed_client.delete(_url(second, f"/{entry['id']}"))).status_code == 404
    # A file that cannot be attached (not for the knowledge base) leaves the entry listed.
    bad = await authed_client.post("/api/v1/files", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    if bad.status_code == 201:
        refused = await authed_client.post(
            f"/api/v1/projects/{first}/sources", json={"fileId": bad.json()["id"], "libraryEntryId": entry["id"]}
        )
        assert refused.status_code == 422
    assert [e["id"] for e in (await authed_client.get(_url(first))).json()["items"]] == [entry["id"]]
    # A project keeps a bounded list.
    monkeypatch.setattr(library_module, "MAX_LIBRARY_ENTRIES", 2)
    full = await authed_client.post(_url(first, "/import"), json={**file, "decisions": [{"index": 3}, {"index": 4}]})
    assert (full.status_code, full.json()["code"]) == (422, "library_full")
