"""Outline import, merge and page budgets (`engine/outline`, issue #185)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from engine.outline import (
    DraftNode,
    ExistingNode,
    MAX_NODES,
    OutlineParseError,
    distribute,
    fit,
    merge,
    normalize,
    parse_file,
    parse_text,
    scale,
    place_new_node,
    top_total,
)
from engine.outline.model import walk

FIXTURES = Path(__file__).parent / "fixtures" / "outline"


def shape(nodes: list[DraftNode]) -> list:
    return [(n.title, shape(n.children)) if n.children else n.title for n in nodes]


# ----------------------------------------------------------------- text
def test_numbered_lists_nest_by_segments_and_marker_style() -> None:
    text = "1. Introduction\n1.1 Motivation\n1.2 Scope\n2. Methods\na) Survey\nb) Interviews\n3 Results"
    assert shape(parse_text(text).nodes) == [
        ("Introduction", ["Motivation", "Scope"]),
        ("Methods", ["Survey", "Interviews"]),
        "Results",
    ]


def test_indented_bullets_keep_their_nesting() -> None:
    text = "- Signals\n  - Continuous\n  - Discrete\n    * Sampling\n- Systems\n\t- LTI"
    assert shape(parse_text(text).nodes) == [
        ("Signals", ["Continuous", ("Discrete", ["Sampling"])]),
        ("Systems", ["LTI"]),
    ]


def test_messy_syllabus_prose_becomes_summaries_and_prefixes_are_stripped() -> None:
    text = (
        "Course: Service Science (PA194)\n"
        "Lecturer: Dr. X, room 101\n\n"
        "Week 1: Introduction to services (4 pages)\n"
        "  What a service is. Why it matters.\n"
        "Week 2 - Value co-creation\n"
        "  - S-D logic\n"
        "  - Actors and resources\n"
        "Week 3: Service systems\n"
        "Literature:\n"
        " - Maglio, P. (2009). Service systems.\n"
        "Týden 4 – Inovace služeb\n"
    )
    nodes = parse_text(text).nodes
    assert shape(nodes) == [
        "Introduction to services",
        ("Value co-creation", ["S-D logic", "Actors and resources"]),
        "Service systems",
        "Inovace služeb",
    ]
    assert nodes[0].n_pages == 4.0
    assert nodes[0].summary == "What a service is. Why it matters."
    assert "Maglio" not in nodes[2].summary  # reading lists are not briefs


def test_headings_are_the_outline_and_lists_under_them_are_summaries() -> None:
    text = (
        "# Signals and Systems\n"
        "## Foundations (4 pages)\n- What a signal is\n"
        "### Sampling (1.5 pages)\n- Nyquist rate\n"
        "## Transforms\nFourier and Laplace.\n"
    )
    nodes = parse_text(text).nodes
    assert shape(nodes) == [("Foundations", ["Sampling"]), "Transforms"]  # lone top heading = document title
    assert (nodes[0].n_pages, nodes[0].children[0].n_pages) == (4.0, 1.5)
    assert nodes[0].summary == "What a signal is"
    assert nodes[1].summary == "Fourier and Laplace."


def test_api_spec_round_trips() -> None:
    text = (
        "Title: Signals\nSummary: An introduction.\nTotal pages: 12\n\n"
        "## Foundations (4 pages)\n- What a signal is\n\nWriting instructions: Math level: rigorous. Equation density: 3/5.\n"
        "### Sampling (1.5 pages)\n- Nyquist rate\n"
        "## Transforms (8 pages)\n"
    )
    nodes = parse_text(text).nodes
    assert shape(nodes) == [("Foundations", ["Sampling"]), "Transforms"]
    assert [n.n_pages for n in walk(nodes)] == [4.0, 1.5, 8.0]


def test_plain_lines_without_markers_use_indentation() -> None:
    text = "Intro\n\tBackground\n\tGoals\nTheory\n    Model\n        Detail\nConclusion"
    result = parse_text(text, 2)
    assert shape(result.nodes) == [("Intro", ["Background", "Goals"]), ("Theory", ["Model"]), "Conclusion"]
    assert result.warnings == ["depth_clamped"]
    assert result.nodes[1].children[0].summary == "Detail"


def test_plain_prose_lines_are_not_chapters() -> None:
    text = "Foundations\nThis chapter explains the basic terms used later on.\nApplications"
    nodes = parse_text(text).nodes
    assert shape(nodes) == ["Foundations", "Applications"]
    assert nodes[0].summary.startswith("This chapter")


@pytest.mark.parametrize(
    ("line", "title", "pages"),
    [
        ("Chapter 3: Fourier analysis", "Fourier analysis", None),
        ("Kapitola 2 - Úvod (12 stran)", "Úvod", 12.0),
        ("**Sampling**", "Sampling", None),
        ("- [ ] Open problems - 3 pages", "Open problems", 3.0),
        ("1.2.3) Deep [link](http://x) title (2 p.)", "Deep link title", 2.0),
        ("Lecture 5", "Lecture 5", None),
    ],
)
def test_title_cleanup(line: str, title: str, pages: float | None) -> None:
    [node] = parse_text(line).nodes
    assert (node.title, node.n_pages) == (title, pages)


def test_numbers_that_are_prose_stay_prose() -> None:
    assert shape(parse_text("- Topic\n2020 was the year of change\n3 x 4 is twelve").nodes) == ["Topic"]


def test_empty_and_truncated() -> None:
    assert parse_text("   \n\n").warnings == ["empty"]
    big = "\n".join(f"- Item {i}" for i in range(MAX_NODES + 5))
    result = parse_text(big)
    assert len(result.nodes) == MAX_NODES and result.warnings == ["truncated"]


# ----------------------------------------------------------------- files
def test_docx_headings_lists_and_title(tmp_path: Path) -> None:
    from docx import Document

    document = Document()
    document.add_paragraph("Statistics 101", style="Title")
    document.add_paragraph("Descriptive statistics", style="Heading 1")
    document.add_paragraph("Means, medians and spread.")
    document.add_paragraph("Visualisation", style="Heading 2")
    document.add_paragraph("Histograms", style="List Bullet")
    document.add_paragraph("Inference", style="Heading 1")
    path = tmp_path / "syllabus.docx"
    document.save(str(path))
    nodes = parse_file(path).nodes
    assert shape(nodes) == [("Descriptive statistics", ["Visualisation"]), "Inference"]
    assert nodes[0].summary == "Means, medians and spread."
    assert nodes[0].children[0].summary == "Histograms"


def test_docx_list_levels_and_schedule_table(tmp_path: Path) -> None:
    from docx import Document

    document = Document()
    document.add_paragraph("Introduction", style="List Number")
    document.add_paragraph("History", style="List Number 2")
    table = document.add_table(rows=3, cols=3)
    for row, cells in zip(table.rows, [("Week", "Topic", "Reading"), ("1", "Regression", "Chapter 3 of the textbook"), ("2", "Classification", "")]):
        for cell, text in zip(row.cells, cells):
            cell.text = text
    path = tmp_path / "plan.docx"
    document.save(str(path))
    nodes = parse_file(path).nodes
    assert shape(nodes) == [("Introduction", ["History"]), "Regression", "Classification"]
    assert nodes[1].summary == "Chapter 3 of the textbook"


def test_pptx_slide_titles(tmp_path: Path) -> None:
    from pptx import Presentation

    deck = Presentation()
    for title, bullets in (("Agenda", ["Why"]), ("Service systems", ["People", "Technology"])):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title
        body = slide.placeholders[1].text_frame
        body.text = bullets[0]
        for bullet in bullets[1:]:
            body.add_paragraph().text = bullet
    path = tmp_path / "deck.pptx"
    deck.save(str(path))
    nodes = parse_file(path).nodes
    assert shape(nodes) == ["Agenda", "Service systems"]
    assert nodes[1].summary == "People\nTechnology"


def test_pdf_headings_by_font_size() -> None:
    nodes = parse_file(FIXTURES / "syllabus_headings.pdf", 3).nodes
    assert shape(nodes) == [
        ("Foundations of services", ["What a service is", "Service-dominant logic"]),
        ("Value co-creation", ["Actors and resources", "Value in use"]),
        ("Service systems", ["Systems thinking", "Service innovation"]),
    ]
    assert nodes[2].children[1].n_pages == 6.0
    assert "Page" not in json.dumps([n.to_json() for n in nodes])  # running footers dropped


def test_pdf_numbered_list_by_indentation() -> None:
    nodes = parse_file(FIXTURES / "syllabus_numbered.pdf").nodes
    assert shape(nodes) == [
        ("Introduction to statistics", ["Descriptive statistics", "Probability"]),
        ("Inference", ["Estimation", ("Hypothesis testing", ["one-sample tests"])]),
        "Regression",
    ]


def test_json_book_structure_and_nested_children(tmp_path: Path) -> None:
    structure = {
        "title": "Book",
        "childs": [
            {"title": "A", "summary": "Brief.\n\nWriting instructions: Math level: rigorous.", "n_pages": 3, "childs": [{"title": "A1"}]},
            {"title": "B", "n_pages": 2},
        ],
    }
    path = tmp_path / "book_structure.json"
    path.write_text(json.dumps(structure), encoding="utf-8")
    nodes = parse_file(path).nodes
    assert shape(nodes) == [("A", ["A1"]), "B"]
    assert (nodes[0].summary, nodes[0].n_pages) == ("Brief.", 3.0)
    other = tmp_path / "draft.json"
    other.write_text(json.dumps([{"title": "X", "children": ["Y", {"name": "Z", "targetPages": 1.5}]}]), encoding="utf-8")
    nodes = parse_file(other).nodes
    assert shape(nodes) == [("X", ["Y", "Z"])] and nodes[0].children[1].n_pages == 1.5


def test_file_errors(tmp_path: Path) -> None:
    bad = tmp_path / "broken.docx"
    bad.write_bytes(b"not a zip")
    with pytest.raises(OutlineParseError):
        parse_file(bad)
    with pytest.raises(OutlineParseError):
        parse_file(tmp_path / "x.xlsx")
    stored = tmp_path / "upload.bin"
    stored.write_text("- One\n- Two", encoding="utf-8")
    assert shape(parse_file(stored, ext=".md").nodes) == ["One", "Two"]


# ----------------------------------------------------------------- merge
def _states(nodes: list) -> list:
    return [((n.state, n.id or n.title), _states(n.children)) if n.children else (n.state, n.id or n.title) for n in nodes]


def test_merge_matches_renames_moves_and_places_removed_nodes() -> None:
    incoming = parse_text("1. Introduction\n1.1 Motivation\n1.2 Scope\n2. Methods\n2.1 Old stuff\n3 Results").nodes
    existing = [
        ExistingNode("a", None, 0, "Introduction"),
        ExistingNode("b", "a", 0, "Motivation"),
        ExistingNode("c", "a", 1, "Old stuff"),
        ExistingNode("x", "a", 2, "Leftover"),
        ExistingNode("d", None, 1, "Method", summary="kept brief", n_pages=7),
        ExistingNode("e", None, 2, "Appendix"),
    ]
    merged = merge(incoming, existing)
    assert _states(merged) == [
        (("matched", "a"), [("matched", "b"), ("removed", "x"), ("added", "Scope")]),  # x stays after its old neighbour
        (("matched", "d"), [("matched", "c")]),
        ("removed", "e"),
        ("added", "Results"),
    ]
    methods = merged[1]
    assert (methods.renamed_from, methods.summary, methods.n_pages) == ("Method", "kept brief", 7)
    assert methods.children[0].moved and not merged[0].children[0].moved


def test_merge_ignores_case_diacritics_and_numbering() -> None:
    assert normalize("Kapitola 1: Úvod do Statistiky") == normalize("1. úvod do statistiky") == "uvod do statistiky"
    [node] = merge([DraftNode("Úvod do statistiky")], [ExistingNode("u", None, 0, "1. Uvod do statistiky")])
    assert (node.state, node.id, node.renamed_from) == ("matched", "u", "1. Uvod do statistiky")


def test_merge_prefers_the_same_parent_for_duplicate_titles() -> None:
    incoming = [DraftNode("A", children=[DraftNode("Summary")]), DraftNode("B", children=[DraftNode("Summary")])]
    existing = [
        ExistingNode("a", None, 0, "A"), ExistingNode("b", None, 1, "B"),
        ExistingNode("sb", "b", 0, "Summary"), ExistingNode("sa", "a", 0, "Summary"),
    ]
    merged = merge(incoming, existing)
    assert [c.id for c in merged[0].children] == ["sa"] and [c.id for c in merged[1].children] == ["sb"]
    assert not any(n.moved for n in walk_merged(merged))


def test_merge_of_a_branch_uses_the_subtree_as_its_top_level() -> None:
    existing = [ExistingNode("s1", "chapter", 0, "Sampling"), ExistingNode("s2", "chapter", 1, "Aliasing")]
    merged = merge([DraftNode("Sampling theorem"), DraftNode("Quantisation")], existing)
    assert _states(merged) == [("matched", "s1"), ("removed", "s2"), ("added", "Quantisation")]


def test_merge_without_existing_is_all_added_and_is_deterministic() -> None:
    incoming = parse_text("- A\n  - B\n- C").nodes
    first = [n.to_json() for n in merge(incoming, [])]
    assert first == [n.to_json() for n in merge(incoming, [])]
    assert {n["state"] for n in first} == {"added"}


def walk_merged(nodes: list) -> list:
    out = []
    for node in nodes:
        out.append(node)
        out.extend(walk_merged(node.children))
    return out


# ---------------------------------------------------------------- budget
@pytest.mark.parametrize(("values", "total"), [([1, 1, 1], 10), ([3, 1], 7.3), ([0, 0], 1), ([5, 2, 9, 1], 350)])
def test_scale_is_exact_in_tenths(values: list[float], total: float) -> None:
    result = scale(values, total)
    assert round(sum(result), 1) == total and all(v >= 0.1 for v in result)


def test_distribute_fills_only_missing_budgets_by_leaf_count() -> None:
    nodes = parse_text("- A (100 pages)\n  - A1\n  - A2 (10 pages)\n- B\n  - B1\n  - B2\n- C").nodes
    filled = distribute(nodes, 350)
    a, b, c = filled
    assert a.n_pages == 100 and [x.n_pages for x in a.children] == [90.0, 10.0]
    assert (b.n_pages, c.n_pages) == (166.7, 83.3)
    assert round(sum(x.n_pages or 0 for x in b.children), 1) == 166.7
    assert nodes[1].n_pages is None  # input untouched


def test_distribute_rolls_up_stated_children_and_averages_overbooked_siblings() -> None:
    # A and B already use up the 10 pages: C gets their average per leaf
    # (25 pages over 3 leaves), and nothing stated is rewritten.
    nodes = parse_text("- A\n  - A1 (3 pages)\n  - A2 (2 pages)\n- B (20 pages)\n- C").nodes
    a, b, c = distribute(nodes, 10)
    assert (a.n_pages, b.n_pages, c.n_pages) == (5.0, 20.0, 8.3)
    assert [n.n_pages for n in walk(distribute(parse_text("- X\n  - Y\n- Z").nodes, None))] == [1.0, 1.0, 1.0]


def test_fit_rescales_every_level() -> None:
    nodes = [DraftNode("A", n_pages=1, children=[DraftNode("A1", n_pages=1), DraftNode("A2", n_pages=3)]), DraftNode("B", n_pages=1)]
    fitted = fit(nodes, 350)
    assert top_total(fitted) == 350 and [n.n_pages for n in fitted] == [175.0, 175.0]
    assert [n.n_pages for n in fitted[0].children] == [43.8, 131.2]


# ------------------------------------------------------------ hostile input
@pytest.mark.parametrize(
    "text",
    [
        "# a" + " " * 50_000 + "x",
        "**a" + " " * 50_000 + ":x",
        "a" + " " * 50_000 + "x\n- b",
        "\n".join(" " * i + "- n" for i in range(3000)),
        "\n".join("1." * i + " T" for i in range(1, 400)),
        "*" * 100_000,
    ],
)
def test_pathological_text_parses_fast_and_shallow(text: str) -> None:
    started = time.perf_counter()
    result = parse_text(text, 5)
    assert time.perf_counter() - started < 2.0
    assert max((_depth(n) for n in result.nodes), default=0) <= 5


def _depth(node: DraftNode) -> int:
    return 1 + max((_depth(c) for c in node.children), default=0)


def test_deeply_nested_json_is_an_input_error(tmp_path: Path) -> None:
    path = tmp_path / "deep.json"
    path.write_text("[" + '{"title": "x", "children": [' * 5000 + "]}" * 5000 + "]", encoding="utf-8")
    with pytest.raises(OutlineParseError):
        parse_file(path)


def test_merge_of_large_dissimilar_outlines_is_bounded() -> None:
    import random

    rng = random.Random(7)
    words = ["alpha", "beta", "gamma", "delta", "omega", "sigma", "kappa", "theta", "lambda", "zeta"]
    title = lambda: " ".join(rng.choice(words) + str(rng.randint(0, 999)) for _ in range(4))  # noqa: E731
    incoming = [DraftNode(title()) for _ in range(1000)]
    existing = [ExistingNode(str(i), None, i, title()) for i in range(1000)]
    started = time.perf_counter()
    merge(incoming, existing)
    assert time.perf_counter() - started < 10.0


def test_command_line_prints_json_and_exits_2_for_unreadable(tmp_path: Path) -> None:
    import subprocess
    import sys

    good = tmp_path / "plan.md"
    good.write_text("- A\n  - B", encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "engine.outline", str(good)], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == {
        "nodes": [{"title": "A", "summary": "", "n_pages": None, "children": [{"title": "B", "summary": "", "n_pages": None, "children": []}]}],
        "warnings": [],
    }
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"nope")
    failed = subprocess.run([sys.executable, "-m", "engine.outline", str(bad)], capture_output=True, text=True)
    assert failed.returncode == 2 and "DOCX" in failed.stderr


def test_a_new_node_takes_what_is_left_or_an_equal_share() -> None:
    assert place_new_node(25, []) == (25, None)
    assert place_new_node(25, [10, 5]) == (10, None)
    share, siblings = place_new_node(350, [350])
    assert (share, siblings) == (175, [175])
    share, siblings = place_new_node(350, [175, 175])
    assert share == 116.7 and siblings is not None and round(sum(siblings) + share, 1) == 350
    assert place_new_node(10, [1, 1, 30]) == (10.7, None)  # never rewrites a mismatched group
    assert place_new_node(None, []) == (1.0, None)
