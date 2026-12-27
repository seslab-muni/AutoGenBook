"""Book pipeline (#153): task DAG, parallel drafting, glossary, one
review/revise round, length control, consistency pass, resume rules.

Run kinds (contract 3.5) fall out of one rule - rebuild the DAG, mark every
task whose output exists as done, run the rest:
- full run: no usable graph -> structure (outline from TXT or JSON, then
  subdivision) -> generation -> assembly;
- retry: `--resume` with a matching graph -> leaves whose section file exists
  are skipped, interrupted chains resume after their last finished stage;
- regenerate one node: same, the API deleted exactly that section file and
  cleared its `content_file_path` (a `Writing instructions:` trailer in its
  summary is part of the writer's brief);
- export: every leaf exists -> nothing is generated, only assembly.
"""

from __future__ import annotations

import asyncio
import dataclasses
import math
import re
import time
from functools import partial
from pathlib import Path
from collections.abc import Callable
from typing import Any, Mapping

from engine.agents.base import Agent
from engine.agents.models import (
    SERIOUS,
    BookMetadata,
    CitationRewrite,
    QuoteSelection,
    RewriteKind,
    BookOutline,
    ChapterPlan,
    ConsistencyReport,
    FigureCaptions,
    Glossary,
    LengthAdjustment,
    ReviewIssue,
    SectionDraft,
    SectionReview,
    SectionRevision,
    SectionVerification,
    TargetedRevision,
    SubdivisionPlan,
)
from engine.assemble.citations import CitationIndex, Reference, cited_keys, document_group, resolve_numeric
from engine.assemble.markdown import read_section, section_path, strip_writing_instructions
from engine.polish.copyedit import PolishOutcome, copyedit
from engine.errors import EXIT_AUDIT, EXIT_FAILURE, EngineError, OutputLimitError, SchemaError, WhitespaceRunError
from engine.figures.describe import FigureDescriber
from engine.figures.kb import collect_figures, refresh_figures
from engine.figures.markers import (
    PLACEMENT_RE, check_figures, clean_caption, place_after_references, placed_ids, placements, references,
    referring_paragraph,
)
from engine.figures.mine import MineOptions
from engine.figures.select import FigureSelector, Offer, describe_offers, figure_ceiling, figure_limit, figures_for_pages
from engine.graph.doc_graph import DocGraph
from engine.retrieval.extract import scan_extractor
from engine.retrieval.ids import parse_kb_key
from engine.retrieval.kb import KnowledgeBase, add_unindexed_files
from engine.graph.keys import ROOT, child_key
from engine.assemble.styles import get_style
from engine.llm.retry import status_of
from engine.pipeline.assembly import AssemblyStyle, assemble_outputs
from engine.pipeline.context import RunContext
from engine.pipeline.records import cited_sources_without_record, resolve_records, resolver_factory
from engine.pipeline.passes import LeafText, run_pass
from engine.pipeline.targeted import legend, mask_section, numbered, plan_operations
from engine.polish.protect import MaskError
from engine.pipeline.plan import (
    PRIORITY,
    STAGES,
    GenerationPlan,
    LeafStatus,
    TaskSpec,
    plan_generation,
    plan_kb,
    plan_structure,
    plan_subdivision_resume,
)
from engine.pipeline.resume import decide_resume
from engine.pipeline.rounds import RoundLog, made_worse, repair_entries, round_record
from engine.pipeline.scheduler import Scheduler, Task
from engine.pipeline.state import SectionMeta, VersionLog, WorkStore, fingerprint
from engine.pipeline.support import (
    UNSUPPORTED_CITATION, Checked, Excerpts, SupportCheck, citation_records, reconcile_support, recorded_excerpts, replace_support_issues,
    with_support_issues,
)
from engine.pipeline.repair import Candidate, Repair, repair_findings
from engine.pipeline.quotes import check_quotes, format_quotes
from engine.prompts import load_prompt, render
from engine.pipeline.text import (
    LENGTH_TOLERANCE,
    clean_body,
    dumps,
    effective_lines,
    equation_guidance,
    glossary_text,
    heading_rule,
    invalid_citations,
    lines_to_words,
    no_fix_needed,
    outline_text,
    removed_sentences,
    strip_citations,
    strip_new_invalid_citations,
    target_lines,
    word_count,
)
from engine.outline.sources import draft_from_graph, sources_map
from engine.retrieval.dense import VectorCache
from engine.retrieval.scope import make_source_filter, resolve_kb_sources
from engine.retrieval.service import RetrievalService
from engine.runner import PipelineOutcome
from engine.spec.book_txt import BookSpec, parse_book_txt
from engine.spec.language import detect_language, english_variant, language_name, normalize_language
from engine.spec.models import graph_from_structure, normalize_structure
from engine.assemble.ai_statement import AiUse, statement_markdown
from engine.figures.alt import ALT_FILE, draft_alt_text, load_alts, printed_alts, save_alts
from engine.figures.kb import KB_FIGURES, RunFigures
from engine.digest import DIGESTS_FILE, Chapter, Section, defined_terms, draft_digest, load_digests, occurs_in, save_digests
from engine.util.anchors import resolve_quote
from engine.util.fs import atomic_write_bytes, atomic_write_json, atomic_write_text, read_json, sha256_file

OUTLINE = Agent("book/outline", BookOutline, "book.outline", text_fields=("title", "summary"))
METADATA = Agent("book/metadata", BookMetadata, "book.metadata", text_fields=("title", "summary"))
SUBDIVIDE = Agent("book/subdivide", SubdivisionPlan, "book.subdivide", text_fields=("title", "summary"))
PLAN = Agent("book/plan", ChapterPlan, "book.plan", text_fields=("title", "summary"))
GLOSSARY = Agent("book/glossary", Glossary, "book.glossary", text_fields=("definition", "note"))
WRITER = Agent("book/writer", SectionDraft, "book.writer", text_fields=("body_markdown",))
# A5 (`write_from_quotes`): the quotes a section is written from, and the writer that writes from them.
QUOTES = Agent("book/quotes", QuoteSelection, "book.quotes", temperature=0.0)
QUOTE_WRITER = Agent("book/writer_quotes", SectionDraft, "book.writer", text_fields=("body_markdown",))
REVIEWER = Agent("book/reviewer", SectionReview, "book.reviewer", temperature=0.1)
VERIFIER = Agent("book/verifier", SectionVerification, "book.verifier", temperature=0.1)
REVISER = Agent("book/reviser", SectionRevision, "book.reviser", text_fields=("body_markdown",))
# A2b: one sentence rewritten to what its cited excerpt states (engine.pipeline.repair).
CITATION_REWRITE = Agent("book/citation_rewrite", CitationRewrite, "book.citation_repair", temperature=0.2, text_fields=("sentence",))
REWRITE_FAITHFUL = Agent("book/rewrite_faithful", RewriteKind, "book.citation_repair", temperature=0.0)
TARGETED_REVISER = Agent("book/reviser_targeted", TargetedRevision, "book.reviser", text_fields=("text",))
LENGTH = Agent("book/length", LengthAdjustment, "book.length", text_fields=("body_markdown",))
CONSISTENCY = Agent("book/consistency", ConsistencyReport, "book.consistency", temperature=0.1)
FIGURE_CAPTIONS = Agent("book/figure_captions", FigureCaptions, "book.figure_captions", role="mini", text_fields=("caption",))

MAX_REVISION_ROUNDS = 2
# Issue #372: said with every consistency patch, so a replaced term is inflected, not pasted in.
INFLECT_REPLACED_TERMS = (
    "Where a term is replaced, put the new term in the form its sentence needs (case, number, gender, "
    "as the language inflects it) and adjust the words that agree with it; never paste the new term in "
    "its dictionary form where the sentence needs another."
)
# A targeted revision whose operations would restructure (rewrite, delete, move,
# insert) more than this share of a section's paragraphs is redone as one
# whole-text rewrite (issue #249): measured on the Czech benchmark book, the
# judge found the targeted result's structure as good as a full rewrite's
# up to about a third of the paragraphs (4:3) and worse above (4:19).
FULL_REWRITE_SHARE = 0.35
FIGURE_DESCRIBE_TIMEOUT_S = 90.0
FIGURE_DESCRIBE_BUDGET_S = 300.0
MAX_LENGTH_PASSES = 2


def _duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {sec}s"
    return f"{minutes}m {sec}s" if minutes else f"{sec}s"


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


# A number shaped like a node key (`3-2-1`, `3–2–1`, `3.2.1`), optionally in brackets.
_NODE_REF_RE = re.compile(r"(?P<open>\[)?(?<![\w.–-])(?P<key>\d+(?:[-–.]\d+)+)(?![\w–-]|\.\d)(?P<close>\])?")
# Words that make the number after them a section reference, also further along a list
# ("Sections 1-1 and 1-2").
_SECTION_WORD_RE = re.compile(
    r"(?i)(?:section|sekc|oddíl|kapitol|chapter|§)\w*\s*"
    r"(?:\[?\d+(?:[-–.]\d+)*\]?\s*(?:,|and|or|a|nebo|&)\s*)*$"
)


# The writer's plan: its whole answer, thinking included (issue #475).
PLAN_MAX_TOKENS = 8000


class BookRun:
    doc_type = "book"
    # Whether section writers are offered figures (the writer prompt has the
    # figure block). Off for document types with their own writer prompts.
    supports_figures = True
    # Whole-document passes whose failure is reported but neither blocks
    # dependents nor fails the run (drafts proceed without a glossary, a book
    # whose consistency pass failed is still complete; figures too: the book
    # is then written without figures). Per-section passes after the draft
    # never fail at all (`task_late_stage`).
    optional_kinds: frozenset[str] = frozenset({"glossary", "consistency", "kb.figures", "digest"})
    agents = {
        "outline": OUTLINE, "metadata": METADATA, "subdivide": SUBDIVIDE, "plan": PLAN, "glossary": GLOSSARY, "writer": WRITER, "quotes": QUOTES, "writer_quotes": QUOTE_WRITER,
        "reviewer": REVIEWER, "verifier": VERIFIER, "reviser": REVISER, "reviser_targeted": TARGETED_REVISER, "citation_rewrite": CITATION_REWRITE, "rewrite_faithful": REWRITE_FAITHFUL, "length": LENGTH,
        "consistency": CONSISTENCY, "figure_captions": FIGURE_CAPTIONS,
    }

    def __init__(self, ctx: RunContext) -> None:
        self.ctx = ctx
        self.cfg = ctx.config
        self.sink = ctx.sink
        self.paths = ctx.paths
        self.graph: DocGraph | None = None
        self.spec: BookSpec = BookSpec()
        self.input_text = ""
        # A full run that builds its structure from the JSON (plan runs resolve without it).
        self._structure_json_language = False
        self.input_sha = ""
        self.language = "en"
        self.author = ""
        self.retrieval = RetrievalService(
            self.cfg.retrieval, self.sink, lambda: ctx.llm, out_dir=self.cfg.out_dir, http_factory=lambda: ctx.llm.http
        )
        self.work = WorkStore(self.paths.work)
        self.meta = SectionMeta(self.paths.work / "sections.json")
        self.versions = VersionLog(self.paths.work)
        self.rounds = RoundLog(self.paths.revisions)
        # Per finished section, the check's sentences left flagged and the claims left uncited.
        self._left_open: dict[str, tuple[int, int]] = {}
        self.glossary: Glossary | None = None
        self.index = CitationIndex.from_kb_sources(read_json(self.paths.kb_sources))
        self.web_refs: dict[str, Reference] = {}
        self.snapshot: dict[str, Path] = {}
        self.leaf_order: list[str] = []
        self.plan: GenerationPlan | None = None
        self.locked: set[str] = set()
        self.finished: list[str] = []
        self.patched: list[str] = []
        self.polish_stats: dict[str, int] = {"sections": 0, "applied": 0, "rejected": 0, "failed_chunks": 0}
        # The writer's output cap (issue #475): replies cut off at the cap, and how their second asking ended.
        self.writer_cap_stats: dict[str, int] = {"capped": 0, "whitespace": 0, "fell_back": 0, "failed": 0}
        # Does each cited excerpt state its sentence (issue #354)? None: the check is off.
        self.support = SupportCheck.from_settings(self.cfg.citation_check_settings) if self.cfg.citation_check else None
        self.scheduler = Scheduler(
            workers=self.cfg.concurrency,
            fail_fast=self._fails_fast,
            on_failure=self._on_failure,
        )
        self.gen_started = 0.0
        self.resumed = False  # this run continues a saved structure (--resume accepted)
        self.selector: FigureSelector | None = None
        self.figure_offers: dict[str, str] = {}  # node key -> the writer prompt's figure block
        self.figure_limits: dict[str, int] = {}  # node key -> how many of its offers the writer may place
        self.digest_stats: dict[str, Any] = {}  # chapter key -> what its digest kept and dropped

    # ================================================================== run
    async def run(self) -> PipelineOutcome:
        cfg = self.cfg
        self.input_text = cfg.input_path.read_text(encoding="utf-8", errors="replace")
        self.input_sha = sha256_file(cfg.input_path)
        self.spec = self.parse_spec(self.input_text)
        if cfg.plan is not None:
            return await self.run_plan()
        if cfg.check is not None:
            return await self.run_check()
        if cfg.draft_digests is not None:
            return await self.run_digests()
        if cfg.draft_alt_texts is not None:
            return await self.run_alt_texts()
        decision = decide_resume(cfg, self.input_sha, self.sink)
        has_kb = cfg.kb_dir is not None
        need_dense = has_kb and cfg.retrieval.dense != "none"
        figures = self.figures_enabled
        run_kind = "full"
        if decision.accepted and decision.graph is not None and self._subdivision_interrupted(decision.graph):
            # This engine saved the structure but was stopped before subdivision
            # finished: finish it (no outline call), then plan as usual.
            self.graph = decision.graph
            self._resolve_language_and_author()
            self._stamp_graph()
            self.graph.save(self.paths.graph)
            self.sink.emit("resume", "The saved structure was interrupted during subdivision; finishing it before generating")
            run_kind = "resume"
            self.resumed = True
            for spec in plan_subdivision_resume(has_kb=has_kb, need_dense=need_dense, figures=figures):
                self._add(spec)
            if not has_kb and cfg.retrieval.enable_web:
                self.retrieval.enable_web_only()
        elif decision.accepted and decision.graph is not None:
            self.resumed = True
            self.graph = decision.graph
            self._resolve_language_and_author()
            self._stamp_graph()
            self.graph.save(self.paths.graph)
            statuses = self._prepare_leaves(resumed=True)
            todo = [s for s in statuses if not s.done]
            extra = self.pending_extra(statuses)
            run_kind = "resume" if (todo or extra) else "export"
            kb_tasks: list[str] = []
            if has_kb and (todo or not self.paths.kb_sources.exists()):
                self._add(TaskSpec("kb.build", "kb.build", priority=100))
                kb_tasks.append("kb.build")
                if todo and need_dense:
                    self._add(TaskSpec("kb.embed", "kb.embed", ("kb.build",), priority=90))
                    kb_tasks.append("kb.embed")
                if todo and figures:
                    self._add(TaskSpec("kb.figures", "kb.figures", (kb_tasks[-1],), priority=85))
                    kb_tasks.append("kb.figures")
            elif cfg.retrieval.enable_web:
                self.retrieval.enable_web_only()
            if has_kb and "kb.figures" not in kb_tasks:
                # Before the scheduler: a KB this run builds (none saved yet) is complete anyway.
                await self.absorb_late_sources()
            if todo or extra:
                self._add_generation(statuses, kb_tasks)
            else:
                self.sink.emit("generate", f"All {len(statuses)} sections exist; assembling only")
        else:
            # A full run owns the work dir: intermediate results of an earlier
            # (refused or different) run must not leak into this one.
            self.clear_work()
            from_txt = self._structure_from_txt(force_txt=decision.force_txt)
            self._structure_json_language = not from_txt  # what the KB build reads scans in
            for spec in plan_structure(has_kb=has_kb, need_dense=need_dense, from_txt=from_txt, figures=figures):
                self._add(spec)
            if not has_kb and cfg.retrieval.enable_web:
                self.retrieval.enable_web_only()
        self.gen_started = time.perf_counter()
        result = await self.scheduler.run()
        outcome = PipelineOutcome(run_kind=run_kind)
        outcome.stats = {
            "leaves": len(self.leaf_order),
            "generated": len(self.finished),
            "skipped": len(self.plan.skipped) if self.plan else len(self.leaf_order),
            "locked": sorted(self.locked),
            "patched": self.patched,
            "failed_tasks": sorted(result.failed),
            "skipped_tasks": sorted(result.skipped),
            "optional_failed": sorted(result.soft_failed),
            "polish": self.polish_stats,
            **({"writer_cap": {**self.writer_cap_stats, "base": self.cfg.writer_token_cap_base, "per_word": self.cfg.writer_token_cap_per_word,
                               "whitespace_run": self.cfg.writer_whitespace_run}}
               if self.cfg.writer_token_cap_base > 0 or self.cfg.writer_whitespace_run > 0 else {}),
            **({"citation_support": {**self.support.stats, "rule": self.support.rule}} if self.support is not None else {}),
            "passes_skipped": self._passes_skipped(),
            **({"digests": self.digest_stats} if self.digest_stats else {}),
            **self.extra_stats(),
        }
        if self.finished:
            self.sink.emit("generate", f"Duration: {_duration(time.perf_counter() - self.gen_started)} ({len(self.finished)} sections)")
        if outcome.stats["passes_skipped"]:
            self.sink.emit(
                "generate", f"{len(outcome.stats['passes_skipped'])} section(s) kept an earlier version after a failed pass",
                level="warning",
            )
        if self.graph is None:
            raise self._first_error(result) or EngineError("no document structure was produced")
        self._persist_web_refs()
        assembly = await self.assemble()
        outcome.outputs = assembly.outputs
        if not result.ok:
            outcome.exit_code = EXIT_FAILURE
            outcome.error = self._failure_message(result)
        elif assembly.audit_blocked:
            outcome.exit_code = EXIT_AUDIT
            outcome.error = "Book audit failed in strict mode. See audit_report.json for details."
        elif assembly.pdf_failed and (cfg.pdf_output or cfg.tex_requested):
            outcome.exit_code = EXIT_FAILURE
            outcome.error = f"{'PDF' if cfg.pdf_output else 'LaTeX'} export failed: {assembly.pdf_failed}"
        elif assembly.export_failed:
            outcome.exit_code = EXIT_FAILURE
            outcome.error = assembly.export_failed
        return outcome

    # ============================================================= plan only
    async def run_check(self) -> PipelineOutcome:
        """`--check-citations` (issue #386, A4): the final citation check of a
        run, on the sections as they now stand in `out/sections/` (the web app
        writes an author's current text there), against the excerpts each
        section's record names - so a citation the run already judged keeps its
        verdict without a request, and a new one (added by hand or through the
        copilot) is judged against its key's chunk or page in the knowledge
        base, never a new search. Writes each section's citation record and the
        check's review issues; generates nothing. One section at a time: with
        the run's concurrency 1 (the web app's setting) it never takes more than
        one of the key's requests."""
        cfg = self.cfg
        assert cfg.check is not None
        if not self.paths.graph.exists():
            raise EngineError("nothing to check: no saved structure in the output directory")
        self.graph = DocGraph.load(self.paths.graph)
        if self.support is None:
            # The check is the whole job: a run that did nothing must not read as one that passed.
            raise EngineError("the citation check is off (AUTOGENBOOK_CITATION_CHECK=0): nothing to check with")
        # A judge request that fails fails the check (a run writes the section unchecked instead).
        self._strict_check = True
        if cfg.kb_dir is not None:
            kb = KnowledgeBase.load_cached(cfg.kb_dir, cfg.out_dir / ".kb_cache")
            if kb is None:
                kb = await self.retrieval.build_kb(str(self.graph.attrs.get("language") or "") or None)
            self.retrieval.kb = kb
        leaves = [k for k in self.graph.leaves() if self.paths.section(k).exists()]
        wanted = set(cfg.check.keys)
        keys = [k for k in leaves if not wanted or k in wanted]
        unknown = sorted(wanted - set(leaves))
        if unknown:
            self.sink.emit("check", f"No section text for {', '.join(unknown)}: not checked", level="warning")
        checked: list[str] = []
        for number, key in enumerate(keys, start=1):
            body = read_section(self.paths.section(key))
            if not body:
                continue  # a section its author cleared: nothing to check, its cards stay
            record = read_json(self.paths.citation_record(key))
            # A key's one recorded text stands in for a sentence the record does not have only for
            # a chunk key (the same chunk either way); a new page or source citation is judged
            # against its own page window, never another sentence's excerpt.
            known = {
                (k, sentence): text for (k, sentence), text in recorded_excerpts(record, self.index).items()
                if sentence or not _source_level(k)
            }
            self.support.remember(record, self.index)
            await self._flag_unsupported(key, body, "", known)
            self._record_citations(key, body, "", known)
            self._anchor_reviews(key)
            checked.append(key)
            self.sink.emit("check", f"{number}/{len(keys)} Checked the citations of section '{self.graph.title(key)}'", node_key=key)
        outcome = PipelineOutcome(run_kind="check")
        outcome.stats = {"checked": checked, "citation_support": {**self.support.stats, "rule": self.support.rule}}
        return outcome

    async def run_digests(self) -> PipelineOutcome:
        """`--draft-digests`: the summary and key terms of chapters, from their
        sections as they now stand in `out/sections/` (the web app writes an
        author's current text there), into `out/digests.json`; generates nothing
        else and assembles nothing. One chapter at a time, so each sees the
        definitions the chapters before it settled."""
        cfg = self.cfg
        assert cfg.draft_digests is not None
        if not self.paths.graph.exists():
            raise EngineError("nothing to summarise: no saved structure in the output directory")
        if self.support is None:
            # Every item of a digest is judged against the chapter: without the judge there is none.
            raise EngineError("the citation check is off (AUTOGENBOOK_CITATION_CHECK=0): chapter summaries cannot be checked")
        self.graph = DocGraph.load(self.paths.graph)
        self._resolve_language_and_author()
        chapters = list(self.graph.children.get(ROOT, []))
        wanted = set(cfg.draft_digests.keys)
        unknown = sorted(wanted - set(chapters))
        if unknown:
            self.sink.emit("digest", f"No chapter {', '.join(unknown)}: not summarised", level="warning")
        keys = [k for k in chapters if not wanted or k in wanted]
        drafted: list[str] = []
        for number, key in enumerate(keys, start=1):
            if not await self.task_digest(key):
                continue
            drafted.append(key)
            self.sink.emit("digest", f"{number}/{len(keys)} Summarised chapter '{self.graph.title(key)}'", node_key=key)
        outcome = PipelineOutcome(run_kind="digest")
        outcome.stats = {"drafted": drafted, "digests": self.digest_stats}
        outcome.outputs = [self.cfg.out_dir / DIGESTS_FILE] if drafted else []
        return outcome

    async def run_plan(self) -> PipelineOutcome:
        """`--plan-only` (issue #185): build the knowledge base, propose the
        outline (or one node's sections) and stop - no sections are written.
        The proposal is `structure_graph.json` plus `plan.json`, the same tree
        as a draft, rewritten as each chapter's sections arrive."""
        self.clear_work()
        has_kb = self.cfg.kb_dir is not None
        for spec in plan_kb(has_kb=has_kb, need_dense=False):
            self._add(spec)
        self._add(TaskSpec("plan", "plan", ("kb.build",) if has_kb else (), priority=PRIORITY["outline"]))
        result = await self.scheduler.run()
        outcome = PipelineOutcome(run_kind="plan")
        outcome.stats = {"failed_tasks": sorted(result.failed), "skipped_tasks": sorted(result.skipped)}
        if result.ok and self.graph is not None:
            outcome.outputs = [self.paths.graph, self.plan_path]
        else:
            outcome.exit_code = EXIT_FAILURE
            outcome.error = self._failure_message(result)
        return outcome

    @property
    def plan_path(self) -> Path:
        return self.cfg.out_dir / "plan.json"

    def _write_plan(self) -> None:
        assert self.graph is not None
        plan = self.cfg.plan
        atomic_write_json(
            self.plan_path,
            {
                "nodes": [node.to_json() for node in draft_from_graph(self.graph)],
                # A one-node proposal names its node: only that node's sections are the proposal.
                "node": plan.node_key if plan is not None else None,
            },
        )

    async def task_plan(self) -> None:
        plan = self.cfg.plan
        assert plan is not None
        t0 = time.perf_counter()
        self.language = self.resolve_language(None, self.input_text)
        if plan.node_key:
            raw = read_json(self.cfg.json_path)
            if not isinstance(raw, dict):
                raise EngineError(f"cannot read the structure JSON {self.cfg.json_path}")
            structure = normalize_structure(raw)
            self._set_graph(graph_from_structure(structure, doc_type=self.doc_type), structure.language)
            assert self.graph is not None
            if plan.node_key not in self.graph.nodes:
                raise EngineError(f"--plan-node {plan.node_key} is not in the structure")
            if any(
                self.graph.nodes[key].get("content_locked")
                for key in self.graph.dfs(plan.node_key)
            ):
                raise EngineError(f"--plan-node {plan.node_key} holds content-locked sections")
            self._write_plan()
            await self._plan_sections([plan.node_key], plan.instruction)
        else:
            await self._plan_chapters(plan.hint_path, plan.instruction)
            assert self.graph is not None
            chapters = list(self.graph.children.get(ROOT, []))
            await self._plan_sections(chapters, "")
        self.sink.emit("json", f"Proposal ready: {len(self.graph.nodes) - 1} nodes; duration {_duration(time.perf_counter() - t0)}")  # type: ignore[union-attr]

    async def _plan_chapters(self, hint_path: Path | None, instruction: str) -> None:
        spec = self.spec
        total = float(spec.total_pages or 20.0)
        hint = ""
        if hint_path is not None and hint_path.is_file():
            hint = hint_path.read_text(encoding="utf-8", errors="replace")[:20000]
        chunks = self.retrieval.kb.chunks if self.retrieval.kb is not None else []
        self.sink.emit("json", f"Planning the chapters from the topic{', the author draft' if hint.strip() else ''} and {len({c.doc for c in chunks})} source(s)")
        out = await self.agents["plan"].run(
            self.ctx.llm,
            {
                "language_name": language_name(self.language),
                "spec_text": self.input_text.strip()[:30000],
                "total_pages": f"{total:g}",
                "chapter_hint": max(3, min(12, int(round(total / 4)))),
                "sources_map": sources_map(chunks),
                "kb_overview": await self.kb_overview(f"{spec.title}\n{spec.summary}"),
                "author_draft": hint.strip() or "(none)",
                "instruction": instruction or "(none)",
            },
        )
        chapters = [c for c in out.chapters if c.title.strip()]
        if not chapters:
            raise EngineError("the planner proposed no chapters")
        pages = _scale([max(0.1, float(c.n_pages or 1.0)) for c in chapters], total)
        raw = {
            "title": spec.title or "Untitled",
            "summary": spec.summary,
            "n_pages": total,
            "target_readers": spec.target_readers,
            "additional_requirements": spec.additional_requirements,
            "max_depth": 2,
            "max_output_pages": 1.5,
            "language": self.language,
            "childs": [
                {"title": c.title.strip(), "summary": c.summary.strip(), "n_pages": p, "needsSubdivision": True}
                for c, p in zip(chapters, pages)
            ],
        }
        structure = normalize_structure(raw)
        self._set_graph(graph_from_structure(structure, doc_type=self.doc_type), structure.language)
        self._write_plan()
        for note in out.redundancy_notes[:10]:
            self.sink.emit("json", f"Redundancy check: {_short(note, 200)}")
        self.sink.emit("json", f"Proposed {len(chapters)} chapters")

    async def _plan_sections(self, keys: list[str], instruction: str) -> None:
        """Sections for each of `keys`, in parallel, each from its own
        retrieval (the subdivision agent); a chapter whose planning fails
        keeps no sections and the run goes on."""
        graph = self.graph
        assert graph is not None
        max_pages = float(graph.attrs.get("max_output_pages", 1.5) or 1.5)
        outlines = {key: outline_text(graph, focus=key) for key in keys}
        summaries = {key: str(graph.nodes[key].get("summary", "")) for key in keys}

        async def one(key: str) -> None:
            node = graph.nodes[key]
            if instruction:
                node["summary"] = f"{summaries[key]}\n\nAuthor's instruction: {instruction}".strip()
            try:
                await self._subdivide_node(key, max_pages, outlines[key])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one chapter must not sink the proposal
                self.raise_if_fail_fast(exc)
                self.sink.emit("subdivide", f"Could not plan the sections of '{graph.title(key)}' ({str(exc)[:200]})", level="warning", node_key=key)
            finally:
                node["summary"] = summaries[key]
                graph.save(self.paths.graph)
                self._write_plan()

        await asyncio.gather(*(one(key) for key in keys))

    # ----------------------------------------------------------- overrides
    def parse_spec(self, text: str) -> BookSpec:
        return parse_book_txt(text)

    # The LLM copy-edit pass runs on this document type's sections
    # (`--no-polish` / AUTOGENBOOK_POLISH=0 turn it off for a run).
    polishes = True

    @property
    def polish_on(self) -> bool:
        return self.polishes and self.cfg.polish.enabled

    def pending_extra(self, statuses: list[LeafStatus]) -> bool:
        """True when a resumed run has work besides missing leaves (e.g. a
        presentation's narration for existing slides)."""
        return False

    def clear_work(self) -> None:
        """A full run owns the output: intermediate results and per-section
        metadata of an earlier run must not leak into this one. (Its section
        and review files are removed once the new leaves are known, in
        `_prepare_leaves`, so content-lock sources are kept.)"""
        _clear_dir(self.paths.work / "work")
        _clear_dir(self.versions.root)
        self.meta.reset()
        for stale in self.full_run_artifacts():
            if stale.exists():
                stale.unlink()
        # Chapter digests: the engine's own drafts go; the authors' (the web API stages them, by the
        # outline the run is built from) stay, so a run never prints or replaces a person's text.
        digests = load_digests(self.cfg.out_dir)
        if digests:
            kept = {k: v for k, v in digests.items() if v.get("source") is not None}
            if kept:
                save_digests(self.cfg.out_dir, kept, language=str(self.cfg.language or ""))
            else:
                (self.cfg.out_dir / DIGESTS_FILE).unlink(missing_ok=True)
        # Text alternatives likewise: the engine's drafts were written for the old captions and text.
        alts = load_alts(self.cfg.out_dir)
        if alts:
            kept_alts = {k: v for k, v in alts.items() if v.get("source") is not None}
            if kept_alts:
                save_alts(self.cfg.out_dir, kept_alts)
            else:
                (self.cfg.out_dir / ALT_FILE).unlink(missing_ok=True)

    def full_run_artifacts(self) -> list[Path]:
        """Cached per-run artifacts a full run must regenerate, not reuse."""
        return [self.paths.glossary, self.cfg.out_dir / "consistency_report.json"]

    def raise_if_fail_fast(self, exc: BaseException) -> None:
        """`--fail-fast-schema` inside passes that collect per-item failures."""
        if self._fails_fast(exc):
            raise exc

    def _fails_fast(self, exc: BaseException) -> bool:
        return self.cfg.fail_fast_schema and isinstance(exc, SchemaError)

    def needs_split(self, node: dict[str, Any], max_pages: float) -> bool:
        return bool(node.get("needsSubdivision")) or float(node.get("n_pages", 1.0)) >= max_pages

    async def assemble(self):  # noqa: ANN201 - AssemblyOutcome
        assert self.graph is not None
        digests = self._printed_digests() if self.cfg.digests else None
        alts = load_alts(self.cfg.out_dir)
        # Citations are rendered in the chosen CSL style; without pandoc,
        # numbered per source (the page stays in the text, `[2, p. 3]`).
        style = AssemblyStyle(group=document_group, md_resolve=partial(resolve_numeric, language=self.language),
                              citation_style=get_style(self.cfg.citation_style, self.language),
                              end_matter=self._ai_statement(digests, alts),
                              digests=digests, figure_alts=printed_alts(alts))
        return await assemble_outputs(
            self.ctx, self.graph, language=self.language, author=self.author, extra_refs=list(self.web_refs.values()),
            style=style, records=await self.cited_records(),
        )

    def _printed_digests(self) -> dict[str, dict[str, Any]]:
        """The chapter digests an export prints: the authors' (written by the web API) as they
        are, the engine's own only while their chapter's text is the one they were drafted from."""
        assert self.graph is not None
        out: dict[str, dict[str, Any]] = {}
        stale: list[str] = []
        for key, entry in load_digests(self.cfg.out_dir).items():
            if key not in self.graph.nodes:
                continue
            if entry.get("source") is None and entry.get("basis") != self._chapter(key).basis:
                stale.append(self.graph.title(key))
                continue
            out[key] = entry
        if stale:
            self.sink.emit(
                "markdown", f"{len(stale)} chapter summary(ies) left out: drafted from an earlier text ({', '.join(stale[:5])})",
                level="warning",
            )
        missing = [
            self.graph.title(k) for k in self.graph.children.get(ROOT, [])
            if k not in out and self._chapter(k).sections
        ]
        authors = any(entry.get("source") is not None for entry in out.values())
        if missing and not authors:
            # An export drafts nothing (an interrupted or failed digest step leaves a chapter without one).
            self.sink.emit(
                "markdown", f"{len(missing)} chapter(s) have no summary ({', '.join(missing[:5])}); draft them with --draft-digests",
                level="warning",
            )
        return out

    def _ai_statement(
        self, digests: dict[str, dict[str, Any]] | None = None, alts: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> list[str]:
        """The statement of AI use closing the book (`--ai-use`), or nothing. An unreadable facts
        file is reported and leaves the statement out rather than failing the export. It counts
        chapter digests only as far as the export prints them."""
        if self.cfg.ai_use is None:
            return []
        try:
            data = read_json(self.cfg.ai_use)
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            self.sink.emit("markdown", f"AI-use facts unreadable ({self.cfg.ai_use.name}); no statement added", level="warning")
            return []
        use = AiUse.from_json(data)
        printed = [d for d in (digests or {}).values() if d.get("summary") or d.get("terms")]
        drafted = min(use.digests, len(printed))
        # Text alternatives: counted from what the export prints - a confirmed one (only those
        # print) the system drafted first (`drafted` false: a person wrote it, nothing to declare).
        placed = self._placed_figure_ids()
        printed_ids = set(printed_alts(alts or {}))
        drafted_alts = [v for k, v in (alts or {}).items() if k in placed and k in printed_ids and v.get("drafted", True)]
        use = dataclasses.replace(
            use, digests=drafted, digests_edited=min(use.digests_edited, drafted),
            glossary=any(d.get("terms") for d in printed),
            alts=len(drafted_alts), alts_confirmed=len(drafted_alts),
        )
        return statement_markdown(use, language=self.language)

    def _placed_figure_ids(self) -> set[str]:
        """The figures the sections place (the ones an export prints, if their source has them)."""
        assert self.graph is not None
        run_figures = RunFigures.load(self.cfg.out_dir) if (self.cfg.out_dir / KB_FIGURES).is_file() else None
        out: set[str] = set()
        for key in self.graph.leaves():
            path = section_path(self.cfg.out_dir, key, self.graph.nodes[key])
            if path is None:
                continue
            for figure_id in placed_ids(read_section(path)):
                figure = run_figures.get(figure_id) if run_figures is not None else None
                # A rebuilt table prints as text, without a text alternative.
                if figure is not None and not figure.record.excluded and not figure.is_table and figure.asset_path.is_file():
                    out.add(figure_id)
        return out

    async def run_alt_texts(self) -> PipelineOutcome:
        """`--draft-alt-texts`: the text alternative of each figure the sections (as they now stand)
        place - or only `--figure-keys` - drafted by the vision model from the picture, the caption
        the section gives it and the paragraph that refers to it, into `out/figure_alts.json`;
        generates nothing else. One figure at a time; a figure the vision model fails on is left
        without one (a warning), and no vision model at all fails the run."""
        cfg = self.cfg
        assert cfg.draft_alt_texts is not None
        if not self.paths.graph.exists():
            raise EngineError("no figures to describe: no saved structure in the output directory")
        self.graph = DocGraph.load(self.paths.graph)
        self._resolve_language_and_author()
        describer = FigureDescriber(self.ctx.llm)
        if not describer.available:
            raise EngineError(f"text alternatives cannot be drafted: {describer.disabled_reason}")
        await self.absorb_late_sources()
        run_figures = RunFigures.load(self.cfg.out_dir) if (self.cfg.out_dir / KB_FIGURES).is_file() else None
        wanted = set(cfg.draft_alt_texts.keys)
        todo: list[tuple[str, str, str]] = []  # (figure id, caption, paragraph) in book order
        for key in self.graph.leaves():
            path = section_path(self.cfg.out_dir, key, self.graph.nodes[key])
            body = read_section(path) if path is not None else ""
            for match in PLACEMENT_RE.finditer(body):
                figure_id = match.group("id")
                if (wanted and figure_id not in wanted) or any(t[0] == figure_id for t in todo):
                    continue
                todo.append((figure_id, clean_caption(match.group("caption")), referring_paragraph(body, figure_id)))
        alts = load_alts(self.cfg.out_dir)
        drafted: list[str] = []
        failed: list[str] = []
        skipped: list[str] = []
        kept: list[str] = []
        for number, (figure_id, caption, paragraph) in enumerate(todo, start=1):
            figure = run_figures.get(figure_id) if run_figures is not None else None
            if figure is None or figure.is_table or figure.record.excluded or not figure.asset_path.is_file():
                # A rebuilt table is text already; an excluded figure or one no source has is not printed.
                skipped.append(figure_id)
                continue
            current = alts.get(figure_id) or {}
            if figure_id not in wanted and (current.get("state") == "confirmed" or current.get("drafted") is False):
                kept.append(figure_id)  # a person's word stands unless this figure was asked for
                continue
            try:
                alt = await draft_alt_text(
                    self.ctx.llm, figure.asset_path, caption=caption or figure.record.caption,
                    paragraph=paragraph, language_name=self.language_label(), api_key=describer.api_key,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one figure's failure leaves it without one
                failed.append(figure_id)
                self.sink.emit("alt", f"No text alternative for figure {figure_id}: {str(exc)[:200]}", level="warning")
                continue
            if not alt:
                failed.append(figure_id)
                continue
            alts[figure_id] = {"alt": alt, "state": "drafted", "drafted": True, "caption": caption}
            save_alts(self.cfg.out_dir, alts)
            drafted.append(figure_id)
            self.sink.emit("alt", f"{number}/{len(todo)} Drafted the text alternative of figure {figure_id}")
        if skipped:
            self.sink.emit("alt", f"Not drafted (a rebuilt table, excluded or without its picture): {', '.join(skipped)}", level="warning")
        if wanted - {t[0] for t in todo}:
            self.sink.emit("alt", f"Not placed in the book: {', '.join(sorted(wanted - {t[0] for t in todo}))}", level="warning")
        outcome = PipelineOutcome(run_kind="alt_text")
        outcome.stats = {"drafted": drafted, "failed": failed, "skipped": skipped, "kept": kept}
        outcome.outputs = [self.cfg.out_dir / ALT_FILE] if drafted else []
        return outcome

    async def cited_records(self) -> dict[str, dict[str, Any]]:
        """Record entries for the cited KB sources the API did not stage (bare CLI runs)."""
        assert self.graph is not None
        texts = [
            read_section(path) for key in self.graph.leaves()
            if (path := section_path(self.cfg.out_dir, key, self.graph.nodes[key])) is not None
        ]
        missing = cited_sources_without_record(texts, self.index, read_json(self.paths.kb_sources))
        if not missing:
            return {}
        r = self.cfg.retrieval
        scans = scan_extractor(ocr=r.ocr, ocr_setting=r.ocr_lang, language=self.language, cache_dir=r.extract_cache_dir)
        return await resolve_records(
            missing, out_dir=self.cfg.out_dir, resolver_factory=resolver_factory(self.cfg.bib, self.ctx.llm), sink=self.sink,
            scans=scans,
        )

    # ============================================================ plumbing
    def _add(self, spec: TaskSpec) -> None:
        runner = self._runner(spec)
        self.scheduler.add(
            Task(spec.id, spec.kind, runner, set(spec.deps), spec.node_key, spec.priority, spec.order,
                 critical=spec.kind in {"outline", "structure", "plan"}, optional=spec.kind in self.optional_kinds)
        )

    def _runner(self, spec: TaskSpec):  # noqa: ANN202
        kind, key = spec.kind, spec.node_key
        table = {
            "kb.build": self.task_kb_build,
            "kb.embed": self.task_kb_embed,
            "kb.figures": self.task_kb_figures,
            "outline": self.task_outline,
            "structure": self.task_structure,
            "subdivide": self.task_subdivide,
            "plan": self.task_plan,
            "glossary": self.task_glossary,
            "consistency": self.task_consistency,
        }
        extra = self.extra_runners()
        if kind in extra and key is not None:  # per-node kinds of a document type
            return lambda: extra[kind](key)
        table.update(extra)
        if kind in table:
            return table[kind]
        if kind == "draft":
            return lambda: self.task_draft(key)  # type: ignore[arg-type]
        if kind == "digest":
            return lambda: self.task_digest(key)  # type: ignore[arg-type]
        return lambda: self.task_late_stage(kind, key)  # type: ignore[arg-type]

    def extra_runners(self) -> dict[str, Any]:
        """Task kinds a document type adds to the DAG (kind -> coroutine factory)."""
        return {}

    def extra_stats(self) -> dict[str, Any]:
        """What a document type adds to `run_meta.json`'s `stats`."""
        return {}

    def _on_failure(self, task: Task, exc: BaseException) -> None:
        if task.node_key and self.selector is not None:
            # Figures offered to a failed section go back to the others, except
            # those its saved text already places (a later resume keeps them).
            keep = set(self._placed_by_leaf().get(task.node_key, []))
            self.selector.release(task.node_key, keep=keep)
        if isinstance(exc, asyncio.CancelledError):
            return
        where = f"section '{self.graph.title(task.node_key)}' ({task.node_key})" if (task.node_key and self.graph) else task.kind
        tail = " (optional pass; continuing without it)" if task.optional else ""
        self.sink.emit("generate", f"{task.kind} failed for {where}: {str(exc)[:300]}{tail}", level="warning", node_key=task.node_key)

    def _first_error(self, result) -> BaseException | None:  # noqa: ANN001
        for exc in result.failed.values():
            if not isinstance(exc, asyncio.CancelledError):
                return exc
        return None

    def _passes_skipped(self) -> dict[str, list[str]]:
        """Sections written in this run that kept an earlier text because a
        late pass failed -> the passes left out."""
        keys = dict.fromkeys(self.finished + self.patched)
        return {key: list(meta["skipped_passes"]) for key in keys if (meta := self.meta.get(key) or {}).get("skipped_passes")}

    def _failure_message(self, result) -> str:  # noqa: ANN001
        """Which sections have no text and why (the first error of each)."""
        first = self._first_error(result)
        reasons: dict[str, BaseException] = {}
        for task_id, exc in result.failed.items():
            if ":" in task_id and not isinstance(exc, asyncio.CancelledError):
                reasons.setdefault(task_id.split(":", 1)[1], exc)
        if reasons:
            # Each section's cause in short, then the first cause in full: the API reads the
            # endpoint's own message out of it (`api/application/run_errors.py`), which a cut
            # inside the reply body would garble.
            keys = sorted(reasons)
            detail = "; ".join(f"{key}: {_brief(reasons[key])}" for key in keys[:10])
            more = f"; and {len(keys) - 10} more" if len(keys) > 10 else ""
            head = f"{len(keys)} section(s) have no text ({detail}{more}): {reasons[keys[0]]}"
        else:
            head = f"{len(result.failed)} task(s) failed"
            if first is not None:
                head = f"{head}: {first}"
        if result.aborted and self.cfg.fail_fast_schema:
            head += "; aborted by --fail-fast-schema"
        return head

    # ------------------------------------------------------- run settings
    def resolve_language(self, structure_language: str | None = None, sample: str | None = None, *, saved: str | None = None) -> str:
        """The output language: --language, the saved graph's (`saved` stands in
        for a graph about to be built from a structure), the spec's, the
        structure JSON's, else detected (from `sample` or the graph/input)."""
        if saved is not None:
            graph_language = saved
        else:
            graph_language = str(self.graph.attrs.get("language") or "") if self.graph is not None else ""
        if self.cfg.language and not normalize_language(self.cfg.language) and not getattr(self, "_warned_language", False):
            self._warned_language = True
            self.sink.emit("info", f"Unknown language code '{self.cfg.language}'; detecting the language instead", level="warning")
        return (
            normalize_language(self.cfg.language)
            or normalize_language(graph_language)
            or normalize_language(self.spec.language)
            or normalize_language(structure_language)
            or detect_language(sample or self._language_sample())
        )

    @property
    def variant(self) -> str:
        """English spelling variant (`GB` unless the spec or `--language` asks for `en-US`)."""
        return english_variant(self.cfg.language or getattr(self.spec, "language", None))

    def language_label(self, code: str | None = None) -> str:
        """The output language as prompts name it (English with its variant)."""
        return language_name(code or self.language, self.variant)

    def _resolve_language_and_author(self, structure_language: str | None = None) -> None:
        assert self.graph is not None
        self.language = self.resolve_language(structure_language)
        self.author = self.cfg.author or str(self.graph.attrs.get("author") or "") or (self.spec.author or "")

    def _language_sample(self) -> str:
        if self.graph is not None:
            nodes = list(self.graph.dfs())[:30]
            sample = " ".join(f"{self.graph.nodes[k].get('title', '')}. {strip_writing_instructions(str(self.graph.nodes[k].get('summary', '')))}" for k in nodes)
            if sample.strip(" ."):
                return sample
        return self.input_text

    def _stamp_graph(self) -> None:
        assert self.graph is not None
        attrs = self.graph.attrs
        attrs["input_path"] = str(self.cfg.input_path)
        attrs["input_sha256"] = self.input_sha
        attrs["doc_type"] = self.doc_type
        attrs["language"] = self.language
        if self.author:
            attrs["author"] = self.author
        attrs["engine"] = "engine"

    def _structure_from_txt(self, *, force_txt: bool = False) -> bool:
        cfg = self.cfg
        if cfg.use_txt:
            return True
        if cfg.use_json:
            return not cfg.json_path.exists()
        if force_txt and cfg.json_path.exists():
            self.sink.emit("json", f"Ignoring the existing {cfg.json_path.name} (it belongs to the previous input); generating a new structure from the TXT")
            return True
        return not cfg.json_path.exists()

    @staticmethod
    def _subdivision_interrupted(graph: DocGraph) -> bool:
        """A structure this engine saved before subdivision completed (graphs
        from the old engine or the API carry no such marker and are final)."""
        return graph.attrs.get("engine") == "engine" and graph.attrs.get("subdivision_complete") is False

    # ============================================================ KB tasks
    def _kb_language(self) -> str:
        """The language scanned sources are read in. The KB may build before the structure task
        settles the book's language: then the structure JSON's (when the run builds from it), or
        the spec's, or the one detected from the input - what the structure task will pick."""
        structure_language = None
        if self.graph is None and self._structure_json_language:
            raw = read_json(self.cfg.json_path)
            if isinstance(raw, dict):
                try:
                    structure_language = normalize_structure(raw).language
                except Exception:  # noqa: BLE001 - the structure task reports a bad structure
                    structure_language = None
        return self.resolve_language(structure_language, self.input_text)

    async def task_kb_build(self) -> None:
        # Web references cited by the sections this resumed run keeps live only
        # in kb_sources.json (loaded into self.index at start), which the KB
        # build rewrites: carry them over. A full run starts from scratch.
        previous = self.index.web_references() if self.resumed else []
        kb = await self.retrieval.build_kb(self._kb_language())
        if kb is not None:
            self.index = CitationIndex.from_kb_sources(kb.kb_sources_json())
            for ref in previous:
                self.web_refs.setdefault(ref.key, ref)
                self.index.add(ref)
            if previous:
                self._persist_web_refs()

    async def absorb_late_sources(self) -> None:
        """For a run that keeps the knowledge base as the last full run built it
        (an export, a text-alternative draft): KB files staged since (the web app
        stages a source attached after that run) join `kb_sources.json`, so the
        citations of them resolve and their records print, and every source's
        figures are brought up to date with its sidecar (`refresh_figures`), so a
        figure placed from them prints. Their text is not indexed: no passage of
        them is retrieved or checked. Trouble here never fails the run."""
        kb_dir = self.cfg.kb_dir
        if kb_dir is None:
            return
        data = read_json(self.paths.kb_sources)
        if isinstance(data, dict):
            try:
                added = await asyncio.to_thread(add_unindexed_files, data, kb_dir)
            except Exception as exc:  # noqa: BLE001 - the export goes on with the index as it is
                added = []
                self.sink.emit("kb", f"Sources added since the last full run could not be read ({str(exc)[:200]})", level="warning")
            if added:
                atomic_write_json(self.paths.kb_sources, data)
                self.index = CitationIndex.from_kb_sources(data)
                self.sink.emit("kb", f"{len(added)} source(s) the last full run did not have: cited without indexing their text")
        if not self.figures_enabled:
            return
        try:
            await refresh_figures(
                kb_dir, self.cfg.out_dir, options=MineOptions(cache_dir=self.cfg.retrieval.extract_cache_dir),
                log=lambda m: self.sink.emit("kb", m), warn=lambda m: self.sink.emit("kb", m, level="warning"),
            )
        except Exception as exc:  # noqa: BLE001 - the figures stay as the last full run collected them
            self.sink.emit("kb", f"Figures could not be brought up to date ({str(exc)[:200]})", level="warning")

    async def task_kb_embed(self) -> None:
        await self.retrieval.prepare_dense()

    @property
    def figures_enabled(self) -> bool:
        return self.supports_figures and self.cfg.figures and self.cfg.kb_dir is not None

    async def task_kb_figures(self) -> None:
        """Mine (or load) the KB's figures, describe them when a vision model
        is configured, credit them and get the selector ready. Figure trouble
        never fails the run: the book is then written without figures."""
        kb = self.retrieval.kb
        kb_dir = self.cfg.kb_dir
        if kb is None or kb_dir is None:
            return
        retrieval = self.cfg.retrieval
        cache = retrieval.extract_cache_dir or (self.cfg.out_dir / ".kb_cache")
        # Descriptions wait for nothing important: one request at a time, each
        # bounded, all of them within a budget, so a throttled vision endpoint
        # cannot hold back the drafts (which wait for this task).
        describer = FigureDescriber(
            self.ctx.llm, cache_dir=cache, concurrency=1, request_timeout_s=FIGURE_DESCRIBE_TIMEOUT_S,
            budget_s=FIGURE_DESCRIBE_BUDGET_S, warn=lambda m: self.sink.emit("kb", m, level="warning"),
        )
        run = await collect_figures(
            kb_dir, self.cfg.out_dir,
            options=MineOptions(cache_dir=retrieval.extract_cache_dir),
            describe=describer.describe if describer.available else None,
            log=lambda m: self.sink.emit("kb", m), warn=lambda m: self.sink.emit("kb", m, level="warning"),
        )
        # Credits cite through the source-marker seam; an image source has no
        # text, so it is added to the sources the citation index knows.
        missing = {sid: path for sid, path in run.credited_sources().items() if sid not in self.index.sources}
        if missing:
            data = read_json(self.paths.kb_sources) or {}
            sources = data.setdefault("sources", {})
            for sid, path in missing.items():
                sources.setdefault(sid, {"source_path": path})
                self.index.add_source(sid, path)
            atomic_write_json(self.paths.kb_sources, data)
        selector = FigureSelector(run, kb.chunks)
        dense = self.retrieval.retriever.dense if self.retrieval.retriever is not None else None
        if dense is not None:
            try:
                await selector.prepare_dense(dense.backend, VectorCache(cache))
            except Exception as exc:  # noqa: BLE001 - co-location alone still selects figures
                self.sink.emit("kb", f"Figure texts could not be embedded ({str(exc)[:200]}); figures are matched by page", level="warning")
        for key, ids in self._placed_by_leaf().items():
            selector.mark_placed(ids, key)
        self.selector = selector

    async def kb_overview(self, query: str, limit: int = 3500, *, lexical_only: bool = True) -> str:
        """KB passages for a whole-document prompt. BM25 only by default (the
        outline runs before the embeddings exist, and must not wait for them);
        the glossary, which runs after `kb.embed`, uses hybrid retrieval."""
        if self.retrieval.retriever is None:
            return "(no knowledge base)"
        context = await self.retrieval.context([query], k=6, lexical_only=lexical_only)
        text = context.text or "(nothing relevant found)"
        return text if len(text) <= limit else text[:limit] + "..."

    # ===================================================== structure tasks
    async def task_outline(self) -> None:
        t0 = time.perf_counter()
        spec = self.spec
        self.sink.emit("json", "Generating the book structure from the TXT spec")
        provisional = self.resolve_language(None, self.input_text)
        self.language = provisional
        total = float(spec.total_pages or 20.0)
        base_values = {"language_name": self.language_label(provisional), "spec_text": self.input_text.strip()[:30000]}
        if spec.has_outline:
            outline = "\n".join(self._spec_outline_lines(spec))
            meta = await self.agents["metadata"].run(self.ctx.llm, {**base_values, "outline": outline})
            childs = [node.to_structure() for node in spec.outline]
            raw = {
                "title": spec.title or meta.title,
                "summary": meta.summary or spec.summary,
                "n_pages": spec.total_pages or round(sum(c["n_pages"] for c in childs), 1),
                "target_readers": spec.target_readers or meta.target_readers,
                "additional_requirements": spec.additional_requirements or meta.additional_requirements,
                "equation_frequency_level": meta.equation_frequency_level,
                "childs": childs,
            }
        else:
            kb = await self.kb_overview(f"{spec.title}\n{spec.summary}")
            chapters_hint = max(3, min(12, int(round(total / 4))))
            out = await self.agents["outline"].run(
                self.ctx.llm, {**base_values, "total_pages": f"{total:g}", "chapter_hint": chapters_hint, "kb_overview": kb}
            )
            raw = self._structure_from_outline(out, total)
            for note in out.redundancy_notes[:10]:
                self.sink.emit("json", f"Redundancy check: {_short(note, 200)}")
        raw.setdefault("max_depth", 5)
        raw.setdefault("max_output_pages", 1.5)
        raw["language"] = provisional
        structure = normalize_structure(raw)
        atomic_write_json(self.cfg.json_path, structure.model_dump(exclude_none=True))
        self._set_graph(graph_from_structure(structure, doc_type=self.doc_type), structure.language)
        self.sink.emit("json", f"Structure: {len(structure.childs)} chapters, {len(self.graph.nodes) - 1} nodes, saved to {self.cfg.json_path.name}; duration {_duration(time.perf_counter() - t0)}")  # type: ignore[union-attr]

    def _spec_outline_lines(self, spec: BookSpec) -> list[str]:
        lines: list[str] = []

        def walk(nodes: list[Any], depth: int) -> None:
            for node in nodes:
                pages = f" ({node.n_pages:g} p.)" if node.n_pages else ""
                lines.append(f"{'  ' * depth}- {node.title}{pages}: {_short(node.summary, 200)}")
                walk(node.children, depth + 1)

        walk(spec.outline, 0)
        return lines

    def _structure_from_outline(self, out: BookOutline, total: float) -> dict[str, Any]:
        chapters = [c for c in out.chapters if c.title.strip()] or []
        if not chapters:
            raise EngineError("the outline agent returned no chapters")
        chapter_pages = _scale([max(0.1, float(c.n_pages or 1.0)) for c in chapters], total)
        childs: list[dict[str, Any]] = []
        for chapter, pages in zip(chapters, chapter_pages):
            sections = [s for s in chapter.sections if s.title.strip()]
            node: dict[str, Any] = {"title": chapter.title.strip(), "summary": chapter.summary.strip(), "n_pages": pages}
            if sections:
                section_pages = _scale([max(0.1, float(s.n_pages or 1.0)) for s in sections], pages)
                node["childs"] = [
                    {"title": s.title.strip(), "summary": s.summary.strip(), "n_pages": p} for s, p in zip(sections, section_pages)
                ]
            childs.append(node)
        return {
            "title": self.spec.title or out.title,
            "summary": out.summary or self.spec.summary,
            "n_pages": total,
            "target_readers": self.spec.target_readers or out.target_readers,
            "additional_requirements": self.spec.additional_requirements or out.additional_requirements,
            "equation_frequency_level": out.equation_frequency_level,
            "childs": childs,
        }

    async def task_structure(self) -> None:
        t0 = time.perf_counter()
        self.sink.emit("json", f"Loading the existing structure: {self.cfg.json_path.name}")
        raw = read_json(self.cfg.json_path)
        if not isinstance(raw, dict):
            raise EngineError(f"cannot read the structure JSON {self.cfg.json_path}")
        structure = normalize_structure(raw)
        self._set_graph(graph_from_structure(structure, doc_type=self.doc_type), structure.language)
        self.sink.emit("json", f"Structure: {len(structure.childs)} chapters; duration {_duration(time.perf_counter() - t0)}")

    def _set_graph(self, graph: DocGraph, structure_language: str | None) -> None:
        graph.attrs["subdivision_complete"] = False  # set True once task_subdivide finishes
        self.graph = graph
        self._resolve_language_and_author(structure_language)
        self._stamp_graph()
        graph.save(self.paths.graph)

    async def task_subdivide(self) -> None:
        assert self.graph is not None
        graph = self.graph
        t0 = time.perf_counter()
        max_depth = int(graph.attrs.get("max_depth", 5) or 5)
        max_pages = float(graph.attrs.get("max_output_pages", 1.5) or 1.5)
        count = 0
        for depth in range(1, max_depth):
            candidates = [
                key for key in graph.dfs()
                if key != ROOT and graph.depth(key) == depth and graph.is_leaf(key)
                and not graph.nodes[key].get("structure_locked") and not graph.nodes[key].get("content_locked")
                and self.needs_split(graph.nodes[key], max_pages)
            ]
            if not candidates:
                continue
            self.sink.emit("subdivide", f"Depth {depth}/{max_depth}: subdividing {len(candidates)} node(s)")
            # Outline snapshot per level: siblings run in parallel and must not see
            # each other's new children (prompts stay independent of scheduling).
            outlines = {key: outline_text(graph, focus=key) for key in candidates}
            results = await asyncio.gather(*(self._subdivide_node(key, max_pages, outlines[key]) for key in candidates), return_exceptions=True)
            for key, result in zip(candidates, results):
                if isinstance(result, BaseException):
                    if isinstance(result, asyncio.CancelledError):
                        raise result
                    self.raise_if_fail_fast(result)
                    self.sink.emit("subdivide", f"Could not subdivide '{graph.title(key)}' ({str(result)[:200]}); kept as one section", level="warning", node_key=key)
                    graph.nodes[key]["needsSubdivision"] = False
                else:
                    count += int(bool(result))
            graph.save(self.paths.graph)
        graph.attrs["subdivision_complete"] = True
        graph.save(self.paths.graph)
        self.sink.emit("subdivide", f"Duration: {_duration(time.perf_counter() - t0)} ({count} node(s) subdivided, {len(graph.leaves())} leaves)")
        statuses = self._prepare_leaves(resumed=False)
        kb_tasks = [t for t in ("kb.build", "kb.embed", "kb.figures") if t in self.scheduler.tasks]
        self._add_generation(statuses, kb_tasks)

    async def _subdivide_node(self, key: str, max_pages: float, outline: str) -> bool:
        graph = self.graph
        assert graph is not None
        node = graph.nodes[key]
        pages = float(node.get("n_pages", 1.0))
        suggested = max(2, min(8, math.ceil(pages / max_pages)))
        context = "(none)"
        if self.retrieval.retriever is not None:
            ctx = await self.retrieval.context([f"{node.get('title', '')}\n{strip_writing_instructions(str(node.get('summary', '')))}"],
                                               kb_sources=resolve_kb_sources(graph, key), k=6, lexical_only=True)
            context = ctx.text or "(none)"
        values = {
            "language_name": self.language_label(),
            "document_kind": self.doc_type,
            "book_title": graph.nodes[ROOT].get("title", ""),
            "book_summary": _short(str(graph.nodes[ROOT].get("summary", "")), 1500),
            "target_readers": graph.attrs.get("target_readers", "") or "(not specified)",
            "outline": outline,
            "parent_title": node.get("title", ""),
            "parent_summary": node.get("summary", ""),
            "n_pages": f"{pages:g}",
            "max_output_pages": f"{max_pages:g}",
            "suggested_count": suggested,
            "retrieved_context": context,
        }
        plan = await self.agents["subdivide"].run(self.ctx.llm, values, node_key=key)
        sections = [s for s in plan.sections if s.title.strip()]
        if len(sections) < 2:
            node["needsSubdivision"] = False
            self.sink.emit("subdivide", f"'{node.get('title', '')}' needs no split", node_key=key)
            return False
        child_pages = _scale([max(0.1, float(s.n_pages or 0.5)) for s in sections], pages)
        graph.remove_children(key)
        for index, (section, child_pages_value) in enumerate(zip(sections, child_pages), start=1):
            graph.add_node(
                child_key(key, index), key,
                {"title": section.title.strip(), "summary": section.summary.strip(), "n_pages": child_pages_value,
                 "needsSubdivision": child_pages_value >= max_pages, "structure_locked": False},
            )
        graph.save(self.paths.graph)
        self.sink.emit("subdivide", f"'{node.get('title', '')}' -> {len(sections)} subsections", node_key=key)
        return True

    # ======================================================== generation
    def _prepare_leaves(self, *, resumed: bool) -> list[LeafStatus]:
        """Honour content locks, mark existing sections, find interrupted chains."""
        assert self.graph is not None
        graph = self.graph
        self.leaf_order = graph.leaves()
        total = len(self.leaf_order)
        statuses: list[LeafStatus] = []
        changed = False
        # Read every lock source before writing any: a source may be another
        # leaf's section file (e.g. keys shifted after an inserted chapter).
        lock_data = {key: self._read_lock(key, graph.nodes[key]) for key in self.leaf_order if graph.nodes[key].get("content_locked")}
        for position, key in enumerate(self.leaf_order, start=1):
            node = graph.nodes[key]
            locked = self._materialize_lock(key, node, lock_data.get(key))
            if locked is not None:
                self._anchor_reviews(key)  # review files left by an earlier run must index the lock's text
                self.locked.add(key)
                self.snapshot[key] = locked
                changed = True
                self.sink.emit("generate", f"{position}/{total} Locked section '{node.get('title', '')}' (kept, used as context)", node_key=key)
                statuses.append(LeafStatus(key, done=True))
                continue
            # Only a resumed run reuses section files; a full run (including one
            # whose --resume was refused) regenerates every leaf.
            existing = section_path(self.cfg.out_dir, key, node) if resumed else None
            if existing is not None:
                self.snapshot[key] = existing
                resolved = str(existing.resolve())
                if node.get("content_file_path") != resolved:
                    node["content_file_path"] = resolved
                    changed = True
                if resumed:
                    self.sink.emit("resume", f"{position}/{total} Skipping existing section '{node.get('title', '')}'", node_key=key)
                statuses.append(LeafStatus(key, done=True))
                continue
            if node.get("content_file_path"):
                node["content_file_path"] = ""
                changed = True
            statuses.append(LeafStatus(key, resume_after=self.work.last_stage(key, self._fp(key), STAGES[:-1])))
        if not resumed:
            self._remove_stale_outputs()
        if changed:
            graph.save(self.paths.graph)
        return statuses

    def _remove_stale_outputs(self) -> None:
        """A full run regenerates every unlocked leaf: section and review
        files left by an earlier run (possibly of another structure, under the
        same positional keys) must not be assembled or imported. Materialised
        locks and files that serve as a lock's `content_file` are kept."""
        assert self.graph is not None
        keep: set[Path] = set()
        for key in self.locked:
            keep.add(self.paths.section(key).resolve())
        for node in self.graph.nodes.values():
            raw = str(node.get("content_file") or "").strip() if node.get("content_locked") else ""
            if raw:
                source = Path(raw).expanduser()
                keep.add((source if source.is_absolute() else self.cfg.out_dir / source).resolve())
        for folder in (self.paths.sections, self.paths.reviews, self.paths.polish_reports, self.paths.revisions, self.paths.citations):
            if not folder.is_dir():
                continue
            for path in folder.iterdir():
                if not path.is_file() or path.resolve() in keep:
                    continue
                stem = path.name.split(".", 1)[0].removesuffix("_revised")
                if stem in self.locked and folder in (self.paths.reviews, self.paths.revisions, self.paths.citations):
                    continue
                try:
                    path.unlink()
                except OSError:
                    pass

    def _materialize_lock(self, key: str, node: dict[str, Any], data: bytes | None) -> Path | None:
        """Content lock (issue #113): write the lock's text (read beforehand by
        `_read_lock`) byte for byte to `sections/<key>.md`."""
        if data is None:
            return None
        target = self.paths.section(key)
        if not (target.exists() and target.read_bytes() == data):
            atomic_write_bytes(target, data)
        node["content_file_path"] = str(target.resolve())
        return target

    def _read_lock(self, key: str, node: dict[str, Any]) -> bytes | None:
        """The `content_file` bytes of a content-locked leaf; fail open with a
        [WARN] (the leaf is generated) when it cannot be read."""
        if not node.get("content_locked"):
            return None
        title = node.get("title", "") or "(untitled)"
        raw = str(node.get("content_file") or "").strip()
        if not raw:
            self.sink.emit("generate", f"Section '{title}' is content-locked but has no content_file; generating it instead.", level="warning", node_key=key)
            return None
        source = Path(raw).expanduser()
        if not source.is_absolute():
            source = self.cfg.out_dir / source
        try:
            data = source.read_bytes()
        except OSError as exc:
            self.sink.emit("generate", f"Section '{title}' is content-locked but '{source.name}' could not be read ({exc}); generating it instead.", level="warning", node_key=key)
            return None
        if not data.strip():
            self.sink.emit("generate", f"Section '{title}' is content-locked but '{source.name}' is empty; generating it instead.", level="warning", node_key=key)
            return None
        return data

    def _add_generation(self, statuses: list[LeafStatus], kb_tasks: list[str]) -> None:
        glossary = self._load_glossary()
        todo = [s for s in statuses if not s.done]
        self.plan = plan_generation(
            statuses,
            context_mode=self.cfg.context_mode,
            need_glossary=bool(todo) and glossary is None,
            kb_deps=kb_tasks,
            consistency=bool(todo),
        )
        if glossary is not None:
            self.glossary = glossary
        for spec in self.extend_plan(self.plan) + self._digest_tasks(self.plan):
            self._add(spec)

    def _digest_tasks(self, plan: GenerationPlan) -> list[TaskSpec]:
        """`--digests`: a digest for each chapter this run writes a section of - and, in a
        resumed run, each chapter whose digest is missing or was drafted from another text
        (an interrupted or failed digest) - after every section is final (and the
        consistency pass), one chapter after the other."""
        if not (self.cfg.digests and self.graph is not None and plan.generated):
            return []
        if self.support is None:
            self.sink.emit("digest", "The citation check is off: no chapter summaries are drafted (they cannot be checked)", level="warning")
            return []
        generated = set(plan.generated)
        digests = load_digests(self.cfg.out_dir)
        # A digest a person wrote or touched (the web API stages it with `"edited": true`) is never redrafted.
        protected = {k for k, v in digests.items() if v.get("source") is not None and v.get("edited")}
        for chapter in self.graph.children.get(ROOT, []):
            entry = digests.get(chapter)
            own = entry is None or entry.get("source") is None  # an entry the web API wrote is the authors'
            if self.resumed and own and (entry is None or entry.get("basis") != self._chapter(chapter).basis):
                generated |= set(self.graph.dfs(chapter))
        last = [t.id for t in plan.tasks if t.kind == "consistency"] or [
            t.id for t in plan.tasks if t.node_key in generated and t.kind == STAGES[-1]
        ]
        tasks: list[TaskSpec] = []
        for order, chapter in enumerate(self.graph.children.get(ROOT, [])):
            leaves = set(self.graph.dfs(chapter))
            if leaves & generated and chapter not in protected:
                deps = tuple(last) + ((tasks[-1].id,) if tasks else ())
                tasks.append(TaskSpec(f"digest:{chapter}", "digest", deps, chapter, priority=4, order=len(self.leaf_order) + order))
        return tasks

    def _chapter(self, key: str) -> Chapter:
        """A chapter's sections with text, in book order (the chapter itself when it is a leaf)."""
        assert self.graph is not None
        sections = []
        for leaf in self.graph.dfs(key):
            if not self.graph.is_leaf(leaf):
                continue
            path = section_path(self.cfg.out_dir, leaf, self.graph.nodes[leaf])
            body = read_section(path) if path is not None and path.suffix.lower() == ".md" else ""
            if body:
                sections.append(Section(leaf, self.graph.title(leaf), body))
        return Chapter(key, self.graph.title(key), tuple(sections))

    def _digest_candidates(self, chapter: Chapter) -> list[str]:
        """The terms the run already collected for the chapter: the writer's key terms of
        its sections, then the planned glossary's terms the chapter uses."""
        out: list[str] = []
        for section in chapter.sections:
            out += [str(t) for t in (self.meta.get(section.key) or {}).get("key_terms") or []]
        glossary = self.glossary
        if glossary is None:
            data = read_json(self.paths.glossary)
            try:
                glossary = Glossary.model_validate((data or {}).get("glossary") or {}) if isinstance(data, dict) else None
            except ValueError:
                glossary = None
        text = "\n".join(s.body for s in chapter.sections)
        out += [t.term for t in (glossary.terms if glossary is not None else []) if t.term and occurs_in(t.term, text)]
        return list(dict.fromkeys(t.strip() for t in out if t.strip()))[:40]

    async def task_digest(self, key: str) -> bool:
        """One chapter's summary and key terms into `out/digests.json` (`engine/digest.py`);
        False for a chapter without text (whose earlier digest is removed). In a run the task
        is optional (a failure leaves the chapter without a new digest); with `--draft-digests`
        a failure fails the run."""
        assert self.graph is not None
        chapter = self._chapter(key)
        digests = load_digests(self.cfg.out_dir)
        if not chapter.sections:
            self.sink.emit("digest", f"Chapter '{chapter.title}' has no text: no summary", level="warning", node_key=key)
            if digests.pop(key, None) is not None:
                save_digests(self.cfg.out_dir, digests, language=self.language)
            return False
        self.sink.emit("digest", f"Summarising chapter '{chapter.title}'", node_key=key)
        outcome = await draft_digest(
            self.ctx.llm, chapter, language_name=self.language_label(), document_kind=self.doc_type,
            book_title=str(self.graph.nodes[ROOT].get("title", "")), candidates=self._digest_candidates(chapter),
            defined=defined_terms(digests, besides=key, order=list(self.graph.children.get(ROOT, []))),
            judge=self.support is not None,
        )
        digests[key] = outcome.entry(chapter)
        save_digests(self.cfg.out_dir, digests, language=self.language)
        self.digest_stats[key] = outcome.stats
        terms, summary = outcome.stats["terms"], outcome.stats["summary"]
        self.sink.emit(
            "digest",
            f"Chapter '{chapter.title}': {summary['kept']} of {summary['drafted']} summary sentence(s) and "
            f"{terms['kept']} of {terms['drafted']} key term(s) kept; the rest were not supported by the chapter",
            node_key=key,
        )
        return True

    def extend_plan(self, plan: GenerationPlan) -> list[TaskSpec]:
        """Hook for document types to add tasks/dependencies to the generation plan."""
        return list(plan.tasks)

    def _fp(self, key: str) -> str:
        assert self.graph is not None
        node = self.graph.nodes[key]
        return fingerprint(node.get("title"), node.get("summary"), node.get("n_pages"), self.language, self.cfg.context_mode)

    def _glossary_fp(self) -> str:
        """The glossary depends on the whole brief: titles and summaries of the
        outline, readers, requirements and language."""
        assert self.graph is not None
        attrs = self.graph.attrs
        return fingerprint(
            # Without the per-node "Writing instructions:" a regeneration adds.
            [(self.graph.nodes[k].get("title"), strip_writing_instructions(str(self.graph.nodes[k].get("summary") or ""))) for k in self.graph.dfs()],
            attrs.get("target_readers"), attrs.get("additional_requirements"), self.language,
        )

    def _load_glossary(self) -> Glossary | None:
        data = read_json(self.paths.glossary)
        if isinstance(data, dict) and data.get("fingerprint") == self._glossary_fp():
            try:
                return Glossary.model_validate(data.get("glossary") or {})
            except ValueError:
                return None
        return None

    async def task_glossary(self) -> None:
        assert self.graph is not None
        graph = self.graph
        self.sink.emit("generate", f"Writing the {self.doc_type} glossary (terminology, notation, audience and tone)")
        values = {
            "language_name": self.language_label(),
            "document_kind": self.doc_type,
            "book_title": graph.nodes[ROOT].get("title", ""),
            "book_summary": _short(str(graph.nodes[ROOT].get("summary", "")), 2000),
            "target_readers": graph.attrs.get("target_readers", "") or "(not specified)",
            "additional_requirements": graph.attrs.get("additional_requirements", "") or "(none)",
            "outline": outline_text(graph, with_summaries="all", max_summary=160),
            "kb_overview": await self.kb_overview(f"{graph.nodes[ROOT].get('title', '')}\n{graph.nodes[ROOT].get('summary', '')}", lexical_only=False),
        }
        self.glossary = await self.agents["glossary"].run(self.ctx.llm, values)
        atomic_write_json(self.paths.glossary, {"fingerprint": self._glossary_fp(), "glossary": self.glossary.model_dump()})

    # ------------------------------------------------------ leaf helpers
    def _position(self, key: str) -> tuple[int, int]:
        return self.leaf_order.index(key) + 1, len(self.leaf_order)

    def _queries(self, key: str) -> list[str]:
        assert self.graph is not None
        node = self.graph.nodes[key]
        title = str(node.get("title", ""))
        summary = strip_writing_instructions(str(node.get("summary", "")))
        queries = [f"{title}\n{summary}".strip()]
        parent = self.graph.parent.get(key)
        focus = title
        if parent and parent != ROOT:
            focus = f"{self.graph.title(parent)}: {title}"
        if self.glossary is not None:
            text = f"{title} {summary}".casefold()
            terms = [t.term for t in self.glossary.terms if t.term and t.term.casefold() in text][:5]
            if terms:
                focus += " (" + ", ".join(terms) + ")"
        if focus != queries[0]:
            queries.append(focus)
        return queries

    async def _retrieve(self, key: str, queries: list[str]):  # noqa: ANN202
        assert self.graph is not None
        allow_web = self.cfg.retrieval.enable_web
        context = await self.retrieval.context(
            queries, kb_sources=resolve_kb_sources(self.graph, key), allow_web=allow_web,
            node_title=self.graph.title(key), node_key=key,
        )
        for item in context.items:
            if item.kind == "web" and item.cite_key not in self.web_refs:
                ref = Reference(key=item.cite_key, kind="web", title=item.title or "", url=item.url or "", rid=item.rid, doi=item.doi or "", excerpt=item.text[:120])
                self.web_refs[item.cite_key] = ref
                self.index.add(ref)
        return context

    def _neighbours(self, key: str) -> str:
        assert self.graph is not None
        graph = self.graph
        consider_prev = bool(graph.attrs.get("do_consider_previous_sections", True))
        position = self.leaf_order.index(key)
        prev_key = self.leaf_order[position - 1] if position > 0 else None
        next_key = self.leaf_order[position + 1] if position + 1 < len(self.leaf_order) else None
        parts: list[str] = []
        parent = graph.parent.get(key)
        if parent and parent != ROOT:
            parts.append(f"Part of: {graph.title(parent)} - {_short(strip_writing_instructions(str(graph.nodes[parent].get('summary', ''))), 400)}")
        for label, other in (("Previous section", prev_key), ("Next section", next_key)):
            if other is not None:
                summary = _short(strip_writing_instructions(str(graph.nodes[other].get("summary", ""))), 300)
                parts.append(f"{label} ({other} {graph.title(other)}): {summary}")
        if consider_prev and prev_key is not None:
            if self.cfg.context_mode == "chained":
                path = section_path(self.cfg.out_dir, prev_key, graph.nodes[prev_key])
                if path is not None:
                    parts.append(f"Full text of the previous section (continue from it; do not repeat it):\n<<<\n{read_section(path)[-6000:]}\n>>>")
            elif prev_key in self.snapshot:
                parts.append(f"End of the previous section, already written (connect to it; do not repeat it):\n<<<\n{read_section(self.snapshot[prev_key])[-1200:]}\n>>>")
        if consider_prev and next_key is not None and self.cfg.context_mode != "chained" and next_key in self.snapshot:
            parts.append(f"Beginning of the next section, already written (lead into it; do not cover it):\n<<<\n{read_section(self.snapshot[next_key])[:800]}\n>>>")
        return "\n".join(parts) or "(none)"

    def _outline_for(self, key: str) -> str:
        assert self.graph is not None
        if not bool(self.graph.attrs.get("do_consider_outline", True)):
            return "(outline not provided)"
        return outline_text(self.graph, focus=key)

    async def _write(self, agent: str, values: Mapping[str, Any], key: str, addendum: str | None = None) -> Any:
        """One request that writes a section's text (draft, revision, length adjustment), at the
        writer's reasoning effort. With the writer's guard on (issue #475) - an output cap
        (`writer_token_cap_base` + `writer_token_cap_per_word` x the section's target words) and/or an
        early stop at a run of whitespace (`writer_whitespace_run`) - a reply cut off or stopped there
        is not repaired but asked once more at `writer_length_fallback_effort`."""
        run = self.agents[agent].run
        effort = self.cfg.writer_reasoning_effort
        cfg = self.cfg
        if cfg.writer_token_cap_base <= 0 and cfg.writer_whitespace_run <= 0:
            return await run(self.ctx.llm, values, node_key=key, reasoning_effort=effort, addendum=addendum)
        cap: int | None = None
        if cfg.writer_token_cap_base > 0:
            words = int(values.get("target_words") or 0)
            if not words and self.graph is not None:
                words = lines_to_words(target_lines(float(self.graph.nodes[key].get("n_pages", 1.0))))
            cap = cfg.writer_token_cap_base + int(round(cfg.writer_token_cap_per_word * words))
        guard = {"max_tokens": cap, "raise_on_length": True, "abort_whitespace_run": cfg.writer_whitespace_run}
        try:
            return await run(self.ctx.llm, values, node_key=key, reasoning_effort=effort, addendum=addendum, **guard)
        except OutputLimitError as exc:
            kind = "whitespace" if isinstance(exc, WhitespaceRunError) else "capped"
            self.writer_cap_stats[kind] += 1
            fallback = cfg.writer_length_fallback_effort
            what = "ran into a run of whitespace" if kind == "whitespace" else f"reached its {cap}-token cap"
            self.sink.emit("generate", f"Section {key}: the {agent} reply {what}; asking once more at reasoning effort {fallback}",
                           level="warning", node_key=key)
        try:
            out = await run(self.ctx.llm, values, node_key=key, reasoning_effort=fallback, addendum=addendum, **guard)
        except OutputLimitError:
            self.writer_cap_stats["failed"] += 1
            raise
        self.writer_cap_stats["fell_back"] += 1
        return out

    async def _section_plan(self, key: str, values: Mapping[str, Any]) -> str | None:
        """The writer's plan for `key` (`writer_plan`): plain text, at `writer_plan_effort`; None when
        the request fails or is cut off (the draft is then written without one)."""
        names = ("language_name", "book_title", "target_readers", "additional_requirements", "outline", "neighbours",
                 "node_key", "section_title", "section_summary", "target_words", "retrieved_context")
        messages = render("book/section_plan", {n: values[n] for n in names})
        try:
            result = await self.ctx.llm.complete_text(
                messages, label="book.section_plan", node_key=key, max_tokens=PLAN_MAX_TOKENS,
                reasoning_effort=self.cfg.writer_plan_effort,
            )
        except Exception as exc:  # noqa: BLE001 - the plan is an aid: the draft goes ahead without it
            self.sink.emit("generate", f"Section {key}: no plan ({type(exc).__name__}); drafting without one", level="warning", node_key=key)
            return None
        text = (result.text or "").strip()
        if not text or result.finish_reason == "length":
            self.sink.emit("generate", f"Section {key}: the plan was empty or cut off; drafting without one", level="warning", node_key=key)
            return None
        plans = self.paths.work / "plans"
        plans.mkdir(parents=True, exist_ok=True)
        (plans / f"{key}.txt").write_text(text, encoding="utf-8")
        return text

    def _common(self, key: str) -> dict[str, Any]:
        assert self.graph is not None
        graph = self.graph
        node = graph.nodes[key]
        return {
            "language_name": self.language_label(),
            "book_title": graph.nodes[ROOT].get("title", ""),
            "target_readers": graph.attrs.get("target_readers", "") or "(not specified)",
            "glossary": glossary_text(self.glossary),
            "neighbours": self._neighbours(key),
            "node_key": key,
            "section_title": node.get("title", ""),
            "section_summary": node.get("summary", "") or "(no summary)",
            "target_words": lines_to_words(target_lines(float(node.get("n_pages", 1.0)))),
        }

    def _citation_check(self, body: str) -> str:
        bad = invalid_citations(body, self.index)
        if bad:
            return "these cited keys are NOT in the knowledge base (errors): " + ", ".join(bad[:20])
        pages = self.index.locator_problems(body)
        if pages:
            return "these cited keys name a page or slide their source does not have (errors): " + "; ".join(
                f"{key} - {problem}" for key, problem in list(pages.items())[:20]
            )
        keys = cited_keys(body, self.index)
        return f"{len(keys)} distinct cited key(s), all present in the knowledge base" if keys else "the draft cites nothing"

    def reviewer_values(self, key: str, body: str, context: str) -> dict[str, Any]:
        return {
            **self._common(key), "retrieved_context": context, "citation_check": self._citation_check(body),
            "figures": self._placed_figures(body), "section_body": body,
        }

    def _placed_figures(self, body: str) -> str:
        """The listing of the figures `body` places, as the writer was offered
        them: the reviewer and reviser judge captions against what a figure shows."""
        if self.selector is None:
            return "(none)"
        figures = [self.selector.run.get(i) for i in placed_ids(body)]
        return describe_offers([Offer(f, 0.0) for f in figures if f is not None])

    def writer_values(self, key: str, context: str) -> dict[str, Any]:
        assert self.graph is not None
        graph = self.graph
        return {
            **self._common(key),
            "book_summary": _short(str(graph.nodes[ROOT].get("summary", "")), 1500),
            "additional_requirements": graph.attrs.get("additional_requirements", "") or "(none)",
            "equation_guidance": equation_guidance(graph.attrs.get("equation_frequency_level", 3)),
            "outline": self._outline_for(key),
            "heading_rule": heading_rule(graph, key, allow=self.cfg.body_headings),
            "retrieved_context": context,
            "figures": self.figure_offers.get(key, "(none)"),
            "figure_limit": self.figure_limits.get(key, figures_for_pages(float(graph.nodes[key].get("n_pages", 1.0)))),
        }

    async def _offer_figures(self, key: str, items: list[Any], queries: list[str]) -> list[str]:
        """Reserve figures for `key` and fill its prompt block; the ids offered."""
        if self.selector is None or self.graph is None:
            return []
        pages = float(self.graph.nodes[key].get("n_pages", 1.0))
        # Every figure goes to the section it fits best among those this run drafts (a resume or a
        # one-section run compares only those: a finished section keeps what it placed).
        drafted = [t.node_key for t in self.scheduler.tasks.values() if t.kind == "draft" and t.node_key]
        await self.selector.plan({k: (self._queries(k)[0], self._figure_scope(k)) for k in drafted})
        # One spare offer beyond what the section may place, so the writer can skip one that does not fit.
        offers = await self.selector.offer(
            key, items, queries, accept=self._figure_scope(key), limit=figures_for_pages(pages) + 1, ceiling=figure_ceiling(pages) + 1,
        )
        self.figure_limits[key] = figure_limit(pages, offers)
        self.figure_offers[key] = describe_offers(offers)
        return [o.figure.id for o in offers]

    async def _place_referenced_figures(self, key: str, body: str, offered: list[str]) -> str:
        """Place the offered figures the draft refers to (`[fig:<id>]`) but does
        not place: the writer meant to show them (issue #264: 4 of 34 intended
        placements in three measured books were lost so, and the reference
        removed from the prose with them). Their captions, in the book's
        language, come from one short request; without them the references
        are dropped as before."""
        if self.selector is None:
            return body
        elsewhere = self.selector.placed_elsewhere(key)
        placed = set(placed_ids(body)) | elsewhere
        missing = [f for f in dict.fromkeys(references(body)) if f in offered and f not in placed and referring_paragraph(body, f)]
        # Never past what the section may place (the writer's limit), first referred to first;
        # only placements `_check_figures` will keep count.
        limit = self.figure_limits.get(key, figures_for_pages(float(self.graph.nodes[key].get("n_pages", 1.0))) if self.graph else 1)
        room = limit - len([f for f in placed_ids(body) if f in offered and f not in elsewhere])
        missing = missing[: max(0, room)]
        figures = [f for f in (self.selector.run.get(i) for i in missing) if f is not None]
        if not figures:
            return body
        listing = "\n\n".join(
            f"{describe_offers([Offer(f, 0.0)])}\n  Paragraph that refers to it:\n  <<<\n  {referring_paragraph(body, f.id)}\n  >>>" for f in figures
        )
        values = {"language_name": self.language_label(), "section_title": self.graph.title(key) if self.graph else key, "figures": listing}
        try:
            out = await self.agents["figure_captions"].run(self.ctx.llm, values, node_key=key)
        except Exception as exc:  # noqa: BLE001 - the draft stands without them
            self.sink.emit("generate", f"Section {key}: figures referred to but not placed stay out ({str(exc)[:200]})", level="warning", node_key=key)
            return body
        captions = {c.id.strip("[]` ").removeprefix("fig:"): c.caption for c in out.captions}
        placed_now = place_after_references(body, {f.id: captions[f.id] for f in figures if f.id in captions})
        added = [f.id for f in figures if f.id in placed_ids(placed_now)]
        if added:
            self.sink.emit("generate", f"Section {key}: placed figure(s) the draft only referred to: {', '.join(added)}", level="debug", node_key=key)
        if len(added) < len(figures):
            left = ", ".join(f.id for f in figures if f.id not in added)
            self.sink.emit("generate", f"Section {key}: no caption for figure(s) referred to but not placed, left out: {left}", level="warning", node_key=key)
        return placed_now

    def _within_figure_limit(self, key: str, body: str) -> str:
        """The draft's first placements up to the section's limit; later ones (and
        references to them) go, so a short section never becomes a gallery."""
        limit = self.figure_limits.get(key)
        placed = placed_ids(body)
        if limit is None or len(placed) <= limit:
            return body
        self.sink.emit("generate", f"Section {key}: {len(placed) - limit} figure(s) past its limit of {limit} left out", level="debug", node_key=key)
        return self._check_figures(key, body, set(placed[:limit]))

    def _figure_scope(self, key: str) -> Callable[[str], bool] | None:
        """The sources `key` may take figures from (its KB scope); None for all."""
        assert self.graph is not None
        scope = resolve_kb_sources(self.graph, key)
        return make_source_filter(self.cfg.kb_dir, scope) if (scope is not None and self.cfg.kb_dir is not None) else None

    def _placed_by_leaf(self) -> dict[str, list[str]]:
        """Figures each leaf places now: its section file, or for a leaf this
        run is still writing, its latest saved intermediate text (a resumed
        draft keeps the figures it placed)."""
        out: dict[str, list[str]] = {}
        if self.graph is None:
            return out
        for key in self.graph.leaves():
            body = ""
            stage = self.work.last_stage(key, self._fp(key), STAGES) if key not in self.finished else None
            data = self.work.load(key, stage, self._fp(key)) if stage else None
            if data is not None:
                body = str(data.get("body") or "")
            else:
                path = section_path(self.cfg.out_dir, key, self.graph.nodes[key])
                body = read_section(path) if path is not None else ""
            ids = placed_ids(body)
            if ids:
                out[key] = ids
        return out

    def _check_figures(self, key: str, body: str, allowed: set[str]) -> str:
        """Keep only figure markers this section may have (see `check_figures`)."""
        if "fig:" not in body:
            return body
        if self.selector is not None:
            placed_elsewhere = self.selector.placed_elsewhere(key)
        else:  # figures were not collected in this run (e.g. a resume with only extra passes)
            placed_elsewhere = {f for other, ids in self._placed_by_leaf().items() if other != key for f in ids}
        # Two sections may both have been offered a figure (see `FigureSelector`): the first
        # saved text places it, a later one keeps only its references to it.
        result = check_figures(body, allowed - placed_elsewhere, placed_elsewhere=placed_elsewhere)
        if result.removed:
            self.sink.emit("generate", f"Section {key}: dropped figure marker(s) not offered to it: {', '.join(result.removed[:5])}", level="debug", node_key=key)
        return result.body

    async def _quotes(self, key: str, context: str) -> str:
        """A5: the quotes `key` is written from - selected by an agent, kept only where they stand
        verbatim in what their key names - formatted for the writer."""
        if not context.strip():
            return "(none)"
        wanted = load_prompt(self.agents["quotes"].prompt_id).required
        values = {k: v for k, v in self.writer_values(key, context).items() if k in wanted}
        selection = await self.agents["quotes"].run(self.ctx.llm, values, node_key=key)
        checked = check_quotes(selection.quotes, Excerpts(context, self.retrieval.kb))
        # Kept for the comparison with today's loop (engine-private, never uploaded).
        atomic_write_json(self.paths.work / "quotes" / f"{key}.json", checked.to_json())
        self.sink.emit(
            "generate", f"Section {key}: {len(checked.kept)} of {len(selection.quotes)} quote(s) stand verbatim in their sources",
            level="debug", node_key=key, payload={"kept": len(checked.kept), "proposed": len(selection.quotes)},
        )
        return format_quotes(checked.kept)

    async def _review_body(self, key: str, body: str, context: str) -> SectionReview:
        review = await self.agents["reviewer"].run(
            self.ctx.llm, self.reviewer_values(key, body, context), node_key=key, reasoning_effort=self.cfg.reviewer_reasoning_effort,
        )
        return self._without_idle_issues(key, review)

    def _without_idle_issues(self, key: str, review: SectionReview) -> SectionReview:
        """Issue #372: the review without issues whose required fix is no change (each would be a card
        with nothing to do). A literal replacement or a grounding or citation issue is never dropped. The
        verdict changes only when a dropped issue was serious and no serious one is left."""
        idle = [i for i in review.issues if _idle(i)]
        if not idle:
            return review
        kept = [i for i in review.issues if not _idle(i)]
        self._log_idle(key, idle)
        flip = any(i.severity in SERIOUS for i in idle) and not any(i.severity in SERIOUS for i in kept)
        return review.model_copy(update={"issues": kept, "ok_to_keep": review.ok_to_keep or flip})

    def _log_idle(self, key: str | None, idle: list[Any]) -> None:
        where = f"Section {key}" if key else "Consistency pass"
        self.sink.emit(
            "generate", f"{where}: dropped {len(idle)} issue(s) whose fix is no change: "
            + "; ".join(_short(i.required_fix, 120) for i in idle), level="debug", node_key=key,
        )

    async def _verify_body(
        self, key: str, body: str, before: str, context: str, previous: SectionReview, *, dropped: list[str],
    ) -> tuple[SectionReview, SectionVerification]:
        """The re-review after a revision of `before` into `body`: the previous
        issues checked one by one, plus only serious problems the revision
        introduced - it is shown what the revision removed, so content the
        brief needs that went with a fix is found (issue #249), and the keys it
        invented, which `body` no longer cites (`dropped`, issue #319)."""
        issues = [
            {"id": number, **{k: v for k, v in issue.items() if k in {"type", "severity", "description", "required_fix", "quote"} and v}}
            for number, issue in enumerate(previous.for_reviser()["issues"], start=1)
        ]
        citation_check = self._citation_check(body)
        if dropped:
            citation_check += (
                f"; the revision cited {len(dropped)} key(s) that are not in the knowledge base ({', '.join(dropped[:10])}): "
                "they were removed from the revised text, so the statements they followed have no citation now - judge them "
                "under the previous issues they answered, not as new problems"
            )
        values = {
            **self._common(key), "document_kind": self.doc_type, "retrieved_context": context,
            "citation_check": citation_check, "figures": self._placed_figures(body),
            "previous_issues": dumps(issues), "removed": removed_sentences(before, body), "section_body": body,
        }
        # The citation re-check runs beside the verifier.
        support = asyncio.ensure_future(self._unsupported(key, body, context))
        try:
            verification = await self.agents["verifier"].run(
                self.ctx.llm, values, node_key=key, reasoning_effort=self.cfg.reviewer_reasoning_effort,
            )
        except BaseException:
            support.cancel()
            await asyncio.gather(support, return_exceptions=True)
            raise
        checked = await support
        if checked is not None:
            # The engine's own re-check decides the citation issues, and finds the ones the revision made.
            verification = reconcile_support(previous, verification, checked, body, self.index)
        unchecked = sorted({n for n in range(1, len(issues) + 1)} - {c.id for c in verification.checks})
        if unchecked:  # kept open; seen here so a verifier that skips issues is noticed
            self.sink.emit("generate", f"Section {key}: the verifier gave no verdict on issue(s) {unchecked}; kept open", level="debug", node_key=key)
        idle = [i for i in verification.new_issues if _idle(i)]
        if idle:  # issue #372, as for the reviewer's issues
            self._log_idle(key, idle)
            verification = verification.model_copy(update={"new_issues": [i for i in verification.new_issues if not _idle(i)]})
        return verification.to_review(previous, body), verification

    def _work(self, key: str, stage: str) -> dict[str, Any]:
        data = self.work.load(key, stage, self._fp(key))
        if data is None:
            raise EngineError(f"missing intermediate result '{stage}' for section {key}")
        return data

    # ------------------------------------------------------- leaf stages
    async def task_draft(self, key: str) -> None:
        assert self.graph is not None
        graph = self.graph
        node = graph.nodes[key]
        position, total = self._position(key)
        self.sink.emit("generate", f"{position}/{total} Starting section '{node.get('title', '')}'", node_key=key)
        for stale in (self.paths.review(key), self.paths.review(key, revised=True)):
            if stale.exists():
                stale.unlink()
        self.rounds.reset(key)
        queries = self._queries(key)
        retrieved = await self._retrieve(key, queries)
        offered = await self._offer_figures(key, retrieved.items, queries)
        values = self.writer_values(key, retrieved.text or "(none)")
        writer = "writer"
        if self.cfg.write_from_quotes and self.doc_type == "book":
            values = {**{k: v for k, v in values.items() if k != "retrieved_context"}, "quotes": await self._quotes(key, retrieved.text or "")}
            writer = "writer_quotes"
        plan = await self._section_plan(key, values) if self.cfg.writer_plan and writer == "writer" else None
        addendum = f"Your plan for this section (follow it; cite as it says):\n{plan}" if plan else None
        draft = await self._write(writer, values, key, addendum=addendum)
        body = clean_body(draft.body_markdown, str(node.get("title", "")), graph, key, self.index, language=self.language, allow_headings=self.cfg.body_headings)
        body = await self._place_referenced_figures(key, body, offered)
        body = self._check_figures(key, body, set(offered))
        body = self._within_figure_limit(key, body)
        if not body.strip():
            raise EngineError(f"the writer returned an empty section for {key}")
        text = LeafText(body, summary=draft.summary, key_terms=list(draft.key_terms), context=retrieved.text or "(none)")
        self.work.save(key, "draft", self._fp(key), text.to_work())
        self.versions.start(key, self._fp(key), text.to_work())
        if self.selector is not None:
            # Later stages only keep what the draft placed: the rest is free for other sections now.
            self.selector.release(key, keep=set(placed_ids(body)))

    # Every stage after the draft only reworks existing text: it runs through
    # `task_late_stage`/`_run_pass` (`engine/pipeline/passes.py`), so a failed
    # pass leaves the last good text in place instead of an empty section.
    def late_passes(self) -> dict[str, Any]:
        """Stage kind -> pass coroutine `(key, LeafText) -> None`."""
        return {
            "review": self._pass_review, "revise": self._pass_revise, "length": self._pass_length, "polish": self._pass_polish,
        }

    async def task_late_stage(self, stage: str, key: str) -> None:
        position = STAGES.index(stage)
        text = LeafText.from_work(self._work(key, STAGES[position - 1]))
        await self._run_pass(key, stage, text, lambda t: self.late_passes()[stage](key, t))
        if position == len(STAGES) - 1:
            await self._finish_leaf(key, text)
        else:
            self.work.save(key, stage, self._fp(key), text.to_work())
            if self.selector is not None:
                # A pass may have dropped a figure: it is free for other sections again.
                self.selector.release(key, keep=set(placed_ids(text.body)))

    async def _run_pass(self, key: str, name: str, text: LeafText, apply: Any) -> BaseException | None:
        """The one place a late pass runs (see `passes.run_pass`); a failure
        is reported as a warning and the section keeps its last good text."""
        error = await run_pass(name, text, apply, reraise=self._fails_fast)
        if error is not None:
            where = f"section '{self.graph.title(key)}' ({key})" if self.graph else key
            self.sink.emit(
                "generate", f"{name} failed for {where}; keeping the previous text: {str(error)[:300]}",
                level="warning", node_key=key,
            )
        return error

    async def _pass_review(self, key: str, text: LeafText) -> None:
        # The citation check runs beside the reviewer; its findings join the review as issues.
        support = asyncio.ensure_future(self._unsupported(key, text.body, text.context))
        try:
            review = await self._review_body(key, text.body, text.context)
        except BaseException:
            support.cancel()
            await asyncio.gather(support, return_exceptions=True)
            raise
        checked = await support
        if checked is not None and checked.findings:
            review = with_support_issues(review, checked.findings, text.body, self.index)
        atomic_write_json(self.paths.review(key), review.model_dump())
        text.review = review.model_dump()
        self.versions.record(key, "draft", review=text.review, context=text.context)

    async def _pass_revise(self, key: str, text: LeafText) -> None:
        assert self.graph is not None
        if text.review is None:  # the review pass failed: nothing to act on
            return
        review = SectionReview.model_validate(text.review)
        self.versions.drop_rounds(key, after=text.rounds)
        self.rounds.drop_after(key, text.rounds)
        undone: list[ReviewIssue] = []  # what the last round broke, when the loop undid it
        while review.needs_revision and text.rounds < MAX_REVISION_ROUNDS:
            if text.rounds and not (self.cfg.extended_reviews or review.must_fix):
                break  # default loop: another round only for what must not stay (issue #249)
            text.rounds += 1
            if review.retrieval_queries and not undone:  # a redo of an undone round has its excerpts
                extra = await self._retrieve(key, review.retrieval_queries[:3])
                if extra.text:
                    text.context = _merge_context(text.context, extra.text, self.cfg.retrieval.max_chars_total * 2)
            label = f"round{text.rounds}"
            # A2b: unsupported citations repaired where the evidence allows, before the reviser. The
            # round's `before` is the repaired text (an undone round reverts to it); the repairs carry
            # their own before and after.
            review, repairs = await self._repair_support(key, text, review)
            before, summary_before = text.body, text.summary
            if repairs and not review.issues:
                # Nothing left to revise: the text stays as repaired, the section's summary as it was.
                body, summary, report = text.body, "", None
            else:
                body, summary, report = await self._revise_body(key, text, review, avoid=undone)
            body = _keep_figures(before, body, review)
            body = self._check_figures(
                key,
                clean_body(body, self.graph.title(key), self.graph, key, self.index, language=self.language, allow_headings=self.cfg.body_headings),
                set(placed_ids(text.body)),
            )
            # The writer's output is checked by the review that follows it; a revision's is checked
            # by the verifier only, so a key it invents (a model with no excerpts copies the prompt's
            # example) never stays in the text (issue #319). Keys `before` had are the review's to judge.
            body, dropped = strip_new_invalid_citations(body, before, self.index)
            if not text.offer(body, summary):
                dropped = []  # the revision was not taken: nothing was removed from the text
            if dropped:
                self.sink.emit(
                    "generate", f"Section {key}: the revision cited {len(dropped)} key(s) that are not in the knowledge base; "
                    f"removed: {', '.join(dropped[:10])}", level="warning", node_key=key,
                )
            self.versions.record(key, label, body=text.body, context=text.context, operations=report)
            answered = review
            try:
                review, verification = await self._verify_body(key, text.body, before, text.context, answered, dropped=dropped)
            except BaseException:
                # An unverified revision is not kept either: the pass fails with the text before it.
                text.body, text.summary = before, summary_before
                self.versions.record(key, label, kept=False)
                raise
            undone = made_worse(answered, verification, before)
            kept = not undone
            record = round_record(
                text.rounds, before, text.body, summary or ("Unsupported citations repaired." if repairs else ""),
                answered, verification, kept=kept, dropped_citations=dropped,
            )
            # A repair is recorded as standing only while its sentence is in the text the round leaves
            # (the reviser may rewrite it again; an undone round reverts to the repaired `before`).
            final = before if undone else text.body
            record["issues"].extend(repair_entries(repairs, before, final, first=len(record["issues"]) + 1))
            self.rounds.record(key, record)
            # The version log keeps what the round wrote with the verifier's review of it.
            self.versions.record(key, label, review=review.model_dump(), kept=kept)
            if undone:
                self.sink.emit(
                    "generate", f"Section {key}: revision round {text.rounds} fixed none of its serious issues and introduced "
                    f"{len(undone)} serious problem(s); kept the text before it", level="warning", node_key=key,
                )
                text.body, text.summary, review = before, summary_before, answered
            text.review = review.model_dump()
            atomic_write_json(self.paths.review(key, revised=True), {**text.review, "revision_rounds": text.rounds})

    async def _repair_support(self, key: str, text: LeafText, review: SectionReview) -> tuple[SectionReview, list[Repair]]:
        """A2b (`engine.pipeline.repair`): the review's unsupported citations,
        repaired where the evidence allows - re-cited to an excerpt of the
        project's sources the check finds states the sentence, else the
        sentence rewritten to what its cited excerpt states. Returns the review
        without the repaired sentences' issues (the reviser answers the rest as
        before) and what was repaired; `text` holds the repaired body. A repair
        that fails leaves the text and the review as they were."""
        if self.support is None or not self.cfg.citation_repair or self.graph is None:
            return review, []
        if not any(issue.type == UNSUPPORTED_CITATION for issue in review.issues):
            return review, []
        checked = await self._unsupported(key, text.body, text.context)  # cached verdicts: no request (stage 2 may re-ask an unanswered pair)
        if checked is None or not checked.findings:
            return review, []
        # Only the sentences the review raised as unsupported citations: a finding a reviewer's own
        # grounding issue covers stays the reviser's.
        raised = {i.quote.strip() for i in review.issues if i.type == UNSUPPORTED_CITATION}
        findings = [f for f in checked.findings if text.body[f.sentence.start:f.sentence.end].strip() in raised]
        if not findings:
            return review, []
        scope = resolve_kb_sources(self.graph, key)

        async def search(sentence: str) -> list[Candidate]:
            context = await self.retrieval.context([sentence], kb_sources=scope, allow_web=False, node_title=self.graph.title(key), node_key=key)
            return [Candidate(item.cite_key, item.text, item.title or "") for item in context.items if item.kind == "kb" and item.cite_key]

        async def rewrite(span: str, excerpt: str) -> str:
            out = await self.agents["citation_rewrite"].run(
                self.ctx.llm, {"language_name": self.language_label(), "sentence": span, "excerpt": excerpt}, node_key=key,
            )
            return out.sentence

        async def faithful(original: str, rewritten: str) -> bool:
            out = await self.agents["rewrite_faithful"].run(self.ctx.llm, {"original": original, "rewritten": rewritten}, node_key=key)
            return out.kind.strip().lower() in ("narrowed", "corrected")

        try:
            body, repairs = await repair_findings(
                text.body, findings, context=text.context, index=self.index, kb=self.retrieval.kb, llm=self.ctx.llm,
                search=search, rewrite=rewrite if self.cfg.citation_rewrite else None, faithful=faithful,
                remember=self.support.remember_verdict, model=self.support.model, reasoning_effort=self.support.reasoning_effort, node_key=key,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed repair leaves the issues to the reviser
            self.raise_if_fail_fast(exc)
            self.sink.emit("generate", f"Section {key}: repairing unsupported citations failed ({_brief(exc)})", level="warning", node_key=key)
            return review, []
        done = [r for r in repairs if r.outcome != "left"]
        original = text.body
        if done and not text.offer(body):
            done = []
        for r in repairs:
            stat = r.outcome if r in done else "repair_left"
            self.support.stats[stat] = self.support.stats.get(stat, 0) + 1
        if not done:
            return review, []
        # The check's issue quotes the sentence (`support_issue`); a repair's range may also hold a
        # marker after its full stop.
        sentence = {r: original[r.finding.sentence.start:r.finding.sentence.end].strip() for r in done}
        done_quotes = set(sentence.values())
        repaired = {r.before.strip(): r.after for r in done}
        kept_issues = []
        for i in review.issues:
            if i.type == UNSUPPORTED_CITATION and i.quote.strip() in done_quotes:
                continue
            # Another issue quoting a repaired sentence quotes the text as it now stands.
            quote = i.quote
            for old, new in repaired.items():
                if old and old in quote:
                    quote = quote.replace(old, new)
            kept_issues.append(i if quote == i.quote else i.model_copy(update={"quote": quote}))
        self.sink.emit(
            "generate", f"Section {key}: {sum(r.outcome == 'recited' for r in done)} unsupported citation(s) re-cited, "
            f"{sum(r.outcome == 'rewritten' for r in done)} sentence(s) rewritten to their excerpt", node_key=key,
        )
        issued = {i.quote.strip(): i for i in review.issues if i.type == UNSUPPORTED_CITATION}
        return review.model_copy(update={"issues": kept_issues}), [dataclasses.replace(r, issue=issued.get(sentence[r])) for r in done]

    async def _revise_body(
        self, key: str, text: LeafText, review: SectionReview, *, avoid: list[ReviewIssue],
    ) -> tuple[str, str, dict[str, Any] | None]:
        """One revision of `text` answering `review`: the whole text rewritten
        (the default), or with AUTOGENBOOK_REVISION_MODE=targeted paragraph
        operations (`engine.pipeline.targeted`) - rewritten whole after all for
        a section that cannot be masked, or when the operations would
        restructure most of it or none applies. Returns the new
        body, its summary and the operations report (None: a whole rewrite).
        `avoid`: what an undone attempt at the same review introduced, so the
        redo is told not to do it again (issue #319)."""
        assert self.graph is not None
        brief = review.for_reviser()
        if avoid:
            brief["an_earlier_revision_was_undone_for_introducing"] = [
                {k: v for k, v in issue.model_dump().items() if k in {"type", "severity", "description"} and v} for issue in avoid
            ]
        values = {
            **self._common(key),
            "document_kind": self.doc_type,
            "heading_rule": heading_rule(self.graph, key, allow=self.cfg.body_headings),
            "retrieved_context": text.context,
            "review_json": dumps(brief),
            "figures": self._placed_figures(text.body),
            "section_body": text.body,
        }
        report: dict[str, Any] | None = None
        if self.cfg.revision_mode == "targeted":
            try:
                masked = mask_section(text.body, self.index)
            except MaskError:
                masked = None
            if masked is not None:
                out = await self._write("reviser_targeted", {**values, "section_body": numbered(masked), "protected": legend(masked, self.index)}, key)
                plan = plan_operations(text.body, out.operations, self.index)
                report = plan.report()
                if plan.rejected:
                    self.sink.emit(
                        "generate", f"Section {key}: {len(plan.rejected)} revision operation(s) refused "
                        f"({', '.join(sorted({r.reason for r in plan.rejected}))})", level="debug", node_key=key,
                    )
                # A whole rewrite instead: when the operations would restructure most of the section,
                # or when none of them applied (the round would be spent on an unchanged text).
                if plan.accepted and plan.changed_share <= FULL_REWRITE_SHARE:
                    return plan.text, out.summary, report
                report["fallback"] = "full_rewrite" if plan.accepted else "nothing_applied"
        revision = await self._write("reviser", values, key)
        return revision.body_markdown, revision.summary, report

    async def _pass_length(self, key: str, text: LeafText) -> None:
        assert self.graph is not None
        node = self.graph.nodes[key]
        target = target_lines(float(node.get("n_pages", 1.0)))
        low, high = round(target * (1 - LENGTH_TOLERANCE)), round(target * (1 + LENGTH_TOLERANCE))
        for _pass in range(MAX_LENGTH_PASSES):
            body = text.body
            actual = effective_lines(body)
            if low <= actual <= high:
                break
            values = {
                "language_name": self.language_label(),
                "document_kind": self.doc_type,
                "node_key": key,
                "section_title": node.get("title", ""),
                "direction": "Shorten" if actual > high else "Expand",
                "target_words": lines_to_words(target),
                "min_words": lines_to_words(low),
                "max_words": lines_to_words(high),
                "current_words": word_count(body),
                "heading_rule": heading_rule(self.graph, key, allow=self.cfg.body_headings),
                "section_body": body,
            }
            adjusted = await self._write("length", values, key)
            candidate = clean_body(adjusted.body_markdown, str(node.get("title", "")), self.graph, key, self.index, language=self.language, allow_headings=self.cfg.body_headings)
            candidate = self._check_figures(key, _keep_figures(body, candidate), set(placed_ids(body)))
            if not (abs(effective_lines(candidate) - target) < abs(actual - target) and text.offer(candidate)):
                break

    async def _finish_leaf(self, key: str, text: LeafText) -> None:
        assert self.graph is not None
        body = self._drop_invalid_citations(key, text.body)
        # Before the section file: a section file on disk is a finished leaf to a resume.
        await self._flag_unsupported(key, body, text.context)
        self._record_citations(key, body, text.context)
        path = self.paths.section(key)
        atomic_write_text(path, body.rstrip() + "\n")
        self._anchor_reviews(key)
        self.graph.nodes[key]["content_file_path"] = str(path.resolve())
        self.graph.save(self.paths.graph)
        figures = placed_ids(body)
        if self.selector is not None:
            self.selector.release(key, keep=set(figures))
        meta: dict[str, Any] = {
            "summary": text.summary, "key_terms": text.key_terms[:20], "citations": cited_keys(body, self.index)[:20], "figures": figures,
        }
        if text.skipped:
            meta["skipped_passes"] = list(text.skipped)
        self.meta.set(key, meta)
        self.work.clear(key)
        self.finished.append(key)
        position, total = self._position(key)
        self.sink.emit("generate", f"{position}/{total} Generated section '{self.graph.title(key)}'", node_key=key)

    async def _unsupported(self, key: str, body: str, context: str, known: dict[tuple[str, str], str] | None = None) -> Checked | None:
        """The citations of `body` whose excerpt does not state their sentence
        (`engine.pipeline.support`); None when the check is off or failed (a
        failed check never fails the pass it runs in: the section is written
        unchecked and the run says so)."""
        if self.support is None:
            return None
        try:
            return await self.support.unsupported(
                body, context, self.index, self.retrieval.kb, llm=self.ctx.llm, node_key=key, known=known,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - see the docstring
            self.raise_if_fail_fast(exc)
            if getattr(self, "_strict_check", False):
                raise
            self.sink.emit("generate", f"Section {key}: the citation check failed; citations not checked ({_brief(exc)})", level="warning", node_key=key)
            return None

    async def _flag_unsupported(self, key: str, body: str, context: str, known: dict[tuple[str, str], str] | None = None) -> None:
        """The finished text's citation issues, as its review lists them: one
        per sentence whose cited excerpt does not state it, so no such
        citation reaches the section unflagged (a length or polish pass after
        the loop, or a consistency patch after the leaf, may have changed or
        added one). Replaces the check's earlier issues in the review; leaves
        everything else. The run's counts are per section, so a section
        checked again replaces its own."""
        checked = await self._unsupported(key, body, context, known)
        if checked is None:
            return
        findings = checked.findings
        revised, draft = read_json(self.paths.review(key, revised=True)), read_json(self.paths.review(key))
        base = revised if isinstance(revised, dict) else draft if isinstance(draft, dict) else None
        if base is None and not findings:
            return
        updated, still_open, uncited = replace_support_issues(base or {"ok_to_keep": True, "issues": []}, checked, body, self.index)
        if updated != base:
            atomic_write_json(self.paths.review(key, revised=True), updated)
        assert self.support is not None  # findings come only from the check
        self._left_open[key] = (still_open, uncited)
        self.support.stats["flagged"] = sum(n for n, _u in self._left_open.values())
        self.support.stats["uncited"] = sum(u for _n, u in self._left_open.values())
        if still_open:
            self.sink.emit(
                "generate", f"Section {key}: {still_open} cited sentence(s) whose excerpt does not state them; flagged for review",
                level="warning", node_key=key,
            )
        if uncited:
            self.sink.emit(
                "generate", f"Section {key}: {uncited} sentence(s) whose unsupported citation the revision removed; flagged for review",
                level="warning", node_key=key,
            )

    def _record_citations(self, key: str, body: str, context: str, known: dict[tuple[str, str], str] | None = None) -> None:
        """`section_citations/<key>.json` (issue #367): the excerpt and the
        check's verdict behind each citation of the finished text. Written
        before the section file, like its review: a deliverable the web app
        reads, so a failed write fails the section."""
        records = citation_records(body, context, self.index, self.retrieval.kb, self.support, known)
        path = self.paths.citation_record(key)
        if not records:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {"version": 1, "citations": records})

    def _drop_invalid_citations(self, key: str, body: str) -> str:
        pages = self.index.locator_problems(body)
        if pages:
            self.sink.emit(
                "generate", f"Section {key}: {len(pages)} citation(s) name a page or slide their source does not have; "
                f"cited without it: {'; '.join(sorted(set(pages.values())))}", level="warning", node_key=key,
            )
        bad = invalid_citations(body, self.index)
        if not bad:
            return body
        self._merge_review_issues(key, [{
            "type": "citation", "severity": "major",
            "description": f"Removed citations of keys that are not in the knowledge base: {', '.join(bad[:10])}",
            "required_fix": "Support the affected statements with retrieved sources or rephrase them cautiously.",
        }])
        self.sink.emit("generate", f"Section {key}: removed {len(bad)} citation(s) of unknown keys", level="warning", node_key=key)
        return strip_citations(body, bad, self.index)

    def _anchor_reviews(self, key: str) -> None:
        """Resolve each issue's `quote` against the section text exactly as it
        now lies on disk and write `start`/`end` (code points; the API reads
        the whole file as `content_markdown`). Called after every write of
        `sections/<key>.md`, so offsets never refer to an earlier draft: a
        quote that no longer occurs gets null offsets, never stale ones."""
        reviews = []
        for revised in (False, True):
            review_path = self.paths.review(key, revised=revised)
            data = read_json(review_path)
            if isinstance(data, dict):
                reviews.append((review_path, data))
        if not reviews:
            return
        path = self.paths.section(key)
        try:
            # exactly what `graph_import` stores: universal newlines, UTF-8
            text: str | None = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = None  # unreadable (e.g. a locked file that is not UTF-8): no offsets
        for review_path, data in reviews:
            touched = False
            for issue in data.get("issues") or []:
                if not isinstance(issue, dict):
                    continue
                quote = issue.get("quote")
                if not (isinstance(quote, str) and quote.strip()):
                    if issue.get("start") is not None or issue.get("end") is not None:
                        issue["start"] = issue["end"] = None  # never keep offsets of another text
                        touched = True
                    continue
                anchor = resolve_quote(text, quote) if text is not None else {"start": None}
                touched = True
                if anchor["start"] is None:
                    issue["start"] = issue["end"] = None
                    continue
                # The quote becomes the text actually matched, so that
                # text[start:end] == quote. A literal replacement pair is kept
                # only if it still applies to that text.
                matched = anchor["quote"]
                source = str(issue.get("replace_from") or "")
                if source and source not in matched:
                    inner = resolve_quote(matched, source, fuzzy=False)
                    if inner["start"] is None:
                        issue["replace_from"] = issue["replace_to"] = ""
                    else:
                        issue["replace_from"] = inner["quote"]
                issue["quote"], issue["start"], issue["end"] = matched, anchor["start"], anchor["end"]
            if touched:
                atomic_write_json(review_path, data)

    def _merge_review_issues(self, key: str, issues: list[dict[str, Any]], **extra: Any) -> None:
        base = read_json(self.paths.review(key, revised=True)) or read_json(self.paths.review(key)) or {"ok_to_keep": True, "issues": []}
        if not isinstance(base, dict):
            base = {"ok_to_keep": True, "issues": []}
        base["issues"] = list(base.get("issues") or []) + issues
        base.update(extra)
        atomic_write_json(self.paths.review(key, revised=True), base)

    # ------------------------------------------------------------- polish
    async def _pass_polish(self, key: str, text: LeafText) -> None:
        """The copy-edit pass (`engine.polish`): validated minimal edits only,
        logged in `section_polish/<key>.json`. Off: nothing happens."""
        if self.polish_on:
            await self._polish_into(key, text, "section")

    async def _polish_into(self, key: str, text: LeafText, stage: str) -> None:
        settings = self.cfg.polish
        outcome = await copyedit(
            text.body, language=self.language, variant=self.variant, llm=self.ctx.llm, models=settings.models,
            glossary=glossary_text(self.glossary, 2500), index=self.index, reasoning_effort=settings.reasoning_effort,
            max_tokens=settings.max_tokens, chunk_words=settings.chunk_words, node_key=key,
        )
        self._record_polish(key, outcome, stage)
        if outcome.all_failed:  # nothing was checked: a failed pass, reported as one (`run_pass`)
            raise outcome.errors[0]
        text.offer(outcome.text)
        if stage == "section":
            self.polish_stats["sections"] += 1
            assert self.graph is not None
            self.sink.emit(
                "generate", f"Polished section '{self.graph.title(key)}': {len(outcome.plan.accepted)} correction(s)",
                node_key=key,
            )

    def _record_polish(self, key: str, outcome: PolishOutcome, stage: str) -> None:
        """Append this pass to `section_polish/<key>.json` (`passes`: the
        section's own pass, then any after a consistency patch; hunk offsets
        refer to the text that pass saw)."""
        path = self.paths.polish_report(key)
        previous = read_json(path) if stage != "section" else None
        passes = list(previous.get("passes") or []) if isinstance(previous, dict) else []
        report = outcome.report()
        passes.append({"stage": stage, **report})
        atomic_write_json(path, {"passes": passes})
        self.polish_stats["applied"] += len(report["applied"])
        self.polish_stats["rejected"] += len(report["rejected"])
        self.polish_stats["failed_chunks"] += len(outcome.failed_chunks)

    # -------------------------------------------------------- consistency
    async def task_consistency(self) -> None:
        assert self.graph is not None
        graph = self.graph
        overview: list[str] = []
        per_item = max(250, min(700, 60000 // max(1, len(self.leaf_order))))
        for key in self.leaf_order:
            path = section_path(self.cfg.out_dir, key, graph.nodes[key])
            if path is None:
                continue
            body = read_section(path)
            meta = self.meta.get(key) or {}
            summary = meta.get("summary") or strip_writing_instructions(str(graph.nodes[key].get("summary", "")))
            terms = ", ".join((meta.get("key_terms") or [])[:8])
            cites = ", ".join(cited_keys(body, self.index)[:8])
            flat = " ".join(body.split())
            entry = (
                f"[{key}] {graph.title(key)}\n  summary: {_short(summary, per_item // 2)}\n  terms: {terms or '-'}\n"
                f"  cites: {cites or '-'}\n  opening: {_short(flat[:400], per_item // 4)}\n  closing: {_short(flat[-400:], per_item // 4)}"
            )
            overview.append(entry)
        patchable = [k for k in self.plan.generated if k not in self.locked and k in self.finished] if self.plan else []
        max_patches = self.cfg.max_consistency_patches
        self.sink.emit("generate", f"Consistency pass over {len(overview)} sections")
        values = {
            "language_name": self.language_label(),
            "document_kind": self.doc_type,
            "book_title": graph.nodes[ROOT].get("title", ""),
            "glossary": glossary_text(self.glossary, 2500),
            "sections": "\n".join(overview),
            "patchable": ", ".join(patchable) if patchable and max_patches else "(none)",
            "max_patches": max_patches if patchable else 0,
        }
        report = await self.agents["consistency"].run(self.ctx.llm, values)
        leaves = set(self.leaf_order)
        by_title = self._section_titles_for_keys()
        findings = []
        # Issue #372: a finding that asks for no change would be a card with nothing to do.
        idle = [f for f in report.findings if no_fix_needed(f.required_fix)]
        if idle:
            self._log_idle(None, idle)
        for finding in report.findings:
            keys = [k for k in finding.node_keys if k in leaves]
            if keys and finding not in idle:
                finding.node_keys = keys
                finding.description, finding.required_fix = by_title(finding.description), by_title(finding.required_fix)
                findings.append(finding)
        patches = []
        seen: set[str] = set()
        for patch in report.patches:
            if patch.node_key in patchable and patch.node_key not in seen and len(patches) < max_patches:
                patch.instructions = by_title(patch.instructions)
                patches.append(patch)
                seen.add(patch.node_key)
        applied = await asyncio.gather(*(self._apply_patch(p.node_key, p.instructions, findings) for p in patches), return_exceptions=True)
        for patch, outcome in zip(patches, applied):
            if isinstance(outcome, BaseException):
                if isinstance(outcome, asyncio.CancelledError) or self._fails_fast(outcome):
                    raise outcome
                # Outside the pass itself (reading or writing the section file).
                self.sink.emit("generate", f"Consistency patch for {patch.node_key} failed: {str(outcome)[:200]}", level="warning", node_key=patch.node_key)
            elif outcome:
                self.patched.append(patch.node_key)
        # Every finding reaches the UI through the affected sections' review files
        # (only sections written in this run: the others are not re-imported).
        for key in (self.plan.generated if self.plan else []):
            issues = [
                {"type": f"consistency:{f.type}", "severity": f.severity, "description": f.description, "required_fix": f.required_fix}
                for f in findings if key in f.node_keys
            ]
            if issues:
                self._merge_review_issues(key, issues, consistency_patched=key in self.patched)
        atomic_write_json(self.cfg.out_dir / "consistency_report.json", {
            "findings": [f.model_dump() for f in findings],
            "patched": self.patched,
            "patch_instructions": {p.node_key: p.instructions for p in patches},
            # Issue #372: findings dropped because their fix is no change, kept here so they can be counted.
            "dropped_no_change": [f.model_dump() for f in idle],
        })
        self.sink.emit("generate", f"Consistency pass: {len(findings)} finding(s), {len(self.patched)} section(s) patched")

    def _section_titles_for_keys(self) -> Callable[[str], str]:
        """The consistency pass names sections by node key (`see 3-2-1`), which an author
        would copy into the prose and a reader never sees: its findings and instructions
        name the section by its title instead. A number is taken for a key when it is one
        (`3-2-1`, `3–2–1`, `3.2.1`) and reads as a reference: in brackets, after a word like
        "section", or three levels deep with dashes - `1-2 sentences` stays a range, `Python 3.2.1`
        a version."""
        assert self.graph is not None
        graph = self.graph

        def replace(match: re.Match[str]) -> str:
            key = re.sub(r"[–.]", "-", match.group("key"))
            bracketed = bool(match.group("open")) and bool(match.group("close"))
            named = _SECTION_WORD_RE.search(match.string[max(0, match.start() - 80) : match.start()])
            # A dotted number (`3.2.1`) is also a version or a figure number: only as a reference.
            deep = key.count("-") >= 2 and "." not in match.group("key")
            if key not in graph.nodes or not (bracketed or named or deep):
                return match.group(0)
            return f'"{graph.title(key)}"'

        return lambda text: _NODE_REF_RE.sub(replace, text)

    async def _apply_patch(self, key: str, instructions: str, findings: list[Any]) -> bool:
        """Apply one consistency patch as a late pass; True when the section changed."""
        path = self.paths.section(key)
        meta = self.meta.get(key) or {}
        text = LeafText(read_section(path), summary=str(meta.get("summary") or ""), skipped=list(meta.get("skipped_passes") or []))
        before = text.body
        error = await self._run_pass(key, "consistency", text, lambda t: self._pass_patch(key, t, instructions, findings))
        if error is not None:
            self.meta.set(key, {**meta, "skipped_passes": text.skipped})
            return False
        if text.body == before:
            return False
        if self.polish_on:  # the patch is new model text: polish it like the section's own
            await self._run_pass(key, "polish", text, lambda t: self._polish_into(key, t, "consistency"))
        revised = self._drop_invalid_citations(key, text.body)
        # The patch is new model text: its citations are checked again, against the excerpts the
        # section's record says the engine read (unchanged citations keep their verdict, no request).
        known = recorded_excerpts(read_json(self.paths.citation_record(key)), self.index)
        await self._flag_unsupported(key, revised, "", known)
        self._record_citations(key, revised, "", known)
        atomic_write_text(path, revised.rstrip() + "\n")
        self._anchor_reviews(key)
        self.meta.set(key, {**meta, "summary": text.summary, "citations": cited_keys(revised, self.index)[:20]})
        assert self.graph is not None
        self.sink.emit("generate", f"Consistency fix applied to section '{self.graph.title(key)}'", node_key=key)
        return True

    async def _pass_patch(self, key: str, text: LeafText, instructions: str, findings: list[Any]) -> None:
        assert self.graph is not None
        issues = [
            ReviewIssue(type=f"consistency:{f.type}", severity=f.severity, description=f.description, required_fix=f.required_fix)
            for f in findings if key in f.node_keys
        ]
        # Issue #372: a term replaced by a patch must take the case its sentence needs (Czech
        # declension: "nazývanou Univerzitou pražskou", not "... Univerzita pražská").
        fix = f"{instructions}\n\n{INFLECT_REPLACED_TERMS}"
        issues.append(ReviewIssue(type="consistency", severity="major", description=instructions, required_fix=fix))
        review = SectionReview(ok_to_keep=False, issues=issues)
        values = {
            **self._common(key),
            "document_kind": self.doc_type,
            "heading_rule": heading_rule(self.graph, key, allow=self.cfg.body_headings),
            "retrieved_context": "(the section's citations stay valid; do not add new ones)",
            "review_json": dumps(review.for_reviser()),
            "figures": self._placed_figures(text.body),
            "section_body": text.body,
        }
        revision = await self._write("reviser", values, key)
        text.offer(
            self._check_figures(
                key,
                clean_body(_keep_figures(text.body, revision.body_markdown, review), self.graph.title(key), self.graph, key, self.index,
                           language=self.language, allow_headings=self.cfg.body_headings),
                set(placed_ids(text.body)),
            ),
            revision.summary,
        )

    # ------------------------------------------------------------ web refs
    def _persist_web_refs(self) -> None:
        """Web references cited in sections are added to kb_sources.json
        (`cite_keys`/`rids`, not `chunks`) so the API imports them too."""
        if not self.web_refs:
            return
        data = read_json(self.paths.kb_sources)
        if not isinstance(data, dict):
            data = {"cite_keys": {}, "rids": {}, "page_keys": {}, "chunks": []}
        for ref in self.web_refs.values():
            entry = {"source_path": ref.url, "loc": ref.url.split("/")[2] if "://" in ref.url else ref.url, "excerpt": ref.excerpt,
                     "kind": "web", "title": ref.title, "url": ref.url, "doi": ref.doi}
            data.setdefault("cite_keys", {})[ref.key] = entry
            if ref.rid:
                data.setdefault("rids", {})[ref.rid] = entry
        atomic_write_json(self.paths.kb_sources, data)


_REMOVE_WORDS_RE = re.compile(r"(?i)\b(remove|delete|drop|omit|odstra|vypus|smaž|smaz)")


def _keep_figures(before: str, after: str, review: SectionReview | None = None) -> str:
    """A revision never loses a placed figure (or rebuilt table) the review did
    not ask to remove, and a length pass none at all (a whole rewrite sometimes
    drops one, issue #264): each one missing from `after` goes back after the
    paragraph that refers to it, else at the end."""
    lost = [(fid, caption) for fid, caption in placements(before) if fid not in set(placed_ids(after))]
    if not lost:
        return after
    asked = set() if review is None else {
        fid for fid, _caption in lost for issue in review.issues
        if fid in f"{issue.quote} {issue.description} {issue.required_fix}"
        and _REMOVE_WORDS_RE.search(f"{issue.description} {issue.required_fix}")
    }
    keep = {fid: caption for fid, caption in lost if fid not in asked}
    after = place_after_references(after, keep)
    for fid, caption in keep.items():
        if fid not in set(placed_ids(after)):
            after = f"{after.rstrip()}\n\n![{caption}](fig:{fid})" + ("\n" if after.endswith("\n") else "")
    return after


def _idle(issue: Any) -> bool:
    """A review issue whose fix is no change (issue #372), unless it names a literal replacement or is
    about grounding or a citation (the citation check and the reviser must still see those)."""
    kind = str(issue.type or "").split(":")[0].lower()
    return (
        no_fix_needed(issue.required_fix) and not (issue.replace_from or "").strip()
        and kind not in {"grounding", "citation"} and not kind.startswith("unsupported")
    )


def _brief(exc: BaseException) -> str:
    """A short cause: the HTTP status of an endpoint error, else the error's
    first line (cut)."""
    status = status_of(exc)
    if status is not None:
        return f"HTTP {status}"
    text = (str(exc).splitlines() or [type(exc).__name__])[0]
    return _short(text, 120) or type(exc).__name__


def _clear_dir(path: Path) -> None:
    if path.is_dir():
        for child in path.iterdir():
            if child.is_file():
                try:
                    child.unlink()
                except OSError:
                    pass


def _scale(values: list[float], total: float) -> list[float]:
    """Scale page budgets to `total`, rounded to tenths (min 0.1)."""
    current = sum(values) or 1.0
    scaled = [max(0.1, round(v * total / current, 1)) for v in values]
    return scaled


def _merge_context(base: str, extra: str, limit: int) -> str:
    blocks = [b for b in base.split("\n\n[") if b.strip()] if base and base != "(none)" else []
    known = {b.split("]", 1)[0] for b in blocks}
    merged = base if base and base != "(none)" else ""
    for block in extra.split("\n\n["):
        head = block.split("]", 1)[0].lstrip("[")
        if head in known or f"[{head}" in known:
            continue
        piece = block if block.startswith("[") else "[" + block
        if len(merged) + len(piece) + 2 > limit:
            break
        merged = f"{merged}\n\n{piece}" if merged else piece
    return merged or "(none)"


async def run_book(ctx: RunContext) -> PipelineOutcome:
    return await BookRun(ctx).run()


def _source_level(key: str) -> bool:
    """A key naming a whole source or one of its pages (`kb_<source>`, `kb_<source>_page_3`), not a
    chunk of it."""
    parsed = parse_kb_key(key)
    return parsed is not None and parsed.source_level
