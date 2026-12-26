"""Issue #384 (F1): a scanned Czech page reads right only with the Czech model, which `auto` picks
for a Czech book. Needs Tesseract with the `ces` model and a serif font with Czech letters
(skipped otherwise, e.g. in CI); the numbers on real scans are in `scripts/bench_ocr.py`."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from engine.retrieval.extract import Extractor, ExtractOptions, installed_ocr_languages, ocr_languages

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("bench_ocr", ROOT / "scripts" / "bench_ocr.py")
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)  # type: ignore[union-attr]
FONT = next((f for f in bench.FONTS if Path(f).is_file()), None)

pytestmark = pytest.mark.skipif(
    "ces" not in installed_ocr_languages() or FONT is None, reason="needs Tesseract's ces model and a serif font"
)


def test_a_scanned_czech_page_reads_with_the_books_language(tmp_path: Path) -> None:
    truth = (ROOT / "tests" / "engine" / "fixtures" / "ocr" / "services-cs.txt").read_text(encoding="utf-8")
    pdf = bench.synthetic_pdf(truth, tmp_path / "scan.pdf", FONT)
    english = Extractor(ExtractOptions(ocr=True, ocr_lang="eng")).extract(pdf, tmp_path)
    lang, _ = ocr_languages("auto", "cs")
    czech = Extractor(ExtractOptions(ocr=True, ocr_lang=lang)).extract(pdf, tmp_path)
    worse = bench.score("\n".join(b.text for b in english.blocks), truth, window=False)
    better = bench.score("\n".join(b.text for b in czech.blocks), truth, window=False)
    assert better["word_precision"] >= 0.97 and better["diacritic_words"] >= 0.95
    assert worse["diacritic_words"] < 0.5
