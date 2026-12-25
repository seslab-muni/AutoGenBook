"""Markdown -> Word (.docx) with pandoc (issue #364).

The input is the document the LaTeX/PDF export converts (`engine.pipeline.
assembly`, figures in "latex" mode), so the .docx and the PDF share their text,
numbering and citations. What pandoc makes of it in Word:

- headings are Word's Heading 1-n styles (the top level of the body is Heading 1),
  numbered as in the PDF, so Word's own table of contents works; a TOC field is
  inserted (Word asks to update it on opening; LibreOffice fills it in);
- citations and the bibliography are the static text citeproc rendered in the
  project's style (as in the PDF) - not live citation fields;
- an image alone in its paragraph is a figure with its caption (and credit);
  `Table: ...` captions a table; tables are Word tables;
- `$...$` / `$$...$$` math becomes Word equations (OMML), not pictures;
- footnotes are Word footnotes;
- the document language (`lang`) is set, so Word hyphenates and spell-checks in it;
- quotes are left exactly as written (`-smart`): pandoc's smart quotes are
  English-style and would turn Czech text's straight quotes into the wrong ones.

Styles come from pandoc's default reference document, or from a department's own
(`reference_doc`, `AUTOGENBOOK_DOCX_REFERENCE`): its Normal, Heading n, Title,
Caption, Table and Footnote styles are used as they are.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from engine.assemble.latex import pandoc_available, pandoc_env

# The LaTeX export's reader, without raw TeX and without smart punctuation.
READER = (
    "markdown+tex_math_dollars+tex_math_single_backslash+pipe_tables+grid_tables+implicit_figures"
    "+link_attributes-auto_identifiers-yaml_metadata_block-raw_tex-raw_attribute-smart"
)
TOC_TITLES = {"cs": "Obsah", "sk": "Obsah", "de": "Inhalt", "pl": "Spis treści"}


class DocxError(RuntimeError):
    pass


def markdown_to_docx(
    markdown_body: str,
    out_docx: Path,
    *,
    title: str,
    author: str,
    language: str,
    resource_dir: Path,
    toc: bool = True,
    reference_doc: Path | None = None,
) -> Path:
    """Write the assembled Markdown body (top-level headings at `##`) as `out_docx`;
    images resolve against `resource_dir`."""
    if not pandoc_available():
        raise DocxError("pandoc is required for Word export (install pandoc)")
    args = [
        "pandoc",
        f"--from={READER}",
        "--to=docx",
        "--shift-heading-level-by=-1",
        # Numbered like the PDF (chapter 2, section 2.2.2), so "Obrázek 2.1" points somewhere; the
        # reference list's heading is `{.unnumbered}`.
        "--number-sections",
        "--wrap=none",
        f"--resource-path={resource_dir}",
        "-M", f"title={title}",
        "-M", f"lang={language}",
        "-o", str(out_docx),
    ]
    if author:
        args += ["-M", f"author={author}"]
    if toc:
        args += ["--toc", "-M", f"toc-title={TOC_TITLES.get(language, 'Contents')}"]
    if reference_doc is not None:
        args.append(f"--reference-doc={reference_doc}")
    out_docx.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            args, input=markdown_body, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=600, check=False, env=pandoc_env(), cwd=resource_dir,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DocxError(f"pandoc could not run: {exc}") from exc
    if proc.returncode != 0 or not out_docx.is_file():
        raise DocxError(f"pandoc failed: {(proc.stderr or proc.stdout).strip()[:1000]}")
    return out_docx

