"""Paper pipeline (#155): the book DAG with a paper prompt pack plus two
paper-specific agents - the related-work builder and the abstract written
last.

Citations are KB first. With `--enable-web-rag`, Tavily hits are offered to
the related-work builder only after their DOI (doi.org) or URL resolved;
unverified references are recorded in `related_work.json` and never emitted.
Other sections cite the knowledge base only. Citations and the reference
list are rendered in the `--citation-style` CSL style (default `ieee`;
`footnote` is a notes style) from each source's bibliographic record, like
the book's. Artifacts follow the book layout.
"""

from __future__ import annotations

import asyncio
import dataclasses
from functools import partial
from pathlib import Path
from typing import Any

from engine.agents.base import Agent
from engine.agents.models import PaperAbstract, PaperOutline, RelatedWorkPlan, SectionDraft, SectionReview
from engine.assemble.citations import Reference, document_group, resolve_numeric
from engine.assemble.styles import get_style
from engine.assemble.markdown import strip_writing_instructions
from engine.errors import EngineError
from engine.graph.keys import ROOT
from engine.pipeline.assembly import AssemblyStyle, assemble_outputs
from engine.pipeline.book import BookRun, _short
from engine.pipeline.plan import PRIORITY, GenerationPlan, TaskSpec
from engine.pipeline.text import equation_guidance, heading_rule
from engine.retrieval.context import format_context
from engine.retrieval.service import RetrievedContext
from engine.retrieval.types import RetrievalItem
from engine.retrieval.web import as_dict, verify_reference
from engine.runner import PipelineOutcome
from engine.spec.book_txt import BookSpec
from engine.spec.models import graph_from_structure, normalize_structure
from engine.spec.paper import RELATED_WORK_TITLE, PaperSpec, normalize_paper_structure, paper_to_book_structure, parse_paper_txt
from engine.util.fs import atomic_write_json, atomic_write_text, read_json

PAPER_OUTLINE = Agent("paper/outline", PaperOutline, "paper.outline", text_fields=("title", "summary", "abstract_draft", "contributions"))
PAPER_WRITER = Agent("paper/writer", SectionDraft, "paper.writer", text_fields=("body_markdown",))
PAPER_REVIEWER = Agent("paper/reviewer", SectionReview, "paper.reviewer", temperature=0.1)
RELATED_WORK = Agent("paper/related_work", RelatedWorkPlan, "paper.related_work", text_fields=("summary", "positioning_statement", "gaps"))
ABSTRACT = Agent("paper/abstract", PaperAbstract, "paper.abstract", text_fields=("abstract",))


class PaperRun(BookRun):
    doc_type = "paper"
    supports_figures = False
    optional_kinds = BookRun.optional_kinds | {"related_work", "abstract", "references"}
    agents = {**BookRun.agents, "outline": PAPER_OUTLINE, "writer": PAPER_WRITER, "reviewer": PAPER_REVIEWER}

    def __init__(self, ctx) -> None:  # noqa: ANN001
        super().__init__(ctx)
        self.spec: PaperSpec = PaperSpec()
        self.related_items: list[RetrievalItem] = []
        self.related_statement = ""

    def parse_spec(self, text: str) -> BookSpec:
        return parse_paper_txt(text)

    def full_run_artifacts(self) -> list[Path]:
        out = self.cfg.out_dir
        return super().full_run_artifacts() + [out / "related_work.json", out / "abstract.md"]

    # ------------------------------------------------------------ structure
    def _paper_attrs(self) -> dict[str, Any]:
        assert self.graph is not None
        return self.graph.attrs

    async def task_outline(self) -> None:
        spec = self.spec
        self.sink.emit("json", "Generating the paper structure from the TXT spec")

        language = self.resolve_language(None, self.input_text)
        self.language = language
        total = float(spec.total_pages or 8.0)
        venue = spec.venue or self.cfg.paper_venue
        if spec.has_outline:
            sections = [
                {"title": n.title, "summary": n.summary, "n_pages": n.n_pages or 1.0, "childs": [c.to_structure() for c in n.children]}
                for n in spec.outline
            ]
            abstract, keywords, contributions = spec.summary, spec.keywords, spec.contributions
        else:
            kb = await self.kb_overview(f"{spec.title}\n{spec.summary}\n{' '.join(spec.keywords)}")
            out = await self.agents["outline"].run(self.ctx.llm, {
                "language_name": self.language_label(language), "spec_text": self.input_text.strip()[:30000],
                "total_pages": f"{total:g}", "venue": venue, "kb_overview": kb,
            })
            sections = [{"title": s.title, "summary": s.summary, "role": s.role, "n_pages": s.n_pages} for s in out.sections if s.title.strip()]
            if not sections:
                raise EngineError("the outline agent returned no sections")
            abstract = spec.summary or out.abstract_draft
            keywords = spec.keywords or out.keywords
            contributions = spec.contributions or out.contributions
        paper = normalize_paper_structure({
            "title": spec.title or "Untitled Paper", "abstract": abstract, "keywords": keywords, "contributions": contributions,
            "target_venue": venue, "citation_style": self.cfg.citation_style, "n_pages": total, "language": language,
            "additional_requirements": spec.notes, "sections": sections,
        })
        paper = self._ensure_related_work(paper)
        pages = [s.n_pages for s in paper.sections]
        scale = total / (sum(pages) or 1.0)
        for section in paper.sections:
            section.n_pages = max(0.3, round(section.n_pages * scale, 1))
        atomic_write_json(self.cfg.json_path, paper.model_dump(exclude_none=True))
        self._set_paper(paper)
        self.sink.emit("json", f"Structure: {len(paper.sections)} sections, saved to {self.cfg.json_path.name}")

    def _ensure_related_work(self, paper):  # noqa: ANN001, ANN202
        if any(s.role == "related_work" for s in paper.sections):
            return paper
        from engine.spec.paper import PaperSection

        title = RELATED_WORK_TITLE.get(self.language, "Related Work")
        section = PaperSection(title=title, role="related_work", n_pages=1.0,
                               summary="Prior work in the verified sources, organised by theme, and how this paper relates to it.")
        index = next((i + 1 for i, s in enumerate(paper.sections) if s.role == "introduction"), 0)
        paper.sections.insert(index, section)
        return paper

    async def task_structure(self) -> None:
        self.sink.emit("json", f"Loading the existing structure: {self.cfg.json_path.name}")
        raw = read_json(self.cfg.json_path)
        if not isinstance(raw, dict):
            raise EngineError(f"cannot read the structure JSON {self.cfg.json_path}")
        paper = normalize_paper_structure(raw)
        # The inserted section's title follows the output language (same
        # precedence as the graph's language, resolved again by _set_graph).
        sample = " ".join(f"{s.title}. {s.summary}" for s in paper.sections).strip() or self.input_text
        self.language = self.resolve_language(paper.language, sample, saved=paper.language or "")
        self._set_paper(self._ensure_related_work(paper))

    def _set_paper(self, paper) -> None:  # noqa: ANN001
        structure = normalize_structure(paper_to_book_structure(paper))
        graph = graph_from_structure(structure, doc_type=self.doc_type)
        for key, section in zip([k for k in graph.children.get(ROOT, [])], paper.sections):
            graph.nodes[key]["role"] = section.role
        graph.attrs.update({
            "abstract": paper.abstract, "keywords": paper.keywords, "contributions": paper.contributions,
            "target_venue": paper.target_venue, "citation_style": self.cfg.citation_style,
        })
        self._set_graph(graph, paper.language)

    # ------------------------------------------------------- generation plan
    def _related_work_key(self) -> str | None:
        assert self.graph is not None
        for key in self.leaf_order:
            chain = [key] + self.graph.ancestors(key)
            if any(self.graph.nodes[k].get("role") == "related_work" for k in chain if k != ROOT):
                return key
        return None

    def extra_runners(self) -> dict[str, Any]:
        return {"related_work": self.task_related_work, "abstract": self.task_abstract}

    def extend_plan(self, plan: GenerationPlan) -> list[TaskSpec]:
        tasks = list(plan.tasks)
        if not plan.generated:
            return tasks
        base = [t for t in ("subdivide", "glossary", "kb.build", "kb.embed") if t in self.scheduler.tasks or any(x.id == t for x in tasks)]
        rw_key = self._related_work_key()
        if rw_key in plan.generated:
            tasks.append(TaskSpec("related_work", "related_work", tuple(base), priority=PRIORITY["glossary"]))
            tasks = [dataclasses.replace(t, deps=t.deps + ("related_work",)) if t.id == f"draft:{rw_key}" else t for t in tasks]
        finals = [t.id for t in tasks if t.kind == "length"]
        after = ("consistency",) if any(t.id == "consistency" for t in tasks) else tuple(finals)
        tasks.append(TaskSpec("abstract", "abstract", after, priority=4))
        return tasks

    # --------------------------------------------------------- writer hooks
    def writer_values(self, key: str, context: str) -> dict[str, Any]:
        assert self.graph is not None
        graph = self.graph
        common = self._common(key)
        return {
            "language_name": common["language_name"],
            "paper_title": graph.nodes[ROOT].get("title", ""),
            "abstract": _short(str(graph.attrs.get("abstract") or graph.nodes[ROOT].get("summary", "")), 1500) or "(not yet written)",
            "contributions": "; ".join(graph.attrs.get("contributions") or []) or "(see the outline)",
            "target_readers": common["target_readers"],
            "equation_guidance": equation_guidance(graph.attrs.get("equation_frequency_level", 3)),
            "glossary": common["glossary"],
            "outline": self._outline_for(key),
            "neighbours": common["neighbours"],
            "node_key": key,
            "section_role": self._role(key),
            "section_title": common["section_title"],
            "section_summary": common["section_summary"],
            "target_words": common["target_words"],
            "heading_rule": heading_rule(graph, key, allow=self.cfg.body_headings),
            "retrieved_context": context,
        }

    def reviewer_values(self, key: str, body: str, context: str) -> dict[str, Any]:
        assert self.graph is not None
        common = self._common(key)
        return {
            "language_name": common["language_name"],
            "paper_title": self.graph.nodes[ROOT].get("title", ""),
            "glossary": common["glossary"],
            "neighbours": common["neighbours"],
            "node_key": key,
            "section_title": common["section_title"],
            "section_summary": common["section_summary"],
            "target_words": common["target_words"],
            "retrieved_context": context,
            "citation_check": self._citation_check(body),
            "section_body": body,
        }

    def _role(self, key: str) -> str:
        assert self.graph is not None
        for k in [key] + self.graph.ancestors(key):
            role = self.graph.nodes.get(k, {}).get("role")
            if role and k != ROOT:
                return str(role)
        return "other"

    async def _retrieve(self, key: str, queries: list[str]) -> RetrievedContext:
        """KB only for ordinary sections; the related-work section is written
        from the related-work map (KB + verified web references)."""
        assert self.graph is not None
        if key == self._related_work_key() and self.related_items:
            text = format_context(self.related_items, max_chars_total=self.cfg.retrieval.max_chars_total * 2, item_chars=900)
            if self.related_statement:
                text = f"Positioning (from the related-work map): {self.related_statement}\n\n{text}"
            return RetrievedContext(list(self.related_items), text)
        from engine.retrieval.scope import resolve_kb_sources

        return await self.retrieval.context(
            queries, kb_sources=resolve_kb_sources(self.graph, key), allow_web=False,
            node_title=self.graph.title(key), node_key=key,
        )

    # ---------------------------------------------------------- paper tasks
    async def task_related_work(self) -> None:
        assert self.graph is not None
        graph = self.graph
        attrs = graph.attrs
        title = str(graph.nodes[ROOT].get("title", ""))
        keywords = list(attrs.get("keywords") or [])
        queries = [f"{title}\n{attrs.get('abstract', '')}", " ".join(keywords) or title]
        candidates: list[RetrievalItem] = []
        if self.retrieval.retriever is not None:
            context = await self.retrieval.context(queries, k=10)
            candidates += context.kb_items
        rejected: list[dict[str, Any]] = []
        if self.cfg.retrieval.enable_web:
            self.retrieval.enable_web_only()
            if self.retrieval.web is not None and self.retrieval.web.available:
                web_items = await self.retrieval.web.search(queries, k=self.cfg.retrieval.web_k)
                checks = await asyncio.gather(*(verify_reference(self.ctx.llm.http, item) for item in web_items))
                for item, ok in zip(web_items, checks):
                    item.verified = bool(ok)
                    if ok:
                        candidates.append(item)
                    else:
                        rejected.append(as_dict(item))
                self.sink.emit("kb", f"Web references: {sum(checks)} verified, {len(rejected)} rejected (DOI/URL did not resolve)")
        plan = RelatedWorkPlan()
        if candidates:
            plan = await RELATED_WORK.run(self.ctx.llm, {
                "language_name": self.language_label(), "paper_title": title,
                "abstract": _short(str(attrs.get("abstract", "")), 1500) or "(not yet written)",
                "keywords": ", ".join(keywords) or "-", "contributions": "; ".join(attrs.get("contributions") or []) or "-",
                "retrieved_context": format_context(candidates, max_chars_total=12000, item_chars=900),
            })
        by_key = {item.cite_key: item for item in candidates}
        chosen: list[RetrievalItem] = []
        entries: list[dict[str, Any]] = []
        for entry in plan.entries:
            item = by_key.get(entry.cite_key)
            if item is None or item in chosen:
                continue
            chosen.append(item)
            entries.append({
                "cite_key": item.cite_key, "kind": item.kind, "title": item.title or item.source, "source": item.source,
                "loc": item.loc, "url": item.url, "doi": item.doi,
                "verified": True if item.kind == "kb" else bool(item.verified),
                "relation": entry.relation, "summary": entry.summary,
            })
        if not chosen:
            chosen = candidates[:6]
        for item in chosen:
            if item.kind == "web":
                ref = Reference(key=item.cite_key, kind="web", title=item.title or "", url=item.url or "", rid=item.rid,
                                doi=item.doi or "", excerpt=item.text[:120], verified=True)
                self.web_refs[item.cite_key] = ref
                self.index.add(ref)
        self.related_items = chosen
        self.related_statement = plan.positioning_statement
        atomic_write_json(self.cfg.out_dir / "related_work.json", {
            "positioning_statement": plan.positioning_statement, "gaps": plan.gaps, "items": entries,
            "rejected_unverified": rejected,
        })
        self.sink.emit("generate", f"Related-work map: {len(entries)} source(s) selected")

    async def task_abstract(self) -> None:
        assert self.graph is not None
        graph = self.graph
        overview = []
        for key in self.leaf_order:
            meta = self.meta.get(key) or {}
            summary = meta.get("summary") or strip_writing_instructions(str(graph.nodes[key].get("summary", "")))
            overview.append(f"[{key}] {graph.title(key)}: {_short(summary, 500)}")
        result = await ABSTRACT.run(self.ctx.llm, {
            "language_name": self.language_label(), "paper_title": graph.nodes[ROOT].get("title", ""),
            "contributions": "; ".join(graph.attrs.get("contributions") or []) or "-",
            "sections": "\n".join(overview), "word_limit": 250,
        })
        abstract = result.abstract.strip()
        graph.attrs["abstract"] = abstract
        if result.keywords:
            graph.attrs["keywords"] = result.keywords[:8]
        graph.save(self.paths.graph)
        atomic_write_text(self.cfg.out_dir / "abstract.md", abstract + "\n")
        self.sink.emit("generate", "Abstract written from the finished sections")

    # ------------------------------------------------------------- assembly
    async def assemble(self):  # noqa: ANN201
        assert self.graph is not None
        attrs = self.graph.attrs
        abstract = str(attrs.get("abstract") or "").strip()
        if not abstract and (self.cfg.out_dir / "abstract.md").exists():
            abstract = (self.cfg.out_dir / "abstract.md").read_text(encoding="utf-8").strip()
        keywords = ", ".join(attrs.get("keywords") or [])
        front = []
        if abstract:
            front += [f"## {'Abstrakt' if self.language == 'cs' else 'Abstract'} {{.unnumbered}}", abstract]
        if keywords:
            front.append(f"**{'Klíčová slova' if self.language == 'cs' else 'Keywords'}:** {keywords}")
        for item in (read_json(self.cfg.out_dir / "related_work.json") or {}).get("items", []):
            if item.get("kind") == "web" and item.get("verified") and item["cite_key"] not in self.web_refs:
                ref = Reference(key=item["cite_key"], kind="web", title=item.get("title") or "", url=item.get("url") or "",
                                doi=item.get("doi") or "", verified=True)
                self.web_refs[ref.key] = ref
        style = self._style(abstract, front)
        return await assemble_outputs(self.ctx, self.graph, language=self.language, author=self.author,
                                      extra_refs=list(self.web_refs.values()), style=style, records=await self.cited_records())

    def _style(self, abstract: str, front: list[str]) -> AssemblyStyle:
        """The paper's LaTeX layout; citations in the chosen CSL style
        (default `ieee`; `footnote` is a notes style), numbered per source
        document when pandoc is missing."""
        keywords_only = [line for line in front if line.startswith("**")]
        return AssemblyStyle(
            template="paper.latex", top_level="section", documentclass="article", group=document_group,
            front_matter=front, tex_front_matter=keywords_only, abstract=abstract or None, toc=False,
            check_numeric_claims=True, citation_style=get_style(self.cfg.citation_style or "ieee", self.language),
            md_resolve=partial(resolve_numeric, language=self.language),
        )


async def run_paper(ctx) -> PipelineOutcome:  # noqa: ANN001
    return await PaperRun(ctx).run()
