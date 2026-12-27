"""Issue #466: a source attached after the last full run, staged by the web app for an export or a
text-alternative draft (its file, its bibliographic-record sidecar and its figures' sidecar). The
run keeps the knowledge base as the full run built it, but a figure placed from the new source
prints and is drafted, and a citation of it resolves to its record - and a figure excluded since
the full run is no longer printed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import figure_fixtures as fx
from engine.bibliography.sidecar import write_sidecar
from engine.figures.alt import load_alts
from engine.figures.kb import KB_FIGURES, SIDECAR_DIR, RunFigures, refresh_figures
from engine.figures.mine import MANIFEST, MineOptions, mine_source
from engine.retrieval.ids import source_id_from_path, source_marker
from fake_llm import FakeLLM
from helpers import api_argv, engine_env, make_work_dir, requires_pandoc, run_cli

RECORD = {"type": "book", "title": "Charts of Services", "author": [{"family": "Novak", "given": "Jan"}],
          "issued": {"date-parts": [[2020]]}}


def _run(work: Path, *extra: str, vision: bool = False, fake: FakeLLM | None = None, **options):
    argv, env = api_argv(work, output_format="markdown", **options)
    env = {**env, **engine_env(work.parent)}
    if vision:
        env["AUTOGENBOOK_VISION_MODEL"] = "fake-vision"
    return run_cli(argv[2:] + list(extra), fake=fake or FakeLLM(), env=env)


def _stage(work: Path, name: str, *, sidecar: bool = True) -> tuple[str, str]:
    """A source staged the way the web app stages one: `kb/<uuid>/<file>`, its record sidecar and,
    when mined at upload, its figures' sidecar. Returns (KB source id, a usable figure's id)."""
    directory = work / "kb" / name
    directory.mkdir(parents=True)
    pdf = fx.make_pdf(directory / "charts.pdf")
    target = directory / SIDECAR_DIR if sidecar else work.parent / f"mined-{name}"
    mined = mine_source(pdf, work / "kb", target, MineOptions())
    write_sidecar(directory, RECORD, "manual", None)
    figure = next(f for f in mined.figures if not f.excluded)
    return source_id_from_path(pdf, work / "kb"), figure.id


def _place(out: Path, text: str) -> str:
    key = sorted(p.stem for p in (out / "sections").glob("*.md"))[0]
    path = out / "sections" / f"{key}.md"
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")
    return key


def _markdown(out: Path) -> str:
    return next(p for p in out.glob("*.md") if p.name != "README.md").read_text(encoding="utf-8")


@pytest.fixture
def book(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    fx.every_figure_fits(monkeypatch)
    work = make_work_dir(tmp_path)
    run = _run(work)
    assert run.exit_code == 0, run.text
    return work, run.out_dir


@requires_pandoc  # the record is printed through citeproc; without pandoc, by file name
def test_an_export_prints_a_figure_and_a_citation_of_a_source_the_full_run_did_not_have(book) -> None:
    work, out = book
    sid, figure = _stage(work, "late")
    marker = source_marker(sid, page=1)
    _place(out, f"\n\nAs Novak shows {marker}.\n\n![A late chart](fig:{figure})\n")
    export = _run(work, resume=True)
    assert export.exit_code == 0, export.text
    assert "which no source has" not in export.text
    md = _markdown(out)
    assert f"](figures/{figure}.png)" in md and (out / "figures" / f"{figure}.png").is_file()
    # Cited by its record, as the editor shows it - never by its raw key.
    assert "Charts of Services" in md and marker.strip("[]") not in md.replace("\\_", "_")
    assert sid in json.loads((out / "kb_sources.json").read_text(encoding="utf-8"))["sources"]
    # The knowledge base was not rebuilt: nothing of the new source is a retrievable passage.
    chunks = json.loads((out / "kb_sources.json").read_text(encoding="utf-8"))["chunks"]
    assert not [c for c in chunks if sid in c["cite_key"]]
    # A second export finds nothing to add.
    again = _run(work, resume=True)
    assert again.exit_code == 0 and "did not have" not in again.text and f"figures/{figure}.png" in _markdown(out)


def test_the_first_source_of_a_book_written_without_any_is_printed_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The full run had no sources, so no index: the export builds the knowledge base, and still
    collects no figures by itself (nothing is drafted) - the figure placed since must print."""
    fx.every_figure_fits(monkeypatch)
    work = make_work_dir(tmp_path, with_kb=False)
    run = _run(work)
    assert run.exit_code == 0, run.text
    _sid, figure = _stage(work, "first")
    _place(run.out_dir, f"\n\n![The first chart](fig:{figure})\n")
    export = _run(work, resume=True)
    assert export.exit_code == 0, export.text
    assert f"](figures/{figure}.png)" in _markdown(run.out_dir)


def test_a_source_without_a_figure_sidecar_is_mined_once(book) -> None:
    work, out = book
    _sid, figure = _stage(work, "unmined", sidecar=False)
    _place(out, f"\n\n![A mined chart](fig:{figure})\n")
    export = _run(work, resume=True)
    assert export.exit_code == 0, export.text
    assert f"](figures/{figure}.png)" in _markdown(out)
    listed = json.loads((out / KB_FIGURES).read_text(encoding="utf-8"))["sources"]
    assert any(p.endswith("unmined/charts.pdf") for p in listed)


def test_a_text_alternative_is_drafted_for_a_figure_of_a_late_source(book) -> None:
    work, out = book
    _sid, figure = _stage(work, "late")
    _place(out, f"\n\nThe chart [fig:{figure}] rises.\n\n![A late chart](fig:{figure})\n")
    fake = FakeLLM()
    drafted = _run(work, "--draft-alt-texts", "--figure-keys", figure, resume=True, vision=True, fake=fake)
    assert drafted.exit_code == 0, drafted.text
    assert "Not drafted" not in drafted.text
    assert load_alts(out)[figure]["state"] == "drafted" and len(fake.chat_calls("AltText")) == 1


def test_a_figure_excluded_since_the_full_run_is_not_printed(book) -> None:
    work, out = book
    _sid, figure = _stage(work, "late")
    _place(out, f"\n\n![A late chart](fig:{figure})\n")
    assert _run(work, resume=True).exit_code == 0 and f"figures/{figure}.png" in _markdown(out)
    manifest = work / "kb" / "late" / SIDECAR_DIR / MANIFEST
    data = json.loads(manifest.read_text(encoding="utf-8"))
    for entry in data["figures"]:
        if entry["id"] == figure:
            entry["excluded"], entry["exclude_reason"] = True, "user"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert _run(work, resume=True).exit_code == 0
    assert f"figures/{figure}" not in _markdown(out)


def test_a_figure_whose_sidecar_is_gone_is_still_printed(book) -> None:
    """A source the figures were collected from, its sidecar since gone with its pictures (not
    staged again): mined again, so the figure the full run could print still prints."""
    import shutil

    work, out = book
    _sid, figure = _stage(work, "late")
    _place(out, f"\n\n![A late chart](fig:{figure})\n")
    assert _run(work, resume=True).exit_code == 0 and f"figures/{figure}.png" in _markdown(out)
    shutil.rmtree(work / "kb" / "late" / SIDECAR_DIR)
    shutil.rmtree(out / "figures")
    assert _run(work, resume=True).exit_code == 0
    assert f"](figures/{figure}.png)" in _markdown(out)


async def test_refresh_keeps_a_description_the_sidecar_has_none_for(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    out = tmp_path / "out"
    out.mkdir()
    directory = kb / "src"
    directory.mkdir(parents=True)
    pdf = fx.make_pdf(directory / "charts.pdf")
    mine_source(pdf, kb, directory / SIDECAR_DIR, MineOptions())
    first = await refresh_figures(kb, out, options=MineOptions())
    figure = next(iter(first.figures.values()))
    figure.record.description = "A bar chart drawn by the collecting run"
    first.dump(out)
    again = await refresh_figures(kb, out, options=MineOptions())
    assert again.figures[figure.id].record.description == "A bar chart drawn by the collecting run"
    assert RunFigures.load(out).sources == {pdf.resolve()}
