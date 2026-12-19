"""`--plan-only` (issue #185): an outline proposal from the topic, an author's
draft and the sources - chapters first, then each chapter's sections - and
nothing written but the proposal."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.outline.sources import sources_map
from engine.retrieval.types import Chunk
from helpers import make_work_dir, project_structure, run_cli, write_project


def _plan(out: Path) -> list[dict]:
    return json.loads((out / "plan.json").read_text(encoding="utf-8"))["nodes"]


def test_plan_only_proposes_chapters_then_sections_grounded_in_the_sources(tmp_path: Path, fake_llm) -> None:
    work = make_work_dir(tmp_path)
    hint = work / "plan_hint.txt"
    hint.write_text("Week 1: Origins\nWeek 2: Machines\nAssessment: exam", encoding="utf-8")
    run = run_cli(
        ["--mode", "book", "-i", str(work / "book_input.txt"), "-o", str(work / "out"), "--kb-dir", str(work / "kb"),
         "--use-txt", "--plan-only", "--plan-hint", str(hint), "--plan-instruction", "Keep it practical"],
        fake=fake_llm,
    )
    assert run.exit_code == 0, run.text
    nodes = _plan(run.out_dir)
    assert len(nodes) >= 3 and all(len(chapter["children"]) >= 2 for chapter in nodes)
    assert run.run_meta()["run_kind"] == "plan"
    assert not (run.out_dir / "sections").exists() or not any((run.out_dir / "sections").iterdir())

    [planner] = fake_llm.chat_calls("ChapterPlan")
    assert "Source:" in planner.prompt and "Week 1: Origins" in planner.prompt and "Keep it practical" in planner.prompt
    subdivisions = fake_llm.chat_calls("SubdivisionPlan")
    assert len(subdivisions) == len(nodes)  # one retrieval-backed sections pass per chapter
    assert not fake_llm.chat_calls("SectionDraft")


def test_plan_only_works_without_sources(tmp_path: Path, fake_llm) -> None:
    work = make_work_dir(tmp_path, with_kb=False)
    run = run_cli(["--mode", "book", "-i", str(work / "book_input.txt"), "-o", str(work / "out"), "--use-txt", "--plan-only"], fake=fake_llm)
    assert run.exit_code == 0, run.text
    assert _plan(run.out_dir)
    assert "(no sources)" in fake_llm.chat_calls("ChapterPlan")[0].prompt


def test_plan_node_replaces_only_that_branch(tmp_path: Path, fake_llm) -> None:
    work = make_work_dir(tmp_path, with_kb=False)
    write_project(work, project_structure())
    run = run_cli(
        ["--mode", "book", "-i", str(work / "book_input.txt"), "-o", str(work / "out"), "-j", "book_structure.json",
         "--use-json", "--plan-only", "--plan-node", "2", "--plan-instruction", "More on hardware"],
        fake=fake_llm,
    )
    assert run.exit_code == 0, run.text
    nodes = _plan(run.out_dir)
    assert [n["title"] for n in nodes[0]["children"]] == ["Pascal and Leibniz", "The Difference Engine"]
    assert [n["title"] for n in nodes[1]["children"]] != ["ENIAC", "The stored program"]
    assert "Writing instructions" not in json.dumps(nodes)
    [call] = fake_llm.chat_calls("SubdivisionPlan")
    assert "More on hardware" in call.prompt
    assert not fake_llm.chat_calls("ChapterPlan")


def test_plan_node_needs_the_structure(tmp_path: Path, fake_llm) -> None:
    work = make_work_dir(tmp_path, with_kb=False)
    run = run_cli(["--mode", "book", "-i", str(work / "book_input.txt"), "-o", str(work / "out"), "--plan-only", "--plan-node", "2"], fake=fake_llm)
    assert run.exit_code != 0 and "--use-json" in run.text


def _chunk(doc: int, path: list[str]) -> Chunk:
    return Chunk(source_path="/x", rel_path="x", source_id="s", loc="", rid="r", cite_key="k", text="t",
                 heading_path=path, page=None, slide=None, section=0, position=0, doc=doc)


def test_sources_map_lists_each_sources_headings_in_order() -> None:
    chunks = [_chunk(0, ["Maglio 2009", "Service systems", "Actors"]), _chunk(0, ["Maglio 2009", "Service systems", "Actors"]),
              _chunk(0, ["Maglio 2009", "Value"]), _chunk(1, ["Vargo 2004"])]
    assert sources_map(chunks) == (
        "Source: Maglio 2009 (3 passages)\n  - Service systems\n    - Actors\n  - Value\n\nSource: Vargo 2004 (1 passages)"
    )
    assert sources_map([]) == "(no sources)"
    assert sources_map(chunks * 500, max_chars=60).endswith("...")
