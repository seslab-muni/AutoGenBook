"""The web preview prints what the book prints (issue #176).

The golden book run (recorded LLM replies) is assembled in a numeric and an
author-date style, one source with a staged bibliographic record and one
without. The API's preview (`api.application.citations`) is then rendered
over the same sections, with the run's `kb_sources.json` as its index: every
cluster string it serves must appear in the engine's Markdown, in document
order, and so must every bibliography entry.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from api.application.citations import prepare_preview, render_preview
from api.domain.models import MathLevel, NodeStatus, OutlineNode, OutputFormat, Project, TargetAudience
from engine.assemble.citations import find_citations, merge_adjacent
from engine.assemble.citeproc import cluster_signature
from engine.assemble.markdown import bibliography_entry, read_section, section_path
from engine.bibliography.sidecar import write_sidecar
from engine.graph.doc_graph import DocGraph
from engine.graph.keys import ROOT
from fake_llm import FakeLLM
from golden import responses_path
from helpers import api_run, make_work_dir, requires_pinned_pandoc

RECORD = {
    "type": "book",
    "title": "The Stored-Program Computer",
    "author": [{"family": "Wilkes", "given": "Maurice V."}],
    "issued": {"date-parts": [[1956]]},
    "publisher": "Pergamon Press",
}


def _project() -> Project:
    now = datetime.now(timezone.utc)
    return Project(
        id=uuid.uuid4(), owner_id=uuid.uuid4(), title="How Computers Came to Be", subtitle="", authors=[], topic="computing",
        target_audience=TargetAudience.GRADUATE, total_pages_budget=4, equation_frequency_level=2,
        do_consider_outline=True, do_consider_previous_sections=True, output_format=OutputFormat.MARKDOWN,
        max_outline_levels=3, additional_requirements=None, llm_model="fake-model", last_run_id=None,
        created_at=now, updated_at=now, language=None,
    )


def _nodes(out_dir: Path) -> list[OutlineNode]:
    """The outline as the API holds it after importing the run: one node per
    graph node in the engine's order, leaves carrying their section text."""
    graph = DocGraph.load(out_dir / "structure_graph.json")
    now = datetime.now(timezone.utc)
    nodes = []
    for order, key in enumerate(k for k in graph.dfs() if k != ROOT):
        path = section_path(out_dir, key, graph.nodes[key]) if graph.is_leaf(key) else None
        nodes.append(OutlineNode(
            id=uuid.uuid4(), project_id=uuid.uuid4(), parent_id=None, order_index=order, title=graph.title(key),
            summary="", status=NodeStatus.REVIEW_READY, target_pages=1.0, word_budget=0, actual_words=0,
            equation_density_level=2, math_level=MathLevel.INTRODUCTORY, sub_prompt=None,
            content_markdown=read_section(path) if path is not None else "", content_latex="", rag_citations=[],
            reviewer_score=None, reviewer_notes=None, created_at=now, updated_at=now,
        ))
    return nodes


def _in_order(haystack: str, needles: list[str]) -> None:
    pos = 0
    for needle in needles:
        found = haystack.find(needle, pos)
        assert found >= 0, f"{needle!r} not found after offset {pos}"
        pos = found + len(needle)


@requires_pinned_pandoc
@pytest.mark.parametrize("style_id", ["iso690-numeric-en", "apa"])
def test_the_preview_clusters_are_what_the_book_assembly_writes(tmp_path: Path, style_id: str) -> None:
    work = make_work_dir(tmp_path, name="run")
    write_sidecar(work / "kb" / "electronic-computing", RECORD, "manual", "user")
    run = api_run(work, FakeLLM(recorded=responses_path("book_en")), outline="generate", output_format="markdown",
                  citation_style=style_id)
    assert run.exit_code == 0, run.text
    [book] = run.out_dir.glob("*.md")
    markdown = book.read_text(encoding="utf-8")

    nodes = _nodes(run.out_dir)
    prepared = prepare_preview(_project(), style_id, nodes, [], run.out_dir, date.today())
    preview = render_preview(prepared)
    assert (preview.style.id, preview.language) == (style_id, "en")
    assert not preview.unresolved

    rendered = [
        preview.clusters[cluster_signature(match.keys)].markdown
        for node in nodes if node.content_markdown
        for match in merge_adjacent(node.content_markdown, find_citations(node.content_markdown, prepared.index))
    ]
    assert len(rendered) > 3
    _in_order(markdown, rendered)
    _in_order(markdown, [bibliography_entry(entry) for entry in preview.bibliography])
    assert any("wilkes" in entry.text.lower() for entry in preview.bibliography)
    assert any("analytical_engine.md" in entry.text for entry in preview.bibliography), [e.text for e in preview.bibliography]


@requires_pinned_pandoc
def test_figure_credits_number_the_same_in_the_preview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Figure credits are citations placed at assembly: the preview places them too, so a
    numbered style numbers the sources and lists the bibliography exactly like the book."""
    import figure_fixtures as fx

    fx.every_figure_fits(monkeypatch)
    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    fx.make_image(work / "kb" / "src1" / "service-blueprint.png")
    run = api_run(work, FakeLLM(), output_format="markdown", citation_style="iso690-numeric-en")
    assert run.exit_code == 0, run.text
    [book] = [p for p in run.out_dir.glob("*.md") if p.name != "README.md"]
    markdown = book.read_text(encoding="utf-8")
    assert "Source: (" in markdown  # a credited figure

    nodes = _nodes(run.out_dir)
    prepared = prepare_preview(_project(), "iso690-numeric-en", nodes, [], run.out_dir, date.today())
    preview = render_preview(prepared)
    entries = [bibliography_entry(entry) for entry in preview.bibliography]
    references = markdown.split("## References")[1]
    _in_order(references, entries)
    assert len(entries) == references.count("\n\n") or len(entries) == len([l for l in references.splitlines() if l.strip()])
