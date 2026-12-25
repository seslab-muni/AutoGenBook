"""Word export (issue #364): what pandoc makes of the assembled document in Word."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from helpers import requires_pandoc

from engine.assemble.docx import markdown_to_docx

BODY = """\
## Úvod do služeb

Služba vzniká společně s občanem (Novák 2020, s. 12). Viz „obrázek“ níže (obr. 1.1) a vzorec $E = mc^2$.

$$\\sum_{i=1}^{n} x_i$$

![Obr. 1.1: Mapa cesty občana (zdroj: Novák 2020)](figures/map.png){width=60%}

| Ukazatel | Hodnota |
|---|---|
| Spokojenost | 4,2 |

Table: Tab. 1.1: Ukazatele kvality (zdroj: Novák 2020)

Poznámka pod čarou.[^1]

[^1]: Text poznámky.

### Podkapitola

Text.

## Použitá literatura {.unnumbered}

NOVÁK, Jan. *Služby*. Brno: MU, 2020.
"""

# A 1x1 PNG.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4590000000049454e44ae426082"
)


@requires_pandoc
def test_headings_equations_tables_figures_footnotes_language_and_quotes(tmp_path: Path) -> None:
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "map.png").write_bytes(PNG)
    out = markdown_to_docx(
        BODY, tmp_path / "book.docx", title="Kniha", author="Alice", language="cs", resource_dir=tmp_path
    )
    with zipfile.ZipFile(out) as docx:
        document = docx.read("word/document.xml").decode("utf-8")
        names = docx.namelist()
        footnotes = docx.read("word/footnotes.xml").decode("utf-8")
        styles = docx.read("word/styles.xml").decode("utf-8")
    # Real Word headings, top level of the body = Heading 1, and a TOC field titled in Czech.
    assert re.search(r'w:pStyle w:val="Heading1" ?/>.*?Úvod do služeb', document)
    assert re.search(r'w:pStyle w:val="Heading2" ?/>.*?Podkapitola', document)
    assert "TOC \\o" in document and "Obsah" in document
    # Numbered like the PDF; the reference list is not.
    text = re.sub(r"<[^>]+>", " ", document)
    assert re.search(r"1\s+Úvod do služeb", text) and re.search(r"1\.1\s+Podkapitola", text)
    assert not re.search(r"\d\s+Použitá literatura", text)
    # Equations as Word math, not pictures or raw TeX.
    assert document.count("<m:oMath") >= 2 and "\\sum" not in document
    # A Word table with its caption, the figure embedded with its caption and credit.
    assert "<w:tbl>" in document and "Tab. 1.1: Ukazatele kvality" in document
    assert any(name.startswith("word/media/") for name in names)
    assert "Obr. 1.1: Mapa cesty občana (zdroj: Novák 2020)" in document
    # The citation and the bibliography as written (static text), the figure reference kept.
    assert "(Novák 2020, s. 12)" in document and "(obr. 1.1)" in document
    # A Word footnote; Czech quotes untouched; the document language is Czech.
    assert "Text poznámky." in footnotes
    assert "„obrázek“" in document
    assert 'w:lang w:val="cs"' in styles or 'w:val="cs"' in document


@requires_pandoc
def test_a_reference_document_supplies_the_styles(tmp_path: Path) -> None:
    import subprocess

    reference = tmp_path / "reference.docx"
    reference.write_bytes(subprocess.run(
        ["pandoc", "--print-default-data-file", "reference.docx"], capture_output=True, check=True
    ).stdout)
    with zipfile.ZipFile(reference) as ref:
        styles = ref.read("word/styles.xml").decode("utf-8").replace("Heading 1", "Department Heading")
        files = {name: ref.read(name) for name in ref.namelist()}
    files["word/styles.xml"] = styles.encode("utf-8")
    with zipfile.ZipFile(reference, "w") as ref:
        for name, data in files.items():
            ref.writestr(name, data)
    out = markdown_to_docx(
        "## Chapter\n\nText.\n", tmp_path / "book.docx", title="Book", author="", language="en",
        resource_dir=tmp_path, reference_doc=reference,
    )
    with zipfile.ZipFile(out) as docx:
        assert "Department Heading" in docx.read("word/styles.xml").decode("utf-8")
