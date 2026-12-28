"""Assembly stage shared by the document types: Markdown, audit, LaTeX, PDF."""

from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any, Callable, Mapping

from engine.assemble.audit import AuditReport, Finding, audit_sections
from engine.assemble.citations import CitationIndex, Numbering, Reference, bibliography_lines, cited_keys, resolve_numeric
from engine.assemble.citeproc import CiteprocError, render_document
from engine.assemble.figures import FIGURES_DIR, FigureRenderer, captioned_warning
from engine.assemble.docx import DocxError, markdown_to_docx
from engine.assemble.latex import LatexError, compile_pdf, markdown_to_latex, pandoc_available, pandoc_env
from engine.assemble.markdown import AssembledDocument, assemble_document, markdown_for_humans
from engine.assemble.records import SourceItems
from engine.assemble.styles import CitationStyle
from engine.bibliography.sidecar import refresh_records
from engine.figures.kb import KB_FIGURES, RunFigures
from engine.graph.doc_graph import DocGraph
from engine.pipeline.context import RunContext
from engine.util.fs import atomic_write_text, read_json, safe_filename

Resolver = Callable[[str, Numbering, str], str]
Bibliography = Callable[[Numbering, str], list[str]]


@dataclass
class AssemblyStyle:
    """How a document type renders citations and LaTeX. The defaults:
    numbered references `[n]` (one per cited key unless `group` merges them),
    a bibliography section, the `book.latex` template with chapters."""

    template: str = "book.latex"
    top_level: str = "chapter"
    documentclass: str | None = None
    group: Callable[[CitationIndex], Callable[[str], str]] | None = None
    md_resolve: Resolver = resolve_numeric
    md_bibliography: Bibliography | None = bibliography_lines
    tex_resolve: Resolver | None = None  # None: same body as the Markdown
    tex_bibliography: Bibliography | None = bibliography_lines
    front_matter: list[str] = field(default_factory=list)
    tex_front_matter: list[str] | None = None  # None: same as front_matter
    # After the reference list in every output (Markdown, LaTeX/PDF, Word): the statement of AI use.
    end_matter: list[str] = field(default_factory=list)
    # Chapter digests (`engine/digest.py`) by chapter key: each chapter closes with its summary and
    # key terms, the glossary precedes the reference list; None: neither.
    digests: Mapping[str, Mapping[str, Any]] | None = None
    # Figure id -> its text alternative (`engine.figures.alt`): printed as the picture's alt text.
    figure_alts: Mapping[str, str] = field(default_factory=dict)
    latex_vars: dict[str, str] = field(default_factory=dict)
    abstract: str | None = None
    toc: bool = True
    check_numeric_claims: bool = False
    pandoc_args: list[str] = field(default_factory=list)
    # A CSL citation style: citations and the reference list are rendered by
    # citeproc (`engine/assemble/citeproc.py`) instead of md_resolve/md_bibliography,
    # which stay the fallback when pandoc is not installed.
    citation_style: CitationStyle | None = None


@dataclass
class AssemblyOutcome:
    outputs: list[Path] = field(default_factory=list)
    audit: AuditReport | None = None
    audit_blocked: bool = False
    pdf_failed: str | None = None
    export_failed: str | None = None  # a requested non-PDF export (e.g. PPTX) failed
    document: AssembledDocument | None = None


def load_citation_index(ctx: RunContext, extra: list[Reference] | None = None) -> CitationIndex:
    index = CitationIndex.from_kb_sources(read_json(ctx.paths.kb_sources))
    for ref in extra or []:
        # Web references known to this run carry more detail than their
        # kb_sources.json entry: they replace it.
        index.by_key[ref.key] = ref
        if ref.rid:
            index.rid_to_key[ref.rid] = ref.key
    return index


def write_csl_references(out_dir: Path, items: list[dict]) -> list[Path]:
    """`references.csl.json` (the cited items) and `refs.bib` converted from it
    by pandoc; returns the files written (no `refs.bib` if pandoc fails)."""
    csl_path = out_dir / "references.csl.json"
    bib_path = out_dir / "refs.bib"
    atomic_write_text(csl_path, json.dumps(items, ensure_ascii=False, indent=1) + "\n")
    try:
        proc = subprocess.run(["pandoc", "-f", "csljson", "-t", "biblatex", str(csl_path)],
                              capture_output=True, text=True, timeout=120, check=False, env=pandoc_env())
    except (OSError, subprocess.TimeoutExpired):
        proc = None
    if proc is None or proc.returncode != 0:
        bib_path.unlink(missing_ok=True)
        return [csl_path]
    atomic_write_text(bib_path, proc.stdout)
    return [csl_path, bib_path]


def _clear_figures(out_dir: Path) -> None:
    """Figures of an earlier assembly that the text no longer places must not
    linger in `out/figures/` (every file in `out/` is uploaded)."""
    import shutil

    shutil.rmtree(out_dir / FIGURES_DIR, ignore_errors=True)


def _markdown_bundle(md_path: Path, figures: list[Path]) -> Path:
    """`<name>.zip`: the Markdown document with its `figures/` folder, the
    one download that shows the pictures."""
    import zipfile

    bundle = md_path.with_suffix(".zip")
    tmp = bundle.with_name(f".{bundle.name}.tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(md_path, md_path.name)
        for path in figures:
            archive.write(path, f"{FIGURES_DIR}/{path.name}")
    tmp.replace(bundle)
    return bundle


def _duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {sec}s"
    if minutes:
        return f"{minutes}m {sec}s"
    return f"{sec}s"


async def _write_docx(
    ctx: RunContext, tex_doc: AssembledDocument, *, stem: str, title: str, author: str, language: str,
    style: AssemblyStyle,
    audit_blocked: bool,
) -> tuple[Path | None, str | None]:
    """The Word export (issue #364): the document the PDF is built from, through pandoc.
    Returns the file, or why there is none - the run then fails (an explicitly requested
    export), but the Markdown (and the PDF) still come out. Like the PDF, it is not built
    when the strict audit found errors (the run fails with the audit's code instead)."""
    cfg = ctx.config
    out = cfg.out_dir / f"{stem}.docx"
    out.unlink(missing_ok=True)  # never serve a .docx from an earlier assembly
    if audit_blocked:
        ctx.sink.emit("docx", "Word document not built: the strict audit found errors (see audit_report.json)", level="warning")
        return None, None
    if tex_doc.legacy_tex:
        message = "Word export skipped: the document holds LaTeX sections"
        ctx.sink.emit("docx", message, level="warning")
        return None, message
    t0 = time.perf_counter()
    try:
        await asyncio.to_thread(
            markdown_to_docx, tex_doc.body_markdown, out, title=title, author=author, language=language,
            resource_dir=cfg.out_dir, toc=style.toc, reference_doc=cfg.docx_reference, abstract=style.abstract,
        )
    except DocxError as exc:
        ctx.sink.emit("docx", f"Word export failed: {exc}", level="warning")
        return None, f"Word export failed: {exc}"
    ctx.sink.emit("docx", f"Word document written: {out.name} in {_duration(time.perf_counter() - t0)}")
    return out, None


async def assemble_outputs(
    ctx: RunContext,
    graph: DocGraph,
    *,
    language: str,
    author: str,
    extra_refs: list[Reference] | None = None,
    style: AssemblyStyle | None = None,
    records: Mapping[str, Mapping[str, Any]] | None = None,
) -> AssemblyOutcome:
    """`records`: record entries (`{"csl", "bib_status"}`) by KB source id
    for sources without a staged record (`kb_sources.json` wins where both
    exist)."""
    cfg = ctx.config
    sink = ctx.sink
    style = style or AssemblyStyle()
    outcome = AssemblyOutcome()
    run_figures = RunFigures.load(cfg.out_dir) if (cfg.out_dir / KB_FIGURES).is_file() else None
    index = load_citation_index(ctx, extra_refs)
    # The sources figure credits cite are in kb_sources.json only after
    # `kb.figures` ran; a run that rebuilt the KB without it still resolves them.
    for sid, path in (run_figures.credited_sources().items() if run_figures is not None else []):
        if sid not in index.sources:
            index.add_source(sid, path)

    def numbering() -> Numbering:
        return Numbering(index, style.group(index) if style.group else None)

    def figure_renderer(mode: str) -> FigureRenderer | None:
        if run_figures is None:
            return None
        return FigureRenderer(run_figures, language, mode=mode, per_chapter=style.top_level == "chapter", alts=style.figure_alts)  # type: ignore[arg-type]

    # Records as the sidecars hold them now: one confirmed since the KB was built applies to an export.
    kb_data = refresh_records(read_json(ctx.paths.kb_sources))
    items = SourceItems.from_kb_sources(index, kb_data, date.today(), fallback=records)
    citeproc = None
    if style.citation_style is not None:
        if pandoc_available():
            citeproc = partial(render_document, index=index, item_for=items, style=style.citation_style, language=language)
        else:
            sink.emit("markdown", f"pandoc is not installed: citation style '{style.citation_style.id}' not applied, references numbered instead", level="warning")

    def assemble(mode: str, **overrides: Any) -> tuple[AssembledDocument, FigureRenderer | None]:
        """The document with figures in `mode`; a fresh figure renderer per attempt (it records what it printed)."""
        nonlocal citeproc
        kwargs: dict[str, Any] = dict(
            index=index, language=language, author=author, front_matter=style.front_matter,
            end_matter=style.end_matter, numbering=numbering(), digests=style.digests,
            resolve=style.md_resolve, bibliography=style.md_bibliography,
        )
        kwargs.update(overrides)
        if citeproc is not None:
            figures = figure_renderer(mode)
            try:
                return assemble_document(graph, cfg.out_dir, citeproc=citeproc, figures=figures, **kwargs), figures
            except CiteprocError as exc:
                sink.emit("markdown", f"Citation style '{style.citation_style.id}' could not be applied ({exc}); references numbered instead", level="warning")  # type: ignore[union-attr]
                citeproc = None
                kwargs["numbering"] = numbering()
        figures = figure_renderer(mode)
        return assemble_document(graph, cfg.out_dir, figures=figures, **kwargs), figures

    t0 = time.perf_counter()
    doc, md_figures = assemble("markdown")
    placed_figures: list[Path] = []
    if md_figures is not None:
        _clear_figures(cfg.out_dir)
        placed_figures = md_figures.copy_assets(cfg.out_dir)
        for key, figure_id in md_figures.missing:
            sink.emit("markdown", f"Section '{graph.title(key)}' ({key}) places figure {figure_id}, which no source has; left out", level="warning", node_key=key)
        # Issue #480: the pictures whose caption stands in for a text alternative nobody confirmed.
        if md_figures.captioned:
            sink.emit("markdown", captioned_warning(md_figures.captioned), level="warning")
    outcome.document = doc
    for key in doc.missing:
        sink.emit("markdown", f"Section '{graph.title(key)}' ({key}) has no content; left empty in the document", level="warning", node_key=key)
    stem = safe_filename(doc.title)
    if cfg.md_output:
        md_path = cfg.out_dir / f"{stem}.md"
        atomic_write_text(md_path, markdown_for_humans(doc))
        outcome.outputs.append(md_path)
        if placed_figures:
            outcome.outputs.append(_markdown_bundle(md_path, placed_figures))
        else:
            md_path.with_suffix(".zip").unlink(missing_ok=True)  # a bundle from an earlier assembly
        sink.emit("markdown", f"Markdown document written: {md_path.name} ({len(doc.sections)} sections, {doc.reference_count} references) in {_duration(time.perf_counter() - t0)}")
    if doc.citations is None:
        # The fallback numbering never asks for items: look the cited sources up for the warning and the audit.
        for _key, body in doc.sections:
            for cite in cited_keys(body, index):
                items(cite)
    if items.invalid:
        sink.emit("references", f"Unreadable bibliographic record ignored for: {', '.join(sorted(items.invalid.values()))}", level="warning")
    bad_locators: dict[str, str] = {}
    for _key, body in doc.sections:
        bad_locators.update(index.locator_problems(body))
    if bad_locators:
        wrong = ", ".join(sorted(set(bad_locators.values())))
        sink.emit("references", f"{len(bad_locators)} citation(s) name a page or slide their source does not have and cite the source without it: {wrong}", level="warning")
    if items.without_record:
        names = ", ".join(sorted(items.without_record.values()))
        sink.emit("references", f"{len(items.without_record)} cited source(s) have no bibliographic record and are listed by file name: {names}", level="warning")
    if items.unconfirmed:
        names = ", ".join(sorted(items.unconfirmed.values()))
        sink.emit("references", f"{len(items.unconfirmed)} cited source(s) have a suggested bibliographic record nobody confirmed and are listed by file name until it is: {names}", level="warning")
    if doc.citations is not None and doc.citations.bibliography:
        outcome.outputs += await asyncio.to_thread(write_csl_references, cfg.out_dir, doc.citations.items)
    else:  # never serve a reference list from an earlier assembly
        for name in ("references.csl.json", "refs.bib"):
            (cfg.out_dir / name).unlink(missing_ok=True)

    if cfg.audit_enabled:
        report = audit_sections(
            doc.sections, index=index, out_dir=cfg.out_dir, mode=cfg.audit_mode, missing=doc.missing,
            check_numeric_claims=style.check_numeric_claims, figures=run_figures,
        )
        severity = "error" if cfg.audit_mode == "strict" else "warning"
        report.findings += [
            Finding(severity, "SOURCE_WITHOUT_RECORD", f"Cited source '{name}' has no bibliographic record")
            for name in sorted(items.without_record.values())
        ]
        report.findings += [
            Finding(severity, "CITE_LOCATOR_OUT_OF_RANGE", f"Citation [{key}] names {problem}; cited without it")
            for key, problem in sorted(bad_locators.items())
        ]
        report.findings += [
            Finding(severity, "SOURCE_RECORD_UNCONFIRMED", f"Cited source '{name}' has a suggested bibliographic record nobody confirmed")
            for name in sorted(items.unconfirmed.values())
        ]
        report.dump(cfg.out_dir / "audit_report.json")
        outcome.audit = report
        counts = report.counts_by_severity
        sink.emit("info", f"Audit ({cfg.audit_mode}): {counts['error']} error(s), {counts['warning']} warning(s); see audit_report.json")
        if cfg.audit_mode == "strict" and report.errors:
            outcome.audit_blocked = True

    if not cfg.docx_output:  # never serve a .docx from an earlier assembly (all of out/ is uploaded)
        (cfg.out_dir / f"{stem}.docx").unlink(missing_ok=True)
    if not (cfg.tex_output or cfg.pdf_output or cfg.docx_output):
        return outcome
    tex_doc = doc
    if (
        (citeproc is None and (style.tex_resolve is not None or style.tex_bibliography is not style.md_bibliography))
        or style.tex_front_matter is not None or run_figures is not None
    ):
        tex_doc, _tex_figures = assemble(
            "latex",
            front_matter=style.front_matter if style.tex_front_matter is None else style.tex_front_matter,
            resolve=style.tex_resolve or style.md_resolve, bibliography=style.tex_bibliography,
        )
    if cfg.docx_output:
        docx, failure = await _write_docx(
            ctx, tex_doc, stem=stem, title=doc.title, author=author, language=language, style=style,
            audit_blocked=outcome.audit_blocked,
        )
        if docx is not None:
            outcome.outputs.append(docx)
        elif failure:
            outcome.export_failed = failure
    if not (cfg.tex_output or cfg.pdf_output):
        return outcome
    t0 = time.perf_counter()
    tex_dir = cfg.out_dir if cfg.tex_output else Path(tempfile.mkdtemp(prefix="engine_tex_"))
    tex_path = tex_dir / f"{stem}.tex"
    try:
        await asyncio.to_thread(
            markdown_to_latex,
            tex_doc.body_markdown,
            tex_path,
            title=doc.title,
            author=author,
            language=language,
            template=style.template,
            top_level=style.top_level,
            documentclass=style.documentclass,
            raw_tex=doc.legacy_tex,  # generated Markdown never passes raw TeX through
            graphics_path=cfg.out_dir,
            abstract=style.abstract,
            toc=style.toc,
            extra_args=[arg for name, value in style.latex_vars.items() for arg in ("-V", f"{name}={value}")] + list(style.pandoc_args),
        )
    except LatexError as exc:
        outcome.pdf_failed = str(exc)
        sink.emit("latex", f"LaTeX export failed: {exc}", level="warning")
        return outcome
    if cfg.tex_output:
        outcome.outputs.append(tex_path)
        sink.emit("latex", f"LaTeX written: {tex_path.name} in {_duration(time.perf_counter() - t0)}")
    if not cfg.pdf_output:
        return outcome
    if outcome.audit_blocked:
        sink.emit("pdf", "PDF not built: the strict audit found errors (see audit_report.json)", level="warning")
        return outcome
    t0 = time.perf_counter()
    pdf_path = cfg.out_dir / f"{stem}.pdf"
    try:
        result = await asyncio.to_thread(compile_pdf, tex_path, pdf_path, log_dir=ctx.paths.logs)
    except LatexError as exc:
        outcome.pdf_failed = str(exc)
        sink.emit("pdf", f"PDF export failed: {exc}", level="warning")
        return outcome
    if result.ok:
        outcome.outputs.append(pdf_path)
        sink.emit("pdf", f"PDF written: {pdf_path.name} in {_duration(time.perf_counter() - t0)}")
        if result.errors:
            sink.emit("pdf", f"LuaLaTeX reported {len(result.errors)} problem(s); first: {result.errors[0]}", level="warning")
    else:
        outcome.pdf_failed = "; ".join(result.errors[:3])
        sink.emit("pdf", f"PDF compilation failed: {outcome.pdf_failed}", level="warning")
    return outcome
