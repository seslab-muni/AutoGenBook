"""The `polish` stage of the book pipeline (issue #200): applied after a
section is written, logged per section, never fatal, resumable, and
ordered before the consistency pass."""

from __future__ import annotations

import json
import re
from pathlib import Path

from engine.pipeline.plan import LeafStatus, plan_generation
from fake_llm import FakeLLM
from helpers import api_run, make_work_dir

_PARAGRAPH_RE = re.compile(r"(?m)^\[(\d+)\] (Fake generated content for)")


def _fix_lead(call) -> dict:  # noqa: ANN001
    """Rewords the fake writer's paragraph lead-in once per paragraph."""
    return {"edits": [
        {"p": int(n), "find": lead, "replace": "Fake written content for", "type": "wording"}
        for n, lead in _PARAGRAPH_RE.findall(call.user)
    ]}


def _sections(out: Path) -> dict[str, str]:
    return {p.stem: p.read_text(encoding="utf-8") for p in sorted((out / "sections").glob("*.md"))}


def test_plan_puts_polish_after_each_leaf_and_before_consistency() -> None:
    leaves = [LeafStatus("1"), LeafStatus("2", done=True), LeafStatus("3")]
    plan = plan_generation(leaves, polish=True, polish_pending=["2"])
    by_id = {t.id: t for t in plan.tasks}
    assert by_id["polish:1"].deps == ("length:1",) and by_id["polish:3"].deps == ("length:3",)
    assert by_id["polish:2"].deps == ()  # an existing section an earlier run did not polish
    assert {"polish:1", "polish:2", "polish:3"} <= set(by_id["consistency"].deps)
    assert all(by_id[f"polish:{k}"].priority < by_id["consistency"].priority for k in "123")
    assert not any(t.kind == "polish" for t in plan_generation(leaves).tasks)


def test_polish_edits_sections_and_logs_them(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    run = api_run(work, FakeLLM(overrides={"CopyEdits": _fix_lead}), outline="generate")
    assert run.exit_code == 0, run.text
    out = work / "out"
    sections = _sections(out)
    assert sections and all("Fake written content for" in body and "Fake generated content for" not in body for body in sections.values())
    reports = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (out / "section_polish").glob("*.json")}
    assert set(reports) == set(sections)
    first = next(iter(reports.values()))["passes"][0]
    assert first["stage"] == "section" and first["rejected"] == []
    assert first["applied"] and first["applied"][0]["removed"] == "Fake generated content for"
    meta = json.loads((out / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["stats"]["polish"]["sections"] == len(sections) and meta["stats"]["polish"]["applied"] > 0
    pending = json.loads((out / ".kb_cache" / "engine" / "sections.json").read_text(encoding="utf-8"))
    assert not any(entry.get("polish_pending") for entry in pending.values())


def test_no_polish_flag_skips_the_pass(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    fake = FakeLLM(overrides={"CopyEdits": _fix_lead})
    run = api_run(work, fake, outline="generate", extra=["--no-polish"])
    assert run.exit_code == 0, run.text
    assert not any(c.schema_name == "CopyEdits" for c in fake.calls)
    assert not (work / "out" / "section_polish").exists()
    assert all("Fake generated content for" in body for body in _sections(work / "out").values())


def test_a_failing_polish_keeps_the_text_and_the_run(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    fake = FakeLLM(overrides={"CopyEdits": lambda call: {"edits": "not a list"}})
    run = api_run(work, fake, outline="generate")
    assert run.exit_code == 0, run.text
    sections = _sections(work / "out")
    assert sections and all("Fake generated content for" in body for body in sections.values())
    reports = [json.loads(p.read_text(encoding="utf-8")) for p in (work / "out" / "section_polish").glob("*.json")]
    assert reports and all(p["failed_chunks"] and not p["applied"] for r in reports for p in r["passes"])


def test_polish_pending_is_resumed(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    first = api_run(work, FakeLLM(), outline="generate", extra=["--no-polish"])
    assert first.exit_code == 0, first.text
    meta_path = work / "out" / ".kb_cache" / "engine" / "sections.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    key = sorted(meta)[0]
    meta[key]["polish_pending"] = True  # as if the run stopped between the length and the polish stage
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    fake = FakeLLM(overrides={"CopyEdits": _fix_lead})
    resumed = api_run(work, fake, outline="generate", resume=True)
    assert resumed.exit_code == 0, resumed.text
    sections = _sections(work / "out")
    assert "Fake written content for" in sections[key]
    assert all("Fake generated content for" in body for k, body in sections.items() if k != key)
    assert {c.schema_name for c in fake.calls if c.schema_name} >= {"CopyEdits"}
