"""Figure mining (`engine.figures`): captions, region grouping, junk filters,
and end-to-end mining of generated PDF/PPTX/DOCX/image sources."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import figure_fixtures as fx
from helpers import requires_libreoffice
from engine.figures.captions import mentions, parse_caption
from engine.figures.filters import Judged, judge
from engine.figures.layout import Box, Graphic, TextLine, find_regions, paragraph_lines
from engine.figures.mine import MANIFEST, MineOptions, SourceFigures, mine_source
from engine.figures.types import FigureRecord, make_credit_key, make_figure_id
from engine.retrieval.ids import source_id_from_path

REPO_ROOT = Path(__file__).resolve().parents[2]


# ----------------------------------------------------------------- captions
@pytest.mark.parametrize(
    ("line", "label", "text", "table"),
    [
        ("Figure 3.2: Service blueprint of a bank", "Figure 3.2", "Service blueprint of a bank", False),
        ("Fig. 4 The value chain", "Fig. 4", "The value chain", False),
        ("Obr. 3 – Schéma služby", "Obr. 3", "Schéma služby", False),
        ("Obrázek 12: Graf zaměstnanosti", "Obrázek 12", "Graf zaměstnanosti", False),
        ("Abbildung 2.1. Wertschöpfung", "Abbildung 2.1", "Wertschöpfung", False),
        ("Table 2: Summary statistics", "Table 2", "Summary statistics", True),
        ("Exhibit 5: Revenue by region", "Exhibit 5", "Revenue by region", False),
    ],
)
def test_parse_caption(line: str, label: str, text: str, table: bool) -> None:
    caption = parse_caption(line)
    assert caption is not None
    assert (caption.label, caption.text, caption.is_table) == (label, text, table)


@pytest.mark.parametrize("line", ["Figure 1 shows the simulated relationship", "Figures are drawn to scale.", "Figurative speech", "In Figure 2: no"])
def test_parse_caption_rejects_prose(line: str) -> None:
    assert parse_caption(line) is None


def test_mentions() -> None:
    assert mentions("As Figure 3 shows, demand rises.", "Figure 3")
    assert mentions("(see Fig. 3)", "Figure 3")
    assert mentions("jak ukazuje obr. 3.2", "Obr. 3.2")
    assert not mentions("As Figure 31 shows", "Figure 3")
    assert not mentions("Figure 3.2 is elsewhere", "Figure 3")


# ------------------------------------------------------------------- layout
def test_find_regions_groups_near_objects_and_keeps_distant_ones_apart() -> None:
    near = [Graphic(Box(100, 100, 150, 140), "path"), Graphic(Box(154, 100, 200, 140), "path")]
    far = [Graphic(Box(100, 400, 180, 460), "image")]
    regions = sorted(find_regions(near + far, 595, 842), key=lambda r: r.box.top)
    assert len(regions) == 2
    assert regions[0].box == Box(100, 100, 200, 140) and regions[0].n_paths == 2
    assert regions[1].n_images == 1 and regions[1].origin == "raster"


def test_find_regions_handles_boxes_on_the_page_edge() -> None:
    regions = find_regions([Graphic(Box(590, 838, 595, 842), "path")], 595, 842)
    assert len(regions) == 1


def test_paragraph_lines_marks_running_text_only() -> None:
    lines = [TextLine(Box(72, 100 + 12 * i, 500, 110 + 12 * i), "running text") for i in range(4)]
    lines.append(TextLine(Box(300, 400, 340, 408), "label"))
    assert paragraph_lines(lines) == {0, 1, 2, 3}


# ------------------------------------------------------------------ filters
def _judged(locator: int, phash: str = "0f0f0f0f0f0f0f0f", **kw: object) -> Judged:
    values = {"label": "", "ink": 0.2, "has_caption": False, "area_share": 0.2, "confidence": 0.5}
    values.update(kw)
    return Judged(locator=locator, phash=phash, **values)


def test_judge_marks_repeated_duplicate_blank_small_decorative() -> None:
    items = [
        _judged(2, "ffff000000000000"), _judged(3, "ffff000000000001"), _judged(4, "ffff000000000000"),  # a logo
        _judged(5, "00000000ffffffff", has_caption=True, label="Figure 1"),
        _judged(6, "00000000ffffffff"),  # the same picture again, uncaptioned
        _judged(7, "1234123412341234", ink=0.001),
        _judged(8, "abcdabcdabcdabcd", area_share=0.01),
        _judged(1, "5555aaaa5555aaaa"),  # the cover
    ]
    judge(items, pages=10)
    assert [i.reason for i in items] == ["repeated", "repeated", "repeated", "", "", "blank", "small", "decorative"]


def test_judge_never_calls_captioned_lookalikes_repeated() -> None:
    """Charts in one house style hash alike; their captions tell them apart."""
    items = [_judged(n, "ffff000000000000", has_caption=True, label=f"Figure {n}") for n in (2, 3, 4)]
    judge(items, pages=10)
    assert [i.reason for i in items] == ["", "", ""]


def test_judge_duplicate_keeps_the_captioned_one() -> None:
    items = [_judged(2, "ffff000000000000"), _judged(5, "ffff000000000000", has_caption=True, label="")]
    judge(items, pages=10)
    assert [i.reason for i in items] == ["duplicate", ""]


# --------------------------------------------------------------------- ids
def test_ids_follow_chunk_ids() -> None:
    assert make_figure_id("report_pdf_ab12cd34", "page", 12, 1) == "fig_report_pdf_ab12cd34_page_12_1"
    assert make_figure_id("pic_png_ab12cd34", "image", None, 1) == "fig_pic_png_ab12cd34_image_1"
    assert make_credit_key("report_pdf_ab12cd34", "page", 12) == "kb_report_pdf_ab12cd34_page_12"
    assert make_credit_key("deck_pptx_ab12cd34", "slide", 3) == "kb_deck_pptx_ab12cd34_slide_3"
    assert make_credit_key("notes_docx_ab12cd34", "figure", 2) == "kb_notes_docx_ab12cd34"


def test_record_round_trip_ignores_unknown_keys() -> None:
    record = FigureRecord(
        id="fig_x_page_1_1", source_id="x", rel_path="a.pdf", locator="page", number=1, index=1, asset="page_1_1.png",
        width=10, height=10, sha256="0" * 64, phash="0" * 16, origin="vector",
    )
    data = record.to_json() | {"future_field": 1}
    assert FigureRecord.from_json(data) == record
    assert record.loc == "page 1"


# ------------------------------------------------------------ end to end
@pytest.fixture(scope="module")
def kb(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("kb")
    fx.make_pdf(root / "report.pdf")
    fx.make_pptx(root / "deck.pptx")
    fx.make_docx(root / "notes.docx")
    fx.make_image(root / "service-blueprint.png")
    return root


def _mine(kb: Path, name: str, out: Path, **options: object) -> SourceFigures:
    return mine_source(kb / name, kb, out, MineOptions(**options))


def test_pdf_vector_chart_and_raster_photo_with_captions(kb: Path, tmp_path: Path) -> None:
    result = _mine(kb, "report.pdf", tmp_path)
    kept = result.kept
    sid = source_id_from_path(kb / "report.pdf", kb)
    assert [f.id for f in kept] == [f"fig_{sid}_page_2_1", f"fig_{sid}_page_3_1"]
    chart, photo = kept
    assert (chart.origin, chart.label, chart.caption) == ("vector", "Figure 1", "Growth of service employment, 1950-2020.")
    assert "As Figure 1 shows" in chart.context
    assert chart.asset.endswith(".png") and chart.width > 800
    assert (photo.origin, photo.label) == ("raster", "Figure 2")
    assert photo.asset.endswith(".jpg")  # a photograph is stored as JPEG
    assert not any(f.number == 4 for f in result.figures)  # a frame around text is no figure
    assert all(f.number != 1 for f in kept)  # the logo on every page is page furniture
    manifest = json.loads((tmp_path / MANIFEST).read_text(encoding="utf-8"))
    assert manifest["source_id"] == sid and len(manifest["figures"]) == len(result.figures)
    for record in result.figures:
        assert (tmp_path / record.asset).is_file()


def test_pptx_pictures_logo_repeated_caption_to_nearest(kb: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOGENBOOK_SOFFICE", "")  # the embedded-picture path
    result = _mine(kb, "deck.pptx", tmp_path)
    by_reason = {(f.number, f.exclude_reason) for f in result.figures}
    assert {(1, "repeated"), (2, "repeated"), (3, "repeated")} <= by_reason
    [photo] = result.kept
    assert (photo.locator, photo.number, photo.label) == ("slide", 2, "Figure 3")
    assert photo.context.startswith("Slide 2: service design")
    assert photo.context.count("Slide 2") == 1


def test_docx_picture_with_following_caption(kb: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOGENBOOK_SOFFICE", "")  # the embedded-picture path
    [figure] = _mine(kb, "notes.docx", tmp_path).figures
    assert (figure.locator, figure.number, figure.label, figure.caption) == ("figure", 1, "Figure 4", "A service blueprint drawn on a whiteboard.")
    assert "Figure 4 shows one" in figure.context and not figure.excluded


def test_image_source_is_one_figure_named_after_the_file(kb: Path, tmp_path: Path) -> None:
    [figure] = _mine(kb, "service-blueprint.png", tmp_path).figures
    assert figure.id.endswith("_image_1") and figure.origin == "upload" and figure.caption == "Service blueprint"
    assert figure.loc == ""


def test_image_source_rejects_decompression_bombs(tmp_path: Path) -> None:
    from PIL import Image

    path = tmp_path / "huge.png"
    Image.new("1", (9000, 9000)).save(path)
    with pytest.raises(ValueError, match="pixel limit"):
        mine_source(path, tmp_path, tmp_path / "out")


def test_cache_is_reused_and_rebound_to_the_new_path(kb: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    first = _mine(kb, "report.pdf", tmp_path / "a", cache_dir=cache)
    assert not first.from_cache
    other_root = tmp_path / "other"
    (other_root / "sub").mkdir(parents=True)
    (other_root / "sub" / "renamed.pdf").write_bytes((kb / "report.pdf").read_bytes())
    second = mine_source(other_root / "sub" / "renamed.pdf", other_root, tmp_path / "b", MineOptions(cache_dir=cache))
    assert second.from_cache
    sid = source_id_from_path(other_root / "sub" / "renamed.pdf", other_root)
    assert [f.id for f in second.figures] == [f.id.replace(first.source_id, sid) for f in first.figures]
    assert all((tmp_path / "b" / f.asset).is_file() for f in second.figures)
    assert SourceFigures.load(tmp_path / "b").source_id == sid


def test_limit_keeps_the_most_likely(kb: Path, tmp_path: Path) -> None:
    result = _mine(kb, "report.pdf", tmp_path, max_figures=1)
    assert [f.label for f in result.figures] == ["Figure 1"] or [f.label for f in result.figures] == ["Figure 2"]
    assert result.warnings and len(list(tmp_path.glob("page_*"))) == 1


def test_cli_prints_a_summary(kb: Path, tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "engine.figures", str(kb / "report.pdf"), "--out", str(tmp_path), "--root", str(kb)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120, check=True,
        env={**os.environ, "AUTOGENBOOK_KB_EXTRACT_CACHE_DIR": ""},
    )
    summary = json.loads(proc.stdout.strip().splitlines()[-1])
    assert summary["kept"] == 2 and summary["source_id"] == source_id_from_path(kb / "report.pdf", kb)


@pytest.mark.parametrize(("megabytes", "ok"), [(2048, True), (64, False)])
def test_cli_memory_limit(kb: Path, tmp_path: Path, megabytes: int, ok: bool) -> None:
    """`--max-memory-mb` (the API's worker passes it): enough memory mines as
    usual, too little fails the process instead of the machine."""
    proc = subprocess.run(
        [sys.executable, "-m", "engine.figures", str(kb / "report.pdf"), "--out", str(tmp_path), "--root", str(kb),
         "--max-memory-mb", str(megabytes)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
        env={**os.environ, "AUTOGENBOOK_KB_EXTRACT_CACHE_DIR": ""},
    )
    assert (proc.returncode == 0) is ok, proc.stderr[-2000:]


def test_cli_caps_the_blas_pool_before_numpy_loads(kb: Path, tmp_path: Path) -> None:
    """On a 128-CPU node the worker's 2-CPU miner died at once: with no thread
    variable in the environment `engine_env` builds, OpenBLAS sized its pool by
    the node's CPUs and could not allocate it under `--max-memory-mb 2048`.
    This mines a PDF (its layout step loads numpy) through the `-m` entry point,
    under the limit, in such an environment, then asks OpenBLAS how many threads
    it runs. A small machine cannot reproduce the allocation failure itself, but
    the pool is as large as its CPU count unless the entry point capped it first
    (on a one-CPU machine this proves nothing)."""
    probe = (
        "import json, os, runpy, sys\n"
        "sys.argv[0] = 'engine.figures'\n"
        "try:\n"
        "    runpy.run_module('engine.figures', run_name='__main__', alter_sys=True)\n"
        "except SystemExit as stop:\n"
        "    code = stop.code\n"
        "from threadpoolctl import threadpool_info\n"
        "blas = [pool['num_threads'] for pool in threadpool_info() if pool['user_api'] == 'blas']\n"
        "print(json.dumps({'code': code, 'blas': blas, 'omp': os.environ.get('OMP_NUM_THREADS')}))\n"
    )
    env = {name: value for name, value in os.environ.items() if not name.endswith("_NUM_THREADS")}
    proc = subprocess.run(
        [sys.executable, "-c", probe, str(kb / "report.pdf"), "--out", str(tmp_path), "--root", str(kb), "--max-memory-mb", "2048"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120, env={**env, "AUTOGENBOOK_KB_EXTRACT_CACHE_DIR": ""},
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    *mined, probed = proc.stdout.strip().splitlines()
    assert json.loads(mined[-1])["kept"] == 2
    assert json.loads(probed) == {"code": 0, "blas": [1], "omp": "1"}


def test_large_pdf_stays_within_bounded_memory(kb: Path, tmp_path: Path) -> None:
    """A 60-page document with a figure on every page is mined page by page
    (issue #178): peak memory must stay flat, whatever the page count."""
    big = fx.make_long_pdf(tmp_path / "big.pdf", 60)
    # ru_maxrss survives exec, so a child forked straight from this (large)
    # test process would report the test process's memory: measure the miner
    # as the child of a small launcher instead.
    launcher = (
        "import json, os, subprocess, sys\n"
        "p = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE)\n"
        "out = p.stdout.read()\n"
        "_pid, status, usage = os.wait4(p.pid, 0)\n"
        "print(json.dumps({'code': os.waitstatus_to_exitcode(status), 'rss_kb': usage.ru_maxrss, 'out': out.decode()}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", launcher, sys.executable, "-m", "engine.figures", str(big), "--out", str(tmp_path / "out"), "--max-figures", "400"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=600, env={**os.environ, "AUTOGENBOOK_KB_EXTRACT_CACHE_DIR": ""},
    )
    assert proc.returncode == 0, proc.stderr
    measured = json.loads(proc.stdout.strip().splitlines()[-1])
    assert measured["code"] == 0, proc.stderr
    summary = json.loads(measured["out"].strip().splitlines()[-1])
    assert summary["kept"] == 60
    peak_mb = measured["rss_kb"] / 1024  # kilobytes on Linux
    assert peak_mb < 500, f"peak RSS {peak_mb:.0f} MB"


# ------------------------------------------------------------ hostile input
def test_eps_under_an_image_name_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "picture.png"
    path.write_bytes(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nshowpage\n")
    with pytest.raises(Exception, match="(?i)cannot identify|not identified"):
        mine_source(path, tmp_path, tmp_path / "out")


def test_oversized_and_rotated_pages(tmp_path: Path, kb: Path) -> None:
    """A page beyond the specification's size is skipped (bounded memory); a
    rotated page still yields its figure, turned for display."""
    import pypdfium2 as pdfium

    source = pdfium.PdfDocument(str(kb / "report.pdf"))
    doc = pdfium.PdfDocument.new()
    doc.new_page(60_000, 60_000).close()
    doc.import_pages(source, [1])
    page = doc[1]
    page.set_rotation(90)
    page.close()
    doc.save(str(tmp_path / "odd.pdf"))
    doc.close()
    source.close()
    result = mine_source(tmp_path / "odd.pdf", tmp_path, tmp_path / "out")
    [chart] = result.kept
    assert chart.number == 2 and chart.label == "Figure 1"
    assert chart.height > chart.width  # a landscape chart on a page turned by 90 degrees


def test_a_missing_cached_image_means_mining_again(kb: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    first = _mine(kb, "report.pdf", tmp_path / "a", cache_dir=cache)
    [entry] = list(cache.iterdir())
    (entry / first.figures[0].asset).unlink()
    second = _mine(kb, "report.pdf", tmp_path / "b", cache_dir=cache)
    assert not second.from_cache and [f.id for f in second.figures] == [f.id for f in first.figures]


def test_candidate_budget_stops_a_huge_file(tmp_path: Path) -> None:
    fx.make_long_pdf(tmp_path / "long.pdf", 8)
    result = mine_source(tmp_path / "long.pdf", tmp_path, tmp_path / "out", MineOptions(max_figures=2))
    assert len(result.figures) == 2 and any("stopped after 6" in w for w in result.warnings)


def test_file_outside_the_root_gets_a_consistent_identity(kb: Path, tmp_path: Path) -> None:
    result = mine_source(kb / "service-blueprint.png", tmp_path, tmp_path / "out")
    assert result.rel_path == "service-blueprint.png"
    assert result.source_id == source_id_from_path(kb / "service-blueprint.png", kb)


# ------------------------------------------------------------ LibreOffice
@requires_libreoffice
def test_pptx_chart_is_rendered_through_libreoffice(tmp_path: Path) -> None:
    deck = fx.make_chart_pptx(tmp_path / "chart.pptx")
    result = mine_source(deck, tmp_path, tmp_path / "out")
    [chart] = result.kept
    assert (chart.locator, chart.number, chart.origin, chart.label) == ("slide", 2, "rendered", "Figure 5")


def test_without_libreoffice_only_embedded_pictures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOGENBOOK_SOFFICE", "")
    deck = fx.make_chart_pptx(tmp_path / "chart.pptx")
    assert mine_source(deck, tmp_path, tmp_path / "out").figures == []


def test_a_failing_libreoffice_falls_back_to_pictures(kb: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "soffice"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setenv("AUTOGENBOOK_SOFFICE", str(fake))
    result = mine_source(kb / "deck.pptx", kb, tmp_path / "out")
    assert [f.label for f in result.kept] == ["Figure 3"]
    assert any("only embedded pictures" in w for w in result.warnings)


@requires_libreoffice
def test_docx_rendered_keeps_figure_locators(kb: Path, tmp_path: Path) -> None:
    result = mine_source(kb / "notes.docx", kb, tmp_path / "out")
    assert result.rendered is True
    assert [(f.locator, f.number, f.label) for f in result.kept] == [("figure", 1, "Figure 4")]


def _fake_soffice(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake-soffice"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(0o755)
    return script


def test_libreoffice_gets_a_scrubbed_environment_and_a_hardened_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engine.figures.render_office import OfficeRenderError, render_to_pdf

    record = tmp_path / "seen"
    script = _fake_soffice(tmp_path, f'env > "{record}.env"; cat "$HOME/user/registrymodifications.xcu" > "{record}.xcu"; exit 1\n')
    monkeypatch.setenv("AUTOGENBOOK_LLM_API_KEY", "secret-key")
    with pytest.raises(OfficeRenderError):
        render_to_pdf(tmp_path / "x.pptx", tmp_path / "out", binary=str(script))
    env = (tmp_path / "seen.env").read_text()
    assert "secret-key" not in env and "AUTOGENBOOK" not in env
    assert "DisableMacrosExecution" in (tmp_path / "seen.xcu").read_text()


def test_a_timeout_kills_the_whole_libreoffice_process_tree(tmp_path: Path) -> None:
    import os
    import time

    from engine.figures.render_office import OfficeRenderError, render_to_pdf

    pid_file = tmp_path / "child.pid"
    script = _fake_soffice(tmp_path, f'sleep 60 & echo $! > "{pid_file}"; wait\n')
    with pytest.raises(OfficeRenderError, match="did not finish"):
        render_to_pdf(tmp_path / "x.pptx", tmp_path / "out", binary=str(script), timeout_s=1)
    child = int(pid_file.read_text())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)


def test_a_failed_rendering_is_not_cached(kb: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOGENBOOK_SOFFICE", str(_fake_soffice(tmp_path, "exit 1\n")))
    result = _mine(kb, "deck.pptx", tmp_path / "out", cache_dir=tmp_path / "cache")
    assert result.rendered is False
    assert not (tmp_path / "cache").exists() or not list((tmp_path / "cache").iterdir())


@requires_libreoffice
def test_libreoffice_runs_under_an_inherited_soft_memory_limit(tmp_path: Path) -> None:
    """The miner may cap its own address space (soft limit); LibreOffice, which
    reserves far more than it uses, must still convert."""
    deck = fx.make_chart_pptx(tmp_path / "chart.pptx")
    code = (
        "import resource, sys; from pathlib import Path;"
        "soft, hard = resource.getrlimit(resource.RLIMIT_AS);"
        "resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024**2, hard));"
        "from engine.figures.render_office import render_to_pdf, soffice;"
        f"print(render_to_pdf(Path({str(deck)!r}), Path({str(tmp_path / 'out')!r}), binary=soffice()))"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, timeout=240)
    assert proc.returncode == 0, proc.stderr[-500:]
    assert (tmp_path / "out" / "chart.pdf").is_file()


def test_the_rendered_frame_leaves_the_caption_out() -> None:
    """A caption set close under its drawing (or over it) is not rendered into the picture (issue #187)."""
    from engine.figures.layout import Box
    from engine.figures.pdf import _clear_of_caption

    frame = Box(50, 100, 450, 300)
    assert _clear_of_caption(frame, Box(60, 296, 440, 320)) == Box(50, 100, 450, 293.5)  # below, overlapping
    assert _clear_of_caption(frame, Box(60, 90, 440, 104)) == Box(50, 106.5, 450, 300)  # above
    # Close-out item 4a: a caption just below the frame (its accents and anti-aliasing reach above
    # its text box) is kept clear too - it left a faint sliver of its first line at the edge.
    assert _clear_of_caption(frame, Box(60, 301, 440, 320)) == Box(50, 100, 450, 298.5)
    assert _clear_of_caption(frame, Box(60, 310, 440, 330)) == frame  # clear already
    assert _clear_of_caption(frame, None) == frame
    assert _clear_of_caption(frame, Box(60, 150, 440, 330)) == frame  # would cut most of the drawing: left alone


def test_outlined_and_one_path_drawings_need_their_caption(tmp_path: Path) -> None:
    """Issue #232: a flowchart of grey hairline boxes and a diagram drawn as one path are figures
    when a figure caption sits next to them; the same drawings without a caption stay out (a lone
    path is a box or a rule, faint strokes alone are no proof of a drawing)."""
    kb = tmp_path / "kb"
    kb.mkdir()
    fx.make_outline_pdf(kb / "outlines.pdf")
    result = _mine(kb, "outlines.pdf", tmp_path / "out")
    assert [(f.number, f.label) for f in result.kept] == [(1, "Figure 1"), (2, "Figure 2")]
    first, second = result.kept
    assert first.caption == "How a service request moves through the desk."
    assert second.caption == "Structuration in service ecosystems."  # not continued by the drawing's first label


def test_a_crop_box_larger_than_the_media_box_renders_where_the_boxes_are(tmp_path: Path) -> None:
    """A malformed page whose crop box reaches past its media box is rendered as the media box:
    geometry in the crop box's frame would put the crop off by the difference."""
    import pypdfium2 as pdfium

    from engine.figures.pdf import _page_box

    source = fx.make_pdf(tmp_path / "report.pdf")
    pdf = pdfium.PdfDocument(str(source))
    page = pdf[1]
    left, bottom, right, top = page.get_mediabox()
    page.set_cropbox(left, bottom, right + 144, top + 60)
    assert _page_box(page) == (left, bottom, right, top)
    pdf.save(str(tmp_path / "wide.pdf"))
    pdf.close()
    kb = tmp_path / "kb"
    kb.mkdir()
    (tmp_path / "wide.pdf").rename(kb / "wide.pdf")
    (kb / "report.pdf").write_bytes(source.read_bytes())
    chart = next(f for f in _mine(kb, "wide.pdf", tmp_path / "out").kept if f.number == 2)
    plain = next(f for f in _mine(kb, "report.pdf", tmp_path / "plain").kept if f.number == 2)
    assert chart.label == "Figure 1" and chart.bbox == plain.bbox and chart.width == plain.width


def test_a_doubtful_table_claims_its_own_caption_not_the_figures(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    fx.make_caption_race_pdf(kb / "race.pdf")
    kept = _mine(kb, "race.pdf", tmp_path / "out").kept
    assert [f.label for f in kept] == ["Figure 2"]
    figure = kept[0]
    assert figure.caption == "The service desk process, from the initial request on our own crews"
    assert figure.bbox is not None and figure.bbox[1] > 300  # the flowchart, under its caption, not the table


def test_the_page_box_follows_an_inherited_media_box(tmp_path: Path) -> None:
    """Review of #232: a page with its own crop box and the media box only on /Pages."""
    import pypdfium2 as pdfium

    from engine.figures.pdf import _page_box

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 /MediaBox [0 0 595 842] >>",
        b"<< /Type /Page /Parent 2 0 R /CropBox [0 0 595 842] >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    (tmp_path / "inherit.pdf").write_bytes(bytes(out))
    pdf = pdfium.PdfDocument(str(tmp_path / "inherit.pdf"))
    assert _page_box(pdf[0]) == (0.0, 0.0, 595.0, 842.0)
    pdf.close()


def test_a_caption_goes_on_under_a_hanging_indent_but_not_into_a_label_set_apart() -> None:
    from engine.figures.captions import parse_caption
    from engine.figures.layout import Box, TextLine
    from engine.figures.pdf import _caption_paragraph

    first = TextLine(Box(72, 500, 472, 510), "Figure 3: Customer journey across the service encounter in")
    hanging = [first, TextLine(Box(118, 512, 260, 522), "the twelve case firms.")]
    caption = parse_caption(first.text)
    assert caption is not None
    assert _caption_paragraph(hanging, 0, caption)[0].text.endswith("in the twelve case firms.")
    centred = TextLine(Box(216.7, 82.4, 394.8, 91.0), "Figure 1. Structuration in Service (Eco)Systems")
    label = [centred, TextLine(Box(212.0, 97.1, 244.7, 102.6), "Institution")]
    caption = parse_caption(centred.text)
    assert caption is not None and _caption_paragraph(label, 0, caption)[0].text == "Structuration in Service (Eco)Systems"
