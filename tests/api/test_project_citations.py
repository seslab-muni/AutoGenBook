"""`GET /projects/{id}/citations` (issue #176): the project's citation markers
rendered in a CSL style through the engine, in outline order."""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import update

import api.application.citations as citations
from api.infrastructure.db.models import ProjectRecord, RunRecord, SourceRecord
from engine.assemble.citeproc import BibliographyEntry, DocumentCitations, Rendered

requires_pandoc = pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc not installed")

PDF_BYTES = b"%PDF-1.7 a test document"
MAGLIO_2008 = {
    "type": "article-journal",
    "title": "Fundamentals of Service Science",
    "author": [{"family": "Maglio", "given": "Paul P."}],
    "issued": {"date-parts": [[2008]]},
    "container-title": "Journal of the Academy of Marketing Science",
}
MAGLIO_2008_BOOK = {
    "type": "book",
    "title": "Service Systems",
    "author": [{"family": "Maglio", "given": "Paul P."}],
    "issued": {"date-parts": [[2008]]},
    "publisher": "Springer",
}


@pytest.fixture(autouse=True)
def _fresh_cache() -> None:
    citations.clear_cache()


async def _project(client: AsyncClient, **body: Any) -> dict:
    response = await client.post(
        "/api/v1/projects", json={"title": "Services", "topic": "Service science", "language": "en", **body}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _source(client: AsyncClient, project_id: str, filename: str, record: dict | None = None) -> dict:
    upload = await client.post("/api/v1/files", files={"file": (filename, PDF_BYTES, "application/pdf")})
    assert upload.status_code == 201, upload.text
    response = await client.post(f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]})
    assert response.status_code == 201, response.text
    source = response.json()
    if record is not None:
        patched = await client.patch(f"/api/v1/projects/{project_id}/sources/{source['id']}", json={"bibRecord": record})
        assert patched.status_code == 200, patched.text
        source = patched.json()
    return source


async def _outline(client: AsyncClient, project_id: str) -> dict[str, str]:
    """Chapter 1 (1.1, 1.2), Chapter 2 (2.1): leaf title -> node id."""
    body = [
        {"title": "Chapter 1", "children": [{"title": "1.1"}, {"title": "1.2"}]},
        {"title": "Chapter 2", "children": [{"title": "2.1"}]},
    ]
    response = await client.put(f"/api/v1/projects/{project_id}/outline", json=body)
    assert response.status_code == 200, response.text
    return {node["title"]: node["id"] for node in response.json()["items"]}


async def _write(client: AsyncClient, project_id: str, node_id: str, text: str) -> None:
    response = await client.patch(f"/api/v1/projects/{project_id}/outline/{node_id}", json={"contentMarkdown": text})
    assert response.status_code == 200, response.text


def _url(project_id: str) -> str:
    return f"/api/v1/projects/{project_id}/citations"


class FakeRenderer:
    """Stands in for `render_document`: numbers clusters `<n>` in the order
    it gets them and records what it was given."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, sections, index, item_for, style, language, **_kw) -> DocumentCitations:
        from engine.assemble.citations import find_citations, merge_adjacent
        from engine.assemble.citeproc import cluster_signature

        self.calls.append({"sections": list(sections), "style": style.id, "language": language})
        out = DocumentCitations()
        for section_key, text in sections:
            for match in merge_adjacent(text, find_citations(text, index)):
                found = [item_for(key) for key in match.keys]
                for key, hit in zip(match.keys, found):
                    if hit is None:
                        out.unresolved.setdefault(key, []).append(section_key)
                label = ";".join(f"{c.id}@{c.locator}" for c, _item in filter(None, found))
                out.clusters.setdefault(cluster_signature(match.keys), Rendered(f"<{label}>", f"<{label}>"))
                for cite, item in filter(None, found):
                    if all(entry.id != cite.id for entry in out.bibliography):
                        out.bibliography.append(BibliographyEntry(cite.id, "", item.get("title", ""), item.get("title", "")))
        return out


@pytest.fixture
def fake_renderer(monkeypatch: pytest.MonkeyPatch) -> FakeRenderer:
    renderer = FakeRenderer()
    monkeypatch.setattr(citations, "render_document", renderer)
    monkeypatch.setattr(citations, "pandoc_available", lambda: True)
    return renderer


# ---------------------------------------------------------- without pandoc


async def test_sections_go_to_the_renderer_in_outline_order(authed_client: AsyncClient, fake_renderer: FakeRenderer) -> None:
    project = await _project(authed_client)
    a = await _source(authed_client, project["id"], "a.pdf", MAGLIO_2008)
    nodes = await _outline(authed_client, project["id"])
    # Written out of order: the renderer still sees 1.1, 1.2, 2.1.
    await _write(authed_client, project["id"], nodes["2.1"], f"Two [kb_{a['kbSourceId']}_page_9_1].")
    await _write(authed_client, project["id"], nodes["1.2"], f"One-two [kb_{a['kbSourceId']}].")
    await _write(authed_client, project["id"], nodes["1.1"], f"One [kb_{a['kbSourceId']}_page_3_2] [kb_{a['kbSourceId']}_page_4].")

    response = await authed_client.get(_url(project["id"]))
    assert response.status_code == 200, response.text
    [call] = fake_renderer.calls
    assert [key for key, _text in call["sections"]] == [nodes["1.1"], nodes["1.2"], nodes["2.1"]]
    body = response.json()
    assert body["style"] == {"id": "iso690-numeric-en", "title": body["style"]["title"], "format": "numeric"}
    assert body["language"] == "en"
    sid = a["kbSourceId"]
    # Chunk and source-level keys resolve without a run, pages from the key.
    assert body["clusters"] == {
        f"kb_{sid}_page_3_2|kb_{sid}_page_4": {"markdown": f"<{sid}@3;{sid}@4>", "text": f"<{sid}@3;{sid}@4>"},
        f"kb_{sid}": {"markdown": f"<{sid}@>", "text": f"<{sid}@>"},
        f"kb_{sid}_page_9_1": {"markdown": f"<{sid}@9>", "text": f"<{sid}@9>"},
    }
    assert body["bibliography"] == [
        {"kbSourceId": sid, "sourceId": a["id"], "label": "", "markdown": MAGLIO_2008["title"],
         "text": MAGLIO_2008["title"], "status": "manual"},
    ]
    assert body["unresolved"] == []


async def test_style_language_and_their_defaults(authed_client: AsyncClient, fake_renderer: FakeRenderer) -> None:
    project = await _project(authed_client, language="cs")
    a = await _source(authed_client, project["id"], "a.pdf")
    nodes = await _outline(authed_client, project["id"])
    await _write(authed_client, project["id"], nodes["1.1"], f"Text [kb_{a['kbSourceId']}].")

    assert (await authed_client.get(_url(project["id"]))).json()["style"]["id"] == "iso690-numeric-cs"
    assert (await authed_client.get(_url(project["id"]), params={"style": "harvard"})).json()["style"]["id"] == (
        "harvard-cite-them-right"
    )
    await authed_client.patch(f"/api/v1/projects/{project['id']}", json={"citationStyle": "apa"})
    body = (await authed_client.get(_url(project["id"]))).json()
    assert (body["style"]["id"], body["style"]["format"], body["language"]) == ("apa", "author-date", "cs")
    assert [call["language"] for call in fake_renderer.calls] == ["cs", "cs", "cs"]

    response = await authed_client.get(_url(project["id"]), params={"style": "nope"})
    assert response.status_code == 422 and response.json()["code"] == "unknown_citation_style"


async def test_a_source_without_a_record_and_an_unknown_marker(
    authed_client: AsyncClient, fake_renderer: FakeRenderer
) -> None:
    project = await _project(authed_client)
    a = await _source(authed_client, project["id"], "lecture-notes.pdf")
    nodes = await _outline(authed_client, project["id"])
    await _write(authed_client, project["id"], nodes["1.2"], f"Text [kb_{a['kbSourceId']}_page_2_1] and [kb_gone_source_1234abcd_page_1_1].")

    body = (await authed_client.get(_url(project["id"]))).json()
    entry = body["bibliography"][0]
    assert (entry["kbSourceId"], entry["status"]) == (a["kbSourceId"], "missing")
    assert "lecture-notes.pdf" in entry["text"]
    assert body["unresolved"] == [{"key": "kb_gone_source_1234abcd_page_1_1", "nodeIds": [nodes["1.2"]]}]


async def test_a_suggested_record_is_cited_by_file_name_until_confirmed(
    authed_client: AsyncClient, fake_renderer: FakeRenderer, session_factory
) -> None:
    """Issue #241: the preview cites a `suggested` record as the book does -
    by the file name - and the record once the user confirmed it."""
    project = await _project(authed_client)
    a = await _source(authed_client, project["id"], "companion.pdf", MAGLIO_2008_BOOK)
    async with session_factory() as session:
        await session.execute(
            update(SourceRecord).where(SourceRecord.id == uuid.UUID(a["id"])).values(bib_status="suggested", bib_source="llm")
        )
        await session.commit()
    nodes = await _outline(authed_client, project["id"])
    await _write(authed_client, project["id"], nodes["1.1"], f"Text [kb_{a['kbSourceId']}_page_2_1].")

    [entry] = (await authed_client.get(_url(project["id"]))).json()["bibliography"]
    assert entry["status"] == "suggested" and "companion.pdf" in entry["text"] and "Service Systems" not in entry["text"]

    resolved_at = (await authed_client.get(f"/api/v1/projects/{project['id']}/sources/{a['id']}")).json()["bibResolvedAt"]
    confirmed = await authed_client.post(
        f"/api/v1/projects/{project['id']}/sources/{a['id']}/bibliography/confirm", json={"bibResolvedAt": resolved_at}
    )
    assert confirmed.status_code == 200, confirmed.text
    [entry] = (await authed_client.get(_url(project["id"]))).json()["bibliography"]
    assert entry["status"] == "manual" and entry["text"] == "Service Systems"


async def test_etag_304_and_what_changes_it(authed_client: AsyncClient, fake_renderer: FakeRenderer) -> None:
    project = await _project(authed_client)
    a = await _source(authed_client, project["id"], "a.pdf")
    nodes = await _outline(authed_client, project["id"])
    await _write(authed_client, project["id"], nodes["1.1"], f"Text [kb_{a['kbSourceId']}].")

    first = await authed_client.get(_url(project["id"]))
    etag = first.headers["ETag"]
    assert first.headers["Cache-Control"] == "private, no-cache"
    again = await authed_client.get(_url(project["id"]), headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.headers["ETag"] == etag and not again.content
    # A second plain request is served from the cache: still one rendering.
    assert (await authed_client.get(_url(project["id"]))).json() == first.json()
    assert len(fake_renderer.calls) == 1

    seen = {etag}
    await authed_client.patch(
        f"/api/v1/projects/{project['id']}/sources/{a['id']}", json={"bibRecord": MAGLIO_2008}
    )
    seen.add((await authed_client.get(_url(project["id"]))).headers["ETag"])
    await _write(authed_client, project["id"], nodes["2.1"], f"More [kb_{a['kbSourceId']}_page_5].")
    seen.add((await authed_client.get(_url(project["id"]))).headers["ETag"])
    seen.add((await authed_client.get(_url(project["id"]), params={"style": "apa"})).headers["ETag"])
    assert len(seen) == 4
    stale = await authed_client.get(_url(project["id"]), headers={"If-None-Match": etag})
    assert stale.status_code == 200


async def test_the_latest_runs_index_gives_chunk_pages_and_web_references(
    authed_client: AsyncClient, fake_renderer: FakeRenderer, session_factory, tmp_path: Path
) -> None:
    project = await _project(authed_client)
    a = await _source(authed_client, project["id"], "a.pdf", MAGLIO_2008)
    nodes = await _outline(authed_client, project["id"])
    sid = a["kbSourceId"]
    await _write(authed_client, project["id"], nodes["1.1"], f"Text [kb_{sid}_chunk_4] [web_1].")
    run = await authed_client.post(f"/api/v1/projects/{project['id']}/runs", json={})
    assert run.status_code == 202, run.text
    async with session_factory() as session:
        await session.execute(
            update(RunRecord).where(RunRecord.id == uuid.UUID(run.json()["id"])).values(work_dir=str(tmp_path))
        )
        # As the worker does once the run succeeded and its graph was imported.
        await session.execute(
            update(ProjectRecord).where(ProjectRecord.id == uuid.UUID(project["id"])).values(last_run_id=uuid.UUID(run.json()["id"]))
        )
        await session.commit()
    out = tmp_path / "out"
    out.mkdir(parents=True)
    (out / "kb_sources.json").write_text(json.dumps({
        "sources": {sid: {"source_path": f"{a['id']}/a.pdf", "pages": 12}},
        "chunks": [{"cite_key": f"kb_{sid}_chunk_4", "loc": "page 7, chunk 4", "source_path": f"{a['id']}/a.pdf"}],
        "cite_keys": {"web_1": {"kind": "web", "title": "A page", "url": "https://example.org/a"}},
    }), encoding="utf-8")
    (out / "structure_graph.json").write_text(json.dumps({"graph": {"language": "de"}}), encoding="utf-8")

    body = (await authed_client.get(_url(project["id"]))).json()
    assert body["clusters"][f"kb_{sid}_chunk_4|web_1"]["text"] == f"<{sid}@7;web_1@>"
    assert body["language"] == "en"  # the project's language wins over the run's
    web = next(entry for entry in body["bibliography"] if entry["kbSourceId"] == "web_1")
    assert (web["sourceId"], web["status"], web["text"]) == (None, None, "A page")


async def test_pandoc_missing_is_a_503(authed_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(citations, "pandoc_available", lambda: False)
    project = await _project(authed_client)
    response = await authed_client.get(_url(project["id"]))
    assert response.status_code == 503 and response.json()["code"] == "pandoc_missing"


async def test_an_unknown_project_is_a_404(authed_client: AsyncClient) -> None:
    assert (await authed_client.get(_url(str(uuid.uuid4())))).status_code == 404


# ------------------------------------------------------------- with pandoc


@requires_pandoc
async def test_numeric_styles_number_by_first_citation_in_outline_order(authed_client: AsyncClient) -> None:
    project = await _project(authed_client, citationStyle="ieee")
    a = await _source(authed_client, project["id"], "a.pdf", MAGLIO_2008)
    b = await _source(authed_client, project["id"], "b.pdf", MAGLIO_2008_BOOK)
    nodes = await _outline(authed_client, project["id"])
    # b is written first but cited later in the book: a is [1].
    await _write(authed_client, project["id"], nodes["2.1"], f"Later [kb_{b['kbSourceId']}_page_2_1] [kb_{a['kbSourceId']}].")
    await _write(authed_client, project["id"], nodes["1.1"], f"First [kb_{a['kbSourceId']}_page_3_1].")

    body = (await authed_client.get(_url(project["id"]))).json()
    assert body["clusters"][f"kb_{a['kbSourceId']}_page_3_1"]["text"] == "[1, p. 3]"
    assert body["clusters"][f"kb_{b['kbSourceId']}_page_2_1|kb_{a['kbSourceId']}"]["text"] in ("[1], [2, p. 2]", "[2, p. 2], [1]")
    assert [(entry["sourceId"], entry["label"]) for entry in body["bibliography"]] == [(a["id"], "[1]"), (b["id"], "[2]")]


@requires_pandoc
async def test_author_date_styles_disambiguate_across_the_book(authed_client: AsyncClient) -> None:
    project = await _project(authed_client, citationStyle="apa")
    a = await _source(authed_client, project["id"], "a.pdf", MAGLIO_2008)
    b = await _source(authed_client, project["id"], "b.pdf", MAGLIO_2008_BOOK)
    nodes = await _outline(authed_client, project["id"])
    await _write(authed_client, project["id"], nodes["1.1"], f"One [kb_{a['kbSourceId']}_page_3_1].")
    await _write(authed_client, project["id"], nodes["2.1"], f"Two [kb_{b['kbSourceId']}].")

    body = (await authed_client.get(_url(project["id"]))).json()
    texts = {body["clusters"][f"kb_{a['kbSourceId']}_page_3_1"]["text"], body["clusters"][f"kb_{b['kbSourceId']}"]["text"]}
    assert any("2008a" in text for text in texts) and any("2008b" in text for text in texts)
    assert all("Maglio" in text for text in texts)
    assert all(entry["label"] == "" for entry in body["bibliography"])

    ieee = (await authed_client.get(_url(project["id"]), params={"style": "ieee"})).json()
    assert ieee["clusters"][f"kb_{a['kbSourceId']}_page_3_1"]["text"] == "[1, p. 3]"


@requires_pandoc
async def test_a_source_without_a_record_is_cited_by_its_file_name(authed_client: AsyncClient) -> None:
    project = await _project(authed_client, citationStyle="apa")
    a = await _source(authed_client, project["id"], "lecture-3-slides.pdf")
    nodes = await _outline(authed_client, project["id"])
    await _write(authed_client, project["id"], nodes["1.1"], f"Text [kb_{a['kbSourceId']}_page_4_1].")

    body = (await authed_client.get(_url(project["id"]))).json()
    assert "lecture-3-slides.pdf" in body["clusters"][f"kb_{a['kbSourceId']}_page_4_1"]["text"]
    [entry] = body["bibliography"]
    assert entry["status"] == "missing" and "lecture-3-slides.pdf" in entry["text"]


async def test_figure_credits_of_the_latest_run_resolve_through_the_source_marker(
    authed_client: AsyncClient, fake_renderer: FakeRenderer, session_factory, tmp_path: Path
) -> None:
    """Issue #187: a run placed figures from a PDF page and from an image source (no text, so
    not in the text index); the preview renders their credits as source markers. The image
    figure's stored credit key is the pre-seam form (`..._chunk_0`): it is rebuilt on load."""
    project = await _project(authed_client)
    a = await _source(authed_client, project["id"], "a.pdf", MAGLIO_2008)
    nodes = await _outline(authed_client, project["id"])
    sid = a["kbSourceId"]
    image_sid = "pic_png_1a2b3c4d"
    await _write(
        authed_client, project["id"], nodes["1.1"],
        f"See [fig:fig_{sid}_page_3_1].\n\n![A chart](fig:fig_{sid}_page_3_1)\n\n![A photo](fig:fig_{image_sid}_image_1)",
    )
    run = await authed_client.post(f"/api/v1/projects/{project['id']}/runs", json={})
    async with session_factory() as session:
        await session.execute(
            update(RunRecord).where(RunRecord.id == uuid.UUID(run.json()["id"])).values(work_dir=str(tmp_path))
        )
        await session.execute(
            update(ProjectRecord).where(ProjectRecord.id == uuid.UUID(project["id"])).values(last_run_id=uuid.UUID(run.json()["id"]))
        )
        await session.commit()
    out = tmp_path / "out"
    (out / "assets").mkdir(parents=True)
    (out / "assets" / "a.png").write_bytes(b"\x89PNG")
    (out / "kb_sources.json").write_text(json.dumps({"sources": {sid: {"source_path": f"{a['id']}/a.pdf", "pages": 12}}}), encoding="utf-8")

    def figure(fid: str, source_id: str, locator: str, number: int | None, credit_key: str) -> dict[str, Any]:
        return {
            "id": fid, "source_id": source_id, "rel_path": "x", "locator": locator, "number": number, "index": 1,
            "asset": "a.png", "width": 800, "height": 600, "sha256": "0" * 64, "phash": "0" * 16, "origin": "vector",
            "caption": "c", "credit_key": credit_key, "asset_path": "assets/a.png", "source_path": "kb/x", "credit": True,
        }

    (out / "kb_figures.json").write_text(json.dumps({"version": 1, "figures": [
        figure(f"fig_{sid}_page_3_1", sid, "page", 3, f"kb_{sid}_page_3"),
        figure(f"fig_{image_sid}_image_1", image_sid, "image", None, f"kb_{image_sid}_chunk_0"),
    ]}), encoding="utf-8")

    response = await authed_client.get(_url(project["id"]))
    assert response.status_code == 200, response.text
    clusters = response.json()["clusters"]
    assert f"kb_{sid}_page_3" in clusters and f"kb_{image_sid}" in clusters
    assert not response.json().get("unresolved")
