"""Issue #367: what stands behind each citation of a section - the excerpt the
engine read for its key and the citation check's verdict per citation - is
imported from the run's `section_citations/<key>.json` and served per section,
never in the outline."""
from __future__ import annotations

import dataclasses
import json
import uuid
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application.graph_import import _extract_citations, import_graph
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from engine.assemble.citations import CitationIndex
from tests.api.test_graph_import import _write_structure_graph

K1 = "kb_srcid_page_3_1"
K2 = "kb_srcid_page_4_1"
EXCERPT = "Karel IV. založil univerzitu v roce 1348. " * 120  # a long excerpt with diacritics
BODY = f"Univerzita vznikla roku 1348 [{K1}]. Byla první ve střední Evropě [{K2}]. Again [{K1}].\n"
KB = {
    "cite_keys": {
        K1: {"source_path": "/work/kb/srcid/Karel_IV.pdf", "loc": "page 3", "excerpt": "short"},
        K2: {"source_path": "/work/kb/srcid/Karel_IV.pdf", "loc": "page 4", "excerpt": "short"},
    },
    "rids": {}, "page_keys": {}, "chunks": [],
}


def _record() -> dict:
    first = f"Univerzita vznikla roku 1348 [{K1}]."
    second = f"Byla první ve střední Evropě [{K2}]."
    return {"version": 1, "citations": [
        {"start": 0, "end": 0, "span": first, "at": first.index("["),
         "keys": [{"key": K1, "excerpt": EXCERPT, "verdict": "supported", "reason": ""}]},
        {"start": 0, "end": 0, "span": second, "at": second.index("["),
         "keys": [{"key": K2, "excerpt": "Nic o střední Evropě.", "verdict": "unsupported", "reason": "No."}]},
        {"start": 0, "end": 0, "span": "Again [x].", "at": 99, "keys": [{"key": K1}]},  # malformed: skipped
        "junk",
    ]}


def test_spans_too_long_or_not_text_are_left_out_and_windows_kept_per_citation() -> None:
    from api.application.graph_import import MAX_SPAN, _evidence

    good = "A paragraph [k]."
    record = {"citations": [
        {"span": good, "at": 12, "keys": [{"key": "k", "excerpt": "window one", "verdict": "supported"}]},
        {"span": good + " Again [k].", "at": 23, "keys": [{"key": "k", "excerpt": "window two", "verdict": "partial"}]},
        {"span": "x" * (MAX_SPAN + 1), "at": 3, "keys": [{"key": "k", "verdict": "supported"}]},
        {"span": "Bad\x00 [k].", "at": 5, "keys": [{"key": "k", "verdict": "supported"}]},
    ]}
    entry = _evidence(record)["k"]
    assert entry["excerpt"] == "window one"
    assert entry["checks"] == [
        {"span": good, "at": 12, "verdict": "supported"},
        {"span": good + " Again [k].", "at": 23, "verdict": "partial", "excerpt": "window two"},
    ]


def test_the_record_lands_on_the_keys_it_names() -> None:
    index = CitationIndex.from_kb_sources(KB)
    by_id = {row["id"]: row for row in _extract_citations(BODY, index, _record())}
    assert by_id[K1]["excerpt"] == EXCERPT.strip() and by_id[K1]["pageNumber"] == 3
    assert by_id[K1]["checks"] == [{"span": f"Univerzita vznikla roku 1348 [{K1}].", "at": 29, "verdict": "supported"}]
    assert by_id[K2]["checks"][0]["verdict"] == "unsupported"
    # Without a record (a run from before #367): no evidence, the entry as before.
    assert "excerpt" not in _extract_citations(BODY, index)[0]


async def test_the_evidence_is_served_per_section_and_not_in_the_outline(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    project_id = (await authed_client.post(
        "/api/v1/projects", json={"title": "T", "subtitle": "S", "authors": ["A"], "topic": "x"}
    )).json()["id"]
    node_id = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()["id"]
    out_dir = tmp_path / "run" / "out"
    (out_dir / "sections").mkdir(parents=True)
    (out_dir / "sections" / "1.md").write_text(BODY, encoding="utf-8")
    _write_structure_graph(out_dir, nodes={"book": {}, "1": {"title": "Ch"}}, edges=[["book", "1"]])
    (out_dir / "kb_sources.json").write_text(json.dumps(KB), encoding="utf-8")
    (out_dir / "section_citations").mkdir()
    (out_dir / "section_citations" / "1.json").write_text(json.dumps(_record()), encoding="utf-8")
    async with session_factory() as session:
        project = await SqlAlchemyProjectRepository(session).get(uuid.UUID(project_id))
        outline = SqlAlchemyOutlineRepository(session)
        node = await outline.get(uuid.UUID(node_id))
        assert project and node
        await outline.update(dataclasses.replace(node, cli_key="1"), fields=("cli_key",))
        await import_graph(
            project, tmp_path / "run", outline, SqlAlchemySourceRepository(session),
            comment_repository=SqlAlchemyCommentRepository(session), run_id=uuid.uuid4(),
        )

    base = f"/api/v1/projects/{project_id}/outline"
    served = (await authed_client.get(f"{base}/{node_id}/citation-evidence")).json()["citations"]
    by_id = {row["id"]: row for row in served}
    assert by_id[K1]["excerpt"] == EXCERPT.strip() and by_id[K1]["sourceDoc"] == "Karel_IV.pdf"
    assert by_id[K1]["checks"][0] == {"span": f"Univerzita vznikla roku 1348 [{K1}].", "at": 29, "verdict": "supported", "excerpt": ""}
    assert by_id[K2]["checks"][0]["verdict"] == "unsupported" and by_id[K2]["pageNumber"] == 4
    # The outline and the node keep their light shape: no excerpts, no checks.
    listed = (await authed_client.get(base)).json()["items"]
    for row in [*listed, (await authed_client.get(f"{base}/{node_id}")).json()]:
        for citation in row["ragCitations"]:
            assert "excerpt" not in citation and "checks" not in citation
    assert (await authed_client.get(f"{base}/{uuid.uuid4()}/citation-evidence")).status_code == 404


def test_a_citation_whose_own_excerpt_does_not_fit_has_no_verdict_rather_than_another_text(monkeypatch) -> None:
    import api.application.graph_import as graph_import

    monkeypatch.setattr(graph_import, "MAX_EVIDENCE", 60)
    record = {"citations": [
        {"span": "One [k].", "at": 4, "keys": [{"key": "k", "excerpt": "window one", "verdict": "supported"}]},
        {"span": "Two [k].", "at": 4, "keys": [{"key": "k", "excerpt": "w" * 50, "verdict": "unsupported"}]},
    ]}
    entry = graph_import._evidence(record)["k"]
    assert entry["excerpt"] == "window one"
    assert entry["checks"] == [{"span": "One [k].", "at": 4, "verdict": "supported"}]
