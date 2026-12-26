"""Fold a finished run's `out/structure_graph.json` back into the project's
outline nodes (issue #10) - so the editor shows real generated content and
`Page[OutlineNode]` reflects whatever the CLI actually produced, including
sections it subdivided on its own.

Matching a CLI node key ("1", "1-2", ...) to an *existing* outline row
(`_merge_cli_graph_into_outline`) is done by recomputing `cli_key` for the
outline's *current* tree shape (`api.domain.outline.assign_positions`)
rather than reading the persisted column - this is only safe because
`OutlineService._reject_if_run_active` blocks every structural outline write
(create/delete/replace, and any `update` that moves a node) for the whole
lifetime of a project's active run - otherwise an insert/delete/move landing
between `StructureBuilder.build` rendering the outline for this run and this
import running after it finished would shift every sibling's recomputed
key, and this import would silently write one node's generated content and
title onto a different, unrelated row (issue #74).

`cli_key` *is* persisted on the row for every node this module creates or
matches (`_new_node` sets it explicitly; `_merge_cli_graph_into_outline`
writes the matched node's already-correct value with its other changes) - `RunService.regenerate_node` relies on reading that
stored value back (via a fresh `OutlineRepository.list`, not the in-memory
node this module already had) to detect drift between a `generate`-mode
base run and the outline's current shape (issue #58/#62): a structural edit
since the base run shifts the *recomputed* key away from the *stored* one,
which is exactly the mismatch that check looks for. A freshly created node
that's never been part of an import has no run to derive a key from, so it
carries `cli_key=None` until one is assigned here.

Issue #182: margin cards follow every content write made here. Whenever an
imported node's `content_markdown` changes, its live cards are re-anchored
(`api.application.reanchor.reanchor_node_cards`) and its reviewer issues are
synced as `kind=review` rows (`api.application.review_import`), in the same
transaction as the content write; a failure in the card work is logged and the
content is written without it. Both need the optional `comment_repository`.

A CLI key present in `structure_graph.json` but absent from that recomputed
map is a node the CLI subdivided on its own (`book_pipeline.py`'s
`subdivide_graph`, always allowed for unlocked nodes) - inserted here as a
new, unlocked outline row under the right parent.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import replace as dataclass_replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from starlette.concurrency import run_in_threadpool

from api.application.reanchor import reanchor_node_cards
from api.application.review_import import ImportedReview, parse_review, sync_node_reviews
from api.application.revision_apply import content_hash
from api.application.section_history import history_keep, prune_history, record_text
from api.application.review_rounds import ROUND_COUNT_KEYS, ParsedRound, parse_rounds, round_counts
from api.domain.models import (
    MathLevel,
    NodeStatus,
    OutlineNode,
    Project,
    SourceStatus,
    SourceType,
    VersionKind,
)
from api.domain.outline import assign_positions, word_budget_for
from api.domain.ports import CommentRepository, OutlineRepository, SourceRepository
from api.infrastructure.cli.book_command import OUT_DIRNAME
from engine.assemble.citations import CitationIndex, find_citations, locator_of


# `StructureBuilder._build_node` (`book_spec.py`) sends the CLI a "summary"
# that is actually `subPrompt`/`mathLevel`/`equationDensityLevel` mixed into
# the node's real `summary` as one trailing "Writing instructions: ..."
# block - the only way that per-node metadata reaches `book_builder.py:
# generate_contents`, which reads nothing but a flat `section_summary`.
# Strip that same trailer back off before ever treating a CLI-echoed
# "summary" as a candidate update for the node's own `summary` column - the
# user's own value already lives there and in its own `sub_prompt`/
# `math_level`/`equation_density_level` columns; echoing the merged string
# back would bake the trailer into `summary` and, on every subsequent full
# run, compound another copy of it on top.
_WRITING_INSTRUCTIONS_RE = re.compile(r"(?:\A|\n\n)Writing instructions:.*\Z", re.DOTALL)

logger = logging.getLogger(__name__)


def _strip_synthesized_writing_instructions(summary: str) -> str:
    return _WRITING_INSTRUCTIONS_RE.sub("", summary).strip()


def _load_json_sync(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


async def _load_json(path: Path) -> dict[str, Any] | None:
    # Off the event loop (issue #55): a run with many sections did one sync
    # `read_text`/`json.loads` per section here (`_leaf_content_changes`
    # below, plus this for the graph/kb-index/review files), each one
    # blocking every other worker slot's drain loop for however long that
    # file read took.
    return await run_in_threadpool(_load_json_sync, path)


async def _citation_index(kb_index: dict[str, Any] | None) -> CitationIndex | None:
    if kb_index is None:
        return None
    return await run_in_threadpool(CitationIndex.from_kb_sources, kb_index)


# Issue #367, from `section_citations/<key>.json`: an excerpt is what the engine read (a chunk with
# its neighbours, or a page window - a few kB); a span is the block a citation stands in (a
# paragraph). Too long or not plain text: left out, never cut (a cut span would still match an
# edited text). The whole section's evidence is capped; beyond it citations keep their verdicts
# without excerpts.
MAX_EXCERPT = 8_000
MAX_SPAN = 20_000
MAX_CHECKS = 50
MAX_EVIDENCE = 400_000
VERDICTS = ("supported", "partial", "unsupported")


def _plain_text(value: Any, limit: int) -> str | None:
    """`value` when it is a string of at most `limit` characters Postgres can store, else None."""
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate
        return None
    return value


def _evidence(record: Any) -> dict[str, dict[str, Any]]:
    """Per key as written, from the engine's citation record (issue #367):
    `excerpt`, the text its first citation read, and `checks`, one per
    citation: the block it stands in (`span`, the marker at `at`), the check's
    verdict (None: not judged) and, when it read another window of the same
    source than the first citation (an over-long chunk), its own `excerpt`.
    Malformed or oversized entries are skipped."""
    out: dict[str, dict[str, Any]] = {}
    budget = MAX_EVIDENCE
    citations = record.get("citations") if isinstance(record, dict) else None
    for citation in citations if isinstance(citations, list) else []:
        if not isinstance(citation, dict):
            continue
        span, at = _plain_text(citation.get("span"), MAX_SPAN), citation.get("at")
        if span is None or not isinstance(at, int) or isinstance(at, bool) or not 0 <= at < len(span):
            continue
        for key in citation.get("keys") or []:
            if not isinstance(key, dict) or not isinstance(key.get("key"), str):
                continue
            entry = out.setdefault(key["key"], {"excerpt": "", "checks": []})
            if len(entry["checks"]) >= MAX_CHECKS:
                continue
            excerpt = (_plain_text(key.get("excerpt"), MAX_EXCERPT) or "").strip()
            verdict = key.get("verdict")
            check: dict[str, Any] = {"span": span, "at": at, "verdict": verdict if verdict in VERDICTS else None}
            budget -= len(span)
            if excerpt and excerpt != entry["excerpt"]:
                if budget < len(excerpt):
                    continue  # its own text does not fit: no verdict rather than one beside another text
                budget -= len(excerpt)
                if entry["excerpt"]:
                    check["excerpt"] = excerpt
                else:
                    entry["excerpt"] = excerpt
            if budget < 0:
                return out
            entry["checks"].append(check)
    return out


def _extract_citations(content: str, citations: CitationIndex, record: Any = None) -> list[dict[str, Any]]:
    """`ragCitations`: one entry per distinct citation key the section text
    cites (as written, so the editor's chips find it by id), read with the
    engine's own resolver - chunk keys, RIDs and source-level markers alike.
    Keys the KB does not know are left out. With the run's citation record
    (issue #367) each entry also stores `excerpt` and `checks`, served by
    `GET .../outline/{nodeId}/citation-evidence` only (never in the outline:
    they are a few kB per citation)."""
    evidence = _evidence(record)
    found: dict[str, dict[str, Any]] = {}
    for match in find_citations(content, citations):
        for token in match.keys:
            ref = citations.lookup(token)
            if token in found or ref is None:
                continue
            locator = locator_of(ref)
            found[token] = {
                "id": token,
                "sourceDoc": ref.file_name or ref.title or ref.url,
                "sectionSnippet": ref.excerpt,
                "pageNumber": locator[1] if locator is not None and locator[0] == "page" else None,
                "relevanceScore": None,
                "kbSourceId": ref.source_id or None,
                **evidence.get(token, {}),
            }
    return list(found.values())


def _format_review_issue(issue: Any) -> str:
    if not isinstance(issue, dict):
        return str(issue)
    severity = str(issue.get("severity", "")).strip()
    issue_type = str(issue.get("type", "")).strip()
    description = str(issue.get("description", "")).strip()
    required_fix = str(issue.get("required_fix", "")).strip()
    return f"[{severity}] {issue_type}: {description} → {required_fix}"


async def _read_section_review(out_dir: Path, cli_key: str) -> dict[str, Any] | None:
    """The section's review file as the engine wrote it (`<key>_revised.json`
    preferred over `<key>.json`), or None when there is none."""
    reviews_dir = out_dir / "section_reviews"
    for name in (f"{cli_key}_revised.json", f"{cli_key}.json"):
        data = await _load_json(reviews_dir / name)
        if isinstance(data, dict):
            return data
    return None


async def _load_section_review(out_dir: Path, cli_key: str) -> dict[str, Any] | None:
    """Read back a section's reviewer output
    (`autogenbook/schemas/book_review.py:BookSectionReviewerOutput`):
    `{ok_to_keep, issues: [{type, severity, description, required_fix}],
    suggested_edits, retrieval_queries}` - there is no `score` field at all.
    `reviewerScore` is deliberately left unpopulated here rather than
    invented from `ok_to_keep`/issue counts (issue #81) - that mapping
    would be an arbitrary heuristic with no basis in what the CLI actually
    reports, and it's simpler to add later once there's a real signal for it
    than to walk back a guessed one every existing row already has."""
    data = await _read_section_review(out_dir, cli_key)
    if data is None:
        return None
    result: dict[str, Any] = {}
    issues = data.get("issues")
    if isinstance(issues, list) and issues:
        result["notes"] = "\n".join(_format_review_issue(issue) for issue in issues)
    return result or None


def _read_section_sync(content_path: Path) -> str | None:
    if not content_path.is_file():
        return None
    return content_path.read_text(encoding="utf-8")


async def _leaf_content_changes(
    out_dir: Path,
    cli_key: str,
    citations: CitationIndex | None,
    run_id: uuid.UUID | None = None,
) -> tuple[dict[str, Any], ImportedReview | None]:
    """`(column changes, review)` of one leaf: the section text and
    everything derived from it, and its review - the parsed `kind=review`
    issues of its review file and the revision rounds of
    `section_revisions/<key>.json` (None when it has no review file - an
    existing review and its rounds are then left alone)."""
    content_path = out_dir / "sections" / f"{cli_key}.md"
    content = await run_in_threadpool(_read_section_sync, content_path)
    if content is None:
        return {}, None
    changes: dict[str, Any] = {
        "content_markdown": content,
        "actual_words": len(content.split()),
        "status": NodeStatus.COMPILED,
    }
    if citations is not None:
        try:
            record = await _load_json(out_dir / "section_citations" / f"{cli_key}.json")
        except Exception:  # noqa: BLE001 - the evidence is not worth the section
            logger.exception("skipping the malformed citation record of section %s", cli_key)
            record = None
        changes["rag_citations"] = _extract_citations(content, citations, record)
    review = await _load_section_review(out_dir, cli_key)
    if review and "notes" in review:
        # `reviewer_score` is deliberately never set from this - see
        # `_load_section_review`'s docstring (issue #81). Kept populated for
        # the legacy Review tab; the cards below are its successor.
        changes["reviewer_notes"] = (
            review["notes"].replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
        )
    imported: ImportedReview | None = None
    review_data = await _read_section_review(out_dir, cli_key)
    if review_data is not None:
        try:
            issues, summary = await run_in_threadpool(parse_review, review_data, content, run_id)
        except Exception:  # noqa: BLE001 - a malformed review must not abort the import
            logger.exception("skipping the malformed reviewer output of section %s", cli_key)
        else:
            rounds: list[ParsedRound] | None
            try:
                revisions = await _load_json(out_dir / "section_revisions" / f"{cli_key}.json")
                rounds = await run_in_threadpool(parse_rounds, revisions)
            except Exception:  # noqa: BLE001 - the rounds are not worth the cards
                logger.exception("skipping the malformed revision rounds of section %s", cli_key)
                rounds = None
            revised = review_data.get("revision_rounds")
            if not rounds and isinstance(revised, int) and revised > 0:
                rounds = None  # revised, but its rounds are missing (an older run): no numbers
            if rounds is not None:
                summary = {**summary, **round_counts(rounds, len(issues))}
            # The text this review came with: the app tells an author's later edits by it.
            summary["textHash"] = content_hash(content)
            changes["review_summary"] = summary
            imported = ImportedReview(issues=issues, rounds=rounds or [], run_id=run_id)
    return changes, imported


async def _matched_node_changes(
    node: OutlineNode, cli_node: dict[str, Any], out_dir: Path, cli_key: str,
    citations: CitationIndex | None, run_id: uuid.UUID | None = None,
) -> tuple[dict[str, Any], ImportedReview | None]:
    changes: dict[str, Any] = {}
    cli_title = str(cli_node.get("title", "")).strip()
    if cli_title and cli_title != node.title:
        changes["title"] = cli_title
    cli_summary = _strip_synthesized_writing_instructions(str(cli_node.get("summary", "")))
    if cli_summary and cli_summary != node.summary:
        changes["summary"] = cli_summary
    cli_pages = cli_node.get("n_pages")
    if isinstance(cli_pages, (int, float)) and abs(float(cli_pages) - node.target_pages) > 1e-9:
        changes["target_pages"] = float(cli_pages)
        # `word_budget` is derived from `target_pages` at creation time
        # (`OutlineService.create`/`replace`) but was never recomputed here
        # when the CLI's own subdivision changed a node's page count -
        # leaving it stale relative to the `target_pages` shown right next
        # to it (issue #65).
        changes["word_budget"] = word_budget_for(float(cli_pages))
    if node.content_locked:
        # Issue #113: the CLI was told to keep this leaf verbatim, so the
        # file it wrote back is (at best) a copy of what the row already
        # holds - and a truncated or partially-written file must never
        # clobber curated content on the way back in. Title/summary/pages
        # above still sync: the node is structure-locked, so the CLI does
        # not change them, but a stale `word_budget` would.
        #
        # The CLI is fail-open: with its `content_file` missing/unreadable
        # it *generates* the section (and pays for it) after a `[WARN]`
        # line that `stdout_parser` surfaces as a warning run event. That
        # text is dropped here by design; log it so the discard is at least
        # traceable server-side too.
        cli_content = await run_in_threadpool(
            _read_section_sync, out_dir / "sections" / f"{cli_key}.md"
        )
        if cli_content is not None and cli_content != node.content_markdown:
            logger.warning(
                "content-locked outline node %s (cli key %s) came back from the CLI with "
                "different text; keeping the database copy - see the run's [WARN] events "
                "for why the lock was not honoured",
                node.id,
                cli_key,
            )
        return changes, None
    leaf_changes, issues = await _leaf_content_changes(out_dir, cli_key, citations, run_id)
    changes.update(leaf_changes)
    return changes, issues


async def _new_node(
    project: Project, cli_node: dict[str, Any], parent_id: uuid.UUID | None, cli_key: str,
    out_dir: Path, citations: CitationIndex | None, order_index: int, now: datetime,
    run_id: uuid.UUID | None = None,
) -> tuple[OutlineNode, ImportedReview | None]:
    title = str(cli_node.get("title", "")).strip() or cli_key
    summary = str(cli_node.get("summary", "")).strip()
    cli_pages = cli_node.get("n_pages")
    target_pages = float(cli_pages) if isinstance(cli_pages, (int, float)) else 1.0

    node = OutlineNode(
        id=uuid.uuid4(),
        project_id=project.id,
        parent_id=parent_id,
        order_index=order_index,
        title=title,
        summary=summary,
        status=NodeStatus.NOT_STARTED,
        target_pages=target_pages,
        word_budget=word_budget_for(target_pages),
        actual_words=0,
        equation_density_level=project.equation_frequency_level,
        math_level=MathLevel.RIGOROUS,
        sub_prompt=None,
        content_markdown="",
        content_latex="",
        rag_citations=[],
        reviewer_score=None,
        reviewer_notes=None,
        created_at=now,
        updated_at=now,
        # Persisted (not left `None` for `assign_positions` to recompute
        # later) so a `generate`-mode base run's drift check
        # (`RunService.regenerate_node`) has a stable record of the key
        # this node actually had in the CLI's own `structure_graph.json` at
        # import time, independent of whatever position it's since moved
        # to (issue #58; see this module's docstring for the full
        # persistence story, issue #62).
        cli_key=cli_key,
    )
    changes, issues = await _leaf_content_changes(out_dir, cli_key, citations, run_id)
    return (dataclass_replace(node, **changes) if changes else node), issues


# What a run's import writes into a section along with its text: dropped together
# when the section turns out to be locked by the time the import writes it.
_TEXT_FIELDS = ("content_markdown", "actual_words", "status", "rag_citations", "reviewer_notes", "review_summary")


async def _write_node(
    outline_repository: OutlineRepository,
    comment_repository: CommentRepository | None,
    node: OutlineNode,
    changes: dict[str, Any],
    now: datetime,
    *,
    issues: ImportedReview | None,
    author_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
) -> None:
    """Write the columns `changes` names onto an imported node (`node` is the
    row as the import read it) and, in the same transaction, record its new
    text in the section's history (issue #364; `author_id` who started the
    run), re-anchor its cards (when its text changed) and sync its review
    (issues and rounds).

    The row is re-read under its lock first: a section locked since the import
    read the outline (to keep editing it while the run ran) keeps its text -
    only the other columns are written. A failure of the card or history work
    must not lose the import: it is logged and the node is written on its own
    (a text without a version is kept as `earlier` at its next change)."""
    current = await outline_repository.get_for_update(node.id)
    if current is None:
        await outline_repository.rollback()
        return
    if current.content_locked and not node.content_locked:
        changes = {k: v for k, v in changes.items() if k not in _TEXT_FIELDS}
        issues = None
        node = current
    if not changes:
        await outline_repository.rollback()
        return
    updated = dataclass_replace(current, **changes, updated_at=now)
    fields = tuple(changes)
    content_changed = (updated.content_markdown or "") != (current.content_markdown or "")

    async def write_all() -> None:
        await outline_repository.update(updated, fields=fields, commit=False)
        if content_changed:
            await record_text(
                outline_repository,
                current,
                updated.content_markdown or "",
                kind=VersionKind.RUN,
                author_id=author_id,
                run_id=run_id,
                now=now,
                keep=0,  # pruned below, once this run's review has replaced the old rounds
            )
        if comment_repository is not None and content_changed:
            await reanchor_node_cards(comment_repository, updated.id, updated.content_markdown)
        if comment_repository is not None and issues is not None:
            await sync_node_reviews(
                comment_repository,
                project_id=updated.project_id,
                node_id=updated.id,
                review=issues,
            )
        if content_changed:
            await prune_history(outline_repository, updated.id, updated.content_markdown or "", history_keep())
        await outline_repository.commit()

    try:
        await write_all()
    except Exception:  # noqa: BLE001 - cards and history are best-effort, the content is not
        logger.exception("syncing the history or margin cards of outline node %s failed", updated.id)
        await outline_repository.rollback()
        if updated.review_summary and "review_summary" in fields:
            # The rounds were not stored either: their numbers must not claim they were.
            updated = dataclass_replace(
                updated,
                review_summary={
                    k: v for k, v in updated.review_summary.items() if k not in ROUND_COUNT_KEYS
                },
            )
        await outline_repository.update(updated, fields=fields)


async def _sync_source_chunk_counts(
    project: Project, kb_index: dict[str, Any], source_repository: SourceRepository
) -> None:
    counts: dict[str, int] = {}
    for chunk in kb_index.get("chunks") or []:
        source_id = Path(str(chunk.get("source_path", ""))).parent.name
        counts[source_id] = counts.get(source_id, 0) + 1

    for source in await source_repository.list_all(project.id):
        if source.source_type is SourceType.image:
            # A picture yields a figure, never text chunks (issue #187).
            count, status = None, SourceStatus.indexed
        else:
            count = counts.get(str(source.id), 0)
            status = SourceStatus.indexed if count > 0 else SourceStatus.error
        if source.chunks_count != count or source.status != status:
            await source_repository.update(
                dataclass_replace(source, chunks_count=count, status=status)
            )


async def import_graph(
    project: Project,
    work_dir: Path,
    outline_repository: OutlineRepository,
    source_repository: SourceRepository,
    *,
    outline_mode: Literal["project", "generate"] = "project",
    comment_repository: CommentRepository | None = None,
    run_id: uuid.UUID | None = None,
    author_id: uuid.UUID | None = None,
) -> None:
    """`author_id` (who started the run) is recorded as the author of the
    texts it wrote, in each section's history (issue #364)."""
    out_dir = work_dir / OUT_DIRNAME
    data = await _load_json(out_dir / "structure_graph.json")
    if data is None:
        return

    nodes_json: dict[str, dict[str, Any]] = data.get("nodes") or {}
    children_by_parent: dict[str, list[str]] = {}
    for edge in data.get("edges") or []:
        if len(edge) != 2:
            continue
        parent, child = edge
        children_by_parent.setdefault(parent, []).append(child)

    kb_index = await _load_json(out_dir / "kb_sources.json")
    citations = await _citation_index(kb_index)
    now = datetime.now(timezone.utc)

    if outline_mode == "generate":
        await _replace_outline_from_cli_graph(
            project, nodes_json, children_by_parent, out_dir, citations, outline_repository, now,
            comment_repository, run_id, author_id,
        )
    else:
        await _merge_cli_graph_into_outline(
            project, nodes_json, children_by_parent, out_dir, citations, outline_repository, now,
            comment_repository, run_id, author_id,
        )

    if kb_index is not None:
        await _sync_source_chunk_counts(project, kb_index, source_repository)


async def _merge_cli_graph_into_outline(
    project: Project,
    nodes_json: dict[str, dict[str, Any]],
    children_by_parent: dict[str, list[str]],
    out_dir: Path,
    citations: CitationIndex | None,
    outline_repository: OutlineRepository,
    now: datetime,
    comment_repository: CommentRepository | None = None,
    run_id: uuid.UUID | None = None,
    author_id: uuid.UUID | None = None,
) -> None:
    """`outline="project"`: the CLI structured this run from the project's
    own outline (`GenerationService._prepare_work_dir` only writes
    `book_structure.json` in this mode), so its keys line up with the
    outline's current tree shape - match by recomputed `cli_key` and update
    matched rows in place, inserting only the nodes the CLI subdivided on
    its own."""
    flat = await outline_repository.list(project.id)
    positioned = assign_positions(flat)
    by_cli_key = {node.cli_key: node for node in positioned if node.cli_key}
    next_order_by_parent: dict[uuid.UUID | None, int] = {}
    for node in positioned:
        next_order_by_parent[node.parent_id] = max(
            next_order_by_parent.get(node.parent_id, -1), node.order_index
        ) + 1

    async def walk(cli_key: str, parent_id: uuid.UUID | None) -> uuid.UUID:
        cli_node = nodes_json.get(cli_key) or {}
        node = by_cli_key.get(cli_key)
        if node is not None:
            changes, issues = await _matched_node_changes(
                node, cli_node, out_dir, cli_key, citations, run_id
            )
            if changes:
                # The key this node has in the run's graph is persisted with it (the module
                # docstring's `cli_key` story): the row is written column by column now.
                changes["cli_key"] = node.cli_key
                await _write_node(
                    outline_repository,
                    comment_repository,
                    node,
                    changes,
                    now,
                    issues=issues,
                    author_id=author_id,
                    run_id=run_id,
                )
            node_id = node.id
        else:
            order_index = next_order_by_parent.get(parent_id, 0)
            next_order_by_parent[parent_id] = order_index + 1
            new_node, issues = await _new_node(
                project, cli_node, parent_id, cli_key, out_dir, citations, order_index, now, run_id
            )
            created = await outline_repository.add(new_node)
            node_id = created.id
            await _record_new_text(outline_repository, created, author_id, run_id)
            if comment_repository is not None and issues is not None:
                await _write_new_node_reviews(
                    outline_repository, comment_repository, created, issues
                )

        for child_key in children_by_parent.get(cli_key, []):
            await walk(child_key, node_id)
        return node_id

    for root_key in children_by_parent.get("book", []):
        await walk(root_key, None)


async def _replace_outline_from_cli_graph(
    project: Project,
    nodes_json: dict[str, dict[str, Any]],
    children_by_parent: dict[str, list[str]],
    out_dir: Path,
    citations: CitationIndex | None,
    outline_repository: OutlineRepository,
    now: datetime,
    comment_repository: CommentRepository | None = None,
    run_id: uuid.UUID | None = None,
    author_id: uuid.UUID | None = None,
) -> None:
    """`outline="generate"`: the CLI structured this run entirely on its
    own (no project outline was ever sent to it), so its keys have no
    relationship to whatever the project's outline currently holds -
    matching by recomputed positional `cli_key` here would silently
    overwrite unrelated, possibly user-authored nodes (issue #65). Replace
    the whole outline instead, the same soft-delete-and-recreate `PUT
    /outline` already uses, so the previous outline stays recoverable in
    the database rather than merged/clobbered in place."""
    flat_nodes: list[OutlineNode] = []
    reviewed: list[tuple[OutlineNode, ImportedReview]] = []

    async def build(cli_key: str, parent_id: uuid.UUID | None, order_index: int) -> None:
        cli_node = nodes_json.get(cli_key) or {}
        node, issues = await _new_node(
            project, cli_node, parent_id, cli_key, out_dir, citations, order_index, now, run_id
        )
        flat_nodes.append(node)
        if issues is not None:
            reviewed.append((node, issues))
        for index, child_key in enumerate(children_by_parent.get(cli_key, [])):
            await build(child_key, node.id, index)

    for index, root_key in enumerate(children_by_parent.get("book", [])):
        await build(root_key, None, index)

    saved, _version = await outline_repository.replace_all(project.id, flat_nodes)
    for node in saved:
        await _record_new_text(outline_repository, node, author_id, run_id)
    if comment_repository is not None:
        for node, issues in reviewed:
            await _write_new_node_reviews(outline_repository, comment_repository, node, issues)


async def _record_new_text(
    outline_repository: OutlineRepository,
    node: OutlineNode,
    author_id: uuid.UUID | None,
    run_id: uuid.UUID | None,
) -> None:
    """The first version of a section this import created (issue #364). Its
    text is already committed: a failure here is logged and the import goes on
    (the text is kept as `earlier` at its next change)."""
    if not (node.content_markdown or "").strip():
        return
    try:
        await record_text(
            outline_repository,
            dataclass_replace(node, content_markdown=""),
            node.content_markdown,
            kind=VersionKind.RUN,
            author_id=author_id,
            run_id=run_id,
            now=node.updated_at,
        )
        await outline_repository.commit()
    except Exception:  # noqa: BLE001 - the history of a new section must not abort the import
        logger.exception("recording the first version of outline node %s failed", node.id)
        await outline_repository.rollback()


async def _write_new_node_reviews(
    outline_repository: OutlineRepository,
    comment_repository: CommentRepository,
    node: OutlineNode,
    issues: ImportedReview,
) -> None:
    """The review of a node created by this import (no cards to re-anchor;
    none to merge with)."""
    try:
        await sync_node_reviews(
            comment_repository, project_id=node.project_id, node_id=node.id, review=issues
        )
        await outline_repository.commit()
    except Exception:  # noqa: BLE001 - cards are best-effort
        logger.exception("importing the reviewer issues of outline node %s failed", node.id)
        await outline_repository.rollback()


async def import_single_node(
    project: Project,
    work_dir: Path,
    node_id: uuid.UUID,
    outline_repository: OutlineRepository,
    *,
    comment_repository: CommentRepository | None = None,
    run_id: uuid.UUID | None = None,
    author_id: uuid.UUID | None = None,
) -> bool:
    """Sync-back for a succeeded `regenerate_section` run (issue #11) - unlike
    `import_graph`, touches only the one node that was regenerated. A
    `--resume` run leaves every other leaf's `sections/<key>.md` untouched,
    so walking the whole graph here (as `import_graph` does) would needlessly
    bump every other node's `updated_at`.

    Deliberately does not propagate `title`/`summary` from the CLI node back
    onto the outline row the way `import_graph`'s `_matched_node_changes`
    does: this run's own `structure_graph.json` had its `summary` rewritten
    with the prompt modifier before the CLI ran (`GenerationService.
    _prepare_regenerate`), and echoing that back would permanently bake the
    modifier text into the node's real summary.

    Returns whether any content change was actually applied, so the caller
    (`GenerationService._import_target_node`) can revert the node's status
    when a "succeeded" run produced nothing to import - e.g. `sections/
    <cli_key>.md` never existed because the target was a non-leaf (issue
    #77; blocked at `RunService.regenerate_node` for new runs, kept here as
    a backstop for a run created before that check existed).
    """
    out_dir = work_dir / OUT_DIRNAME
    data = await _load_json(out_dir / "structure_graph.json")
    if data is None:
        return False

    flat = await outline_repository.list(project.id)
    positioned = {node.id: node for node in assign_positions(flat)}
    node = positioned.get(node_id)
    if node is None or not node.cli_key:
        return False

    citations = await _citation_index(await _load_json(out_dir / "kb_sources.json"))
    changes, issues = await _leaf_content_changes(out_dir, node.cli_key, citations, run_id)
    if not changes:
        return False
    await _write_node(
        outline_repository,
        comment_repository,
        node,
        changes,
        datetime.now(timezone.utc),
        issues=issues,
        author_id=author_id,
        run_id=run_id,
    )
    return True


# The review cards a citation check (issue #386) owns: the check's own finding, and the claim a
# revision left uncited, which the check takes back once the sentence cites an excerpt again.
CHECK_ISSUE_TYPES = frozenset({"unsupported_citation", "unsupported_claim"})


async def import_citation_check(
    project: Project,
    work_dir: Path,
    checked: dict[str, str],
    outline_repository: OutlineRepository,
    *,
    comment_repository: CommentRepository | None = None,
    run_id: uuid.UUID | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Sync-back of a succeeded `citation_check` run (issue #386, A4):
    `checked` maps each checked section's cli key to the hash of the text the
    run checked (as `GenerationService` wrote it into the work directory).
    Per section whose text is still that text: its citations' evidence
    (`rag_citations`, from the citation record the check wrote) and the
    check's review cards (`CHECK_ISSUE_TYPES` only - every other card and the
    rounds are left alone). The text itself is never written. A section
    edited (or removed) while it was being checked is skipped: its record
    describes a text that is gone. Returns `(imported keys, edited or removed keys, keys whose
    import failed)`."""
    out_dir = work_dir / OUT_DIRNAME
    citations = await _citation_index(await _load_json(out_dir / "kb_sources.json"))
    positioned = {node.cli_key: node for node in assign_positions(await outline_repository.list(project.id)) if node.cli_key}
    done: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    for key, digest in checked.items():
        node = positioned.get(key)
        current = await outline_repository.get_for_update(node.id) if node is not None else None
        if current is None or content_hash(current.content_markdown or "") != digest:
            await outline_repository.rollback()
            skipped.append(key)
            continue
        content = current.content_markdown or ""
        changes: dict[str, Any] = {}
        if citations is not None:
            try:
                record = await _load_json(out_dir / "section_citations" / f"{key}.json")
            except Exception:  # noqa: BLE001 - the evidence is not worth the section
                logger.exception("skipping the malformed citation record of section %s", key)
                record = None
            changes["rag_citations"] = _extract_citations(content, citations, record)
        try:
            if changes:
                await outline_repository.update(
                    dataclass_replace(current, **changes), fields=tuple(changes), commit=False
                )
            review = await _read_section_review(out_dir, key)
            if comment_repository is not None and review is not None:
                issues, _summary = await run_in_threadpool(parse_review, review, content, run_id)
                await sync_node_reviews(
                    comment_repository,
                    project_id=current.project_id,
                    node_id=current.id,
                    review=ImportedReview(issues=issues, run_id=run_id),
                    only_types=CHECK_ISSUE_TYPES,
                )
            await outline_repository.commit()
        except Exception:  # noqa: BLE001 - one section's failure must not stop the others
            logger.exception("importing the citation check of section %s failed", key)
            await outline_repository.rollback()
            failed.append(key)
            continue
        done.append(key)
    return done, skipped, failed
