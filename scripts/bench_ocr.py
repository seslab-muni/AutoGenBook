#!/usr/bin/env python3
"""What source processing makes of a scanned PDF (issue #384, F1): the engine's own extractor
(`engine.retrieval.extract`) with OCR off, with English only (the deployment's setting until
#384), and with the book's language (`auto`: Czech is `ces+eng`), against the text the pages hold.

    # A scan with exact ground truth, rendered from a fixture (300 dpi, skew, blur, speckle, JPEG):
    python scripts/bench_ocr.py --synthetic tests/engine/fixtures/ocr/services-cs.txt
    # A real scan, against a transcription of the work it belongs to (aligned on the best span):
    python scripts/bench_ocr.py scan.pdf --truth transcription.txt --window

Measured on 2026-12-26 (Tesseract 5.5, tessdata_fast models):
- Real scans, public domain, from Wikimedia Commons, against cs.wikisource transcriptions:
  "ČAPEK, Karel - Válka s Mloky.djvu" pages 9-14 (1920 px); "Karel Čapek - Devatero pohádek a ještě
  jedna jako přívažek.pdf" pages 20-23 (960 px).
- Synthetic: the fixtures above, Czech and English.
Word precision (share of the OCR's words that are right) with the English model: 0.57 and 0.49 on
the real Czech scans, 0.52 on the synthetic one, and 5 % / 0 % / 8 % of the words with a háček or
čárka recognised. With the Czech model: 0.98, 0.96 and 1.00, and 97 % of those words. English text
read with `ces+eng` loses about 1 % ("quality" read as "guality"), hence the book's language, not
Czech everywhere.

Needs Tesseract with the models (`TESSDATA_PREFIX` may point at a directory of them) and, for
`--synthetic`, a serif TrueType font with Czech letters (`--font`). Run locally, never in CI.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import tempfile
import textwrap
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.retrieval.extract import Extractor, ExtractOptions  # noqa: E402

CZECH = set("áčďéěíňóřšťúůýžÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ")
FONTS = ("/usr/share/fonts/liberation/LiberationSerif-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
         "/usr/share/fonts/TTF/DejaVuSerif.ttf")


def words(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFC", text).lower())


def score(ocr: str, truth: str, *, window: bool) -> dict[str, float]:
    found, expected = words(ocr), words(truth)
    if window:  # the pages are part of a longer transcription: compare with the span they match
        blocks = [b for b in SequenceMatcher(None, expected, found, autojunk=False).get_matching_blocks() if b.size]
        if blocks:
            expected = expected[max(0, blocks[0].a - 5) : blocks[-1].a + blocks[-1].size + 5]
    matched = sum(b.size for b in SequenceMatcher(None, expected, found, autojunk=False).get_matching_blocks())
    marked = {w for w in expected if set(w) & CZECH}
    return {
        "word_precision": round(matched / max(1, len(found)), 3),
        "word_recall": round(matched / max(1, len(expected)), 3),
        "diacritic_words": round(len(marked & set(found)) / max(1, len(marked)), 3),
    }


def synthetic_pdf(text: str, out: Path, font_path: str) -> Path:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    random.seed(7)
    font = ImageFont.truetype(font_path, 46)
    lines: list[str] = []
    for paragraph in text.split("\n\n"):
        lines += textwrap.wrap(paragraph, 72) + [""]
    pages = []
    for start in range(0, len(lines), 58):
        img = Image.new("L", (2480, 3508), 245)
        draw = ImageDraw.Draw(img)
        for row, line in enumerate(lines[start : start + 58]):
            draw.text((260, 250 + row * 54), line, font=font, fill=25)
        img = img.rotate(random.uniform(-0.9, 0.9), fillcolor=245, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(0.6))
        pixels = img.load()
        for _ in range(60000):
            pixels[random.randrange(img.width), random.randrange(img.height)] = random.choice((40, 200))
        page = out.with_suffix(f".p{len(pages)}.jpg")
        img.convert("RGB").save(page, quality=55)
        pages.append(Image.open(page))
    pages[0].save(out, save_all=True, append_images=pages[1:], resolution=300)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pdf", nargs="?", type=Path)
    parser.add_argument("--truth", type=Path, help="the text the pages hold (or a transcription with --window)")
    parser.add_argument("--window", action="store_true", help="the truth is longer than the pages: align on the best span")
    parser.add_argument("--synthetic", type=Path, help="render this text as a scan and use it as the truth")
    parser.add_argument("--font", default=next((f for f in FONTS if Path(f).is_file()), None))
    parser.add_argument("--languages", default="eng,ces+eng,eng+ces")
    args = parser.parse_args()
    if args.synthetic:
        truth = args.synthetic.read_text(encoding="utf-8")
        pdf = synthetic_pdf(truth, Path(tempfile.mkdtemp()) / "scan.pdf", args.font)
    else:
        if not (args.pdf and args.truth):
            parser.error("a PDF and --truth, or --synthetic")
        pdf, truth = args.pdf, args.truth.read_text(encoding="utf-8")
    results = {}
    for lang in ["off", *args.languages.split(",")]:
        started = time.monotonic()
        doc = Extractor(ExtractOptions(ocr=lang != "off", ocr_lang=lang if lang != "off" else "eng")).extract(pdf, pdf.parent)
        text = "\n".join(block.text for block in doc.blocks)
        results[lang] = {**score(text, truth, window=args.window), "seconds": round(time.monotonic() - started, 1),
                         "warnings": doc.warnings[:2]}
    print(json.dumps(results, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
