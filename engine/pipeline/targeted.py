"""Targeted revision (issue #249): the reviser proposes paragraph operations,
the engine validates and applies them.

Instead of returning the whole section again, the reviser sees the section
masked (`engine.polish.protect`, `⟦k⟧` tokens for citations, formulas,
code, figures, links and headings) and numbered by paragraph, and returns
operations on the paragraph numbers it was shown:

- `replace` (p, find, text): `find`, exactly once in paragraph p, becomes
  `text`; both carry the same code, figures, links and headings in the same
  order (a citation or a formula may go with the claim it belongs to, and a
  citation may be added);
- `rewrite` (p, text): paragraph p's new text; it keeps the paragraph's code,
  figures, links and headings and borrows no other paragraph's formula, code,
  figure, link or heading;
- `insert_after` (p, text): a new paragraph after paragraph p (0: first);
- `delete` (p): paragraph p goes;
- `move_after` (p, to): paragraph p goes after paragraph `to` (0: first).

New text may cite with ordinary markers (the pipeline checks citations as for
any text) and may use any citation token, as often as it needs; every other
token stays unique. A paragraph is
the target of one `rewrite` or `delete`, or of any number of non-overlapping
`replace`s, and moves once. Each operation is checked on its own; a rejected
one is reported and leaves its paragraph as it was, so the text never loses
anything an operation did not validly remove. All accepted operations apply
at once against the numbering the reviser saw.
"""

from __future__ import annotations

import re

from dataclasses import asdict, dataclass, field
from typing import Any

from engine.agents.models import ParagraphOp
from engine.assemble.citations import CitationIndex, find_citations
from engine.polish.edits import split_paragraphs
from engine.polish.protect import Masked, TokenStyle, mask

OPS = ("replace", "rewrite", "insert_after", "delete", "move_after")


@dataclass(frozen=True)
class Rejected:
    op: str
    p: int
    reason: str
    find: str = ""
    text: str = ""


@dataclass
class OperationPlan:
    """The result: the revised text (the original when nothing applied), the
    operations taken and the ones refused with their reason."""

    text: str
    accepted: list[ParagraphOp] = field(default_factory=list)
    rejected: list[Rejected] = field(default_factory=list)
    paragraphs: int = 0

    @property
    def changed_share(self) -> float:
        """Share of the section's prose paragraphs a structural operation
        touched (rewritten, deleted or moved; each insert counts as one)."""
        if not self.paragraphs:
            return 0.0
        touched = {op.p for op in self.accepted if op.op in {"rewrite", "delete", "move_after"}}
        inserts = sum(1 for op in self.accepted if op.op == "insert_after")
        return min(1.0, (len(touched) + inserts) / self.paragraphs)

    def report(self) -> dict[str, Any]:
        return {
            "applied": [op.model_dump(exclude_defaults=True) for op in self.accepted],
            "rejected": [asdict(r) for r in self.rejected],
            "paragraphs": self.paragraphs,
            "changed_share": round(self.changed_share, 3),
        }


def numbered(masked: Masked) -> str:
    """The masked section as the reviser sees it: `[n] paragraph`."""
    return "\n\n".join(f"[{i}] {p}" for i, p in enumerate(split_paragraphs(masked.text), start=1))


def _citation_tokens(masked: Masked, index: CitationIndex | None) -> set[int]:
    """Tokens whose span is exactly one citation marker."""
    out: set[int] = set()
    for i, span in enumerate(masked.spans):
        found = find_citations(span, index)
        if len(found) == 1 and found[0].start == 0 and found[0].end == len(span):
            out.add(i)
    return out


def _new_text_problem(text: str, masked: Masked, allowed: set[int], citations: set[int]) -> str | None:
    """A reason to refuse `text` as new text: a broken token, a token neither
    in `allowed` nor a citation, or a protected span other than a citation
    used twice (citing a source again is fine)."""
    tokens = masked.tokens_in(text)
    stripped = text
    for i in tokens:
        stripped = stripped.replace(masked.token(i), "", 1)
    if "⟦" in stripped or "⟧" in stripped:
        return "broken_token"
    if any(i >= len(masked.spans) or (i not in allowed and i not in citations) for i in tokens):
        return "foreign_token"
    kept = [i for i in tokens if i not in citations]
    if len(kept) != len(set(kept)):
        return "duplicate_token"
    return None


def legend(masked: Masked, index: CitationIndex | None = None) -> str:
    """What each `⟦k⟧` stands for, one line each: a citation as it is
    written (the reviser may drop or reuse it), anything else by its kind and
    start (it must stay as it is)."""
    citations = _citation_tokens(masked, index)
    lines = []
    for i, span in enumerate(masked.spans):
        if i in citations:
            lines.append(f"{masked.token(i)} citation {span}")
            continue
        head = " ".join(span.split())
        head = head if len(head) <= 60 else head[:57] + "..."
        kind = _kind(span)
        note = "may go with its claim" if kind == "formula" else "keep"
        lines.append(f"{masked.token(i)} {kind} ({note}): {head}")
    return "\n".join(lines) or "(none)"


def _kind(span: str) -> str:
    text = span.lstrip()
    if text.startswith("!["):
        return "figure"
    if text.startswith("[fig:"):
        return "figure reference"
    if text.startswith(("$", "\\(", "\\[", "\\begin")):
        return "formula"
    if text.startswith(("`", "    ", "\t", "~~~")):
        return "code"
    if text.startswith("#"):
        return "heading"
    if text.startswith(("<", "[", "http")):
        return "link"
    return "layout"


def mask_section(body: str, index: CitationIndex | None = None) -> Masked:
    """The section masked as the reviser sees it (raises `MaskError` when it
    cannot be: the caller then revises the whole text)."""
    return mask(body, index, style=TokenStyle.BRACKET)


def plan_operations(body: str, ops: list[ParagraphOp], index: CitationIndex | None = None) -> OperationPlan:
    """Validate `ops` against `body` (numbered as `numbered(mask_section(body))`
    shows it) and apply the accepted ones."""
    masked = mask_section(body, index)
    paragraphs = split_paragraphs(masked.text)
    n = len(paragraphs)
    citations = _citation_tokens(masked, index)
    # What may go with the claim it belongs to: citations and formulas (an invented formula
    # is a grounding issue like any claim). Code, figures, links and headings stay.
    droppable = citations | {i for i, span in enumerate(masked.spans) if _kind(span) == "formula"}
    # Spans that are a block of their own (heading, table row, code block, display formula,
    # figure placement, layout block) must also stay alone on their line, in their order.
    blocks = {i for i, span in enumerate(masked.spans) if _is_block(span)}
    own = [set(masked.tokens_in(p)) for p in paragraphs]
    prose = sum(1 for p in paragraphs if _TOKEN_OR_SPACE_RE.sub("", p))
    plan = OperationPlan(text=body, paragraphs=max(prose, 1) if n else 0)

    new_text: dict[int, str] = {}  # p -> rewritten paragraph (masked)
    deleted: set[int] = set()
    replaced: dict[int, list[tuple[int, int, str]]] = {}  # p -> (start, end, new) in the masked paragraph
    inserts: dict[int, list[str]] = {}
    moves: dict[int, int] = {}

    def reject(op: ParagraphOp, reason: str) -> None:
        plan.rejected.append(Rejected(op.op, op.p, reason, op.find[:200], op.text[:200]))

    def kept_in_place(old: str, new: str) -> bool:
        """The paragraph's code, figures, links and headings are all in `new`, block spans
        in their order, and every run of block lines of `old` (a heading, the rows of a
        table, a code block) is in `new` unchanged, as whole lines."""
        old_tokens, new_tokens = masked.tokens_in(old), masked.tokens_in(new)
        if (set(old_tokens) - droppable) - set(new_tokens):
            return False
        if [i for i in old_tokens if i in blocks and i not in droppable] != [i for i in new_tokens if i in blocks and i not in droppable]:
            return False
        padded, present = f"\n{new}\n", set(new_tokens)
        for run in _block_runs(old, masked, blocks):
            # What is left of the run once dropped lines (a formula) are gone stays together, whole.
            kept = [line for line in run.split("\n") if masked.tokens_in(line)[0] in present]
            if kept and "\n" + "\n".join(kept) + "\n" not in padded:
                return False
        return True

    for op in ops:
        kind = op.op
        if kind not in OPS:
            reject(op, "unknown_op")
            continue
        low = 0 if kind == "insert_after" else 1
        if not low <= op.p <= n:
            reject(op, "paragraph")
            continue
        # A model often writes a protected span out instead of its token, and sometimes echoes
        # the paragraph label: take the span back as its token (the paragraph's own first; new
        # paragraphs only cite), drop the label.
        prefer = own[op.p - 1] if kind in {"replace", "rewrite"} else set()
        only = citations if kind == "insert_after" else None
        text = _LABEL_RE.sub("", op.text, count=1) if kind in {"rewrite", "insert_after"} else op.text
        text = _retokenize(text, masked, prefer, only)
        op = op.model_copy(update={"find": _retokenize(op.find, masked, prefer, None), "text": text})
        if kind == "replace":
            if op.p in new_text or op.p in deleted:
                reject(op, "conflict")
                continue
            paragraph = paragraphs[op.p - 1]
            if not op.find or op.find == op.text:
                reject(op, "noop")
                continue
            count = paragraph.count(op.find)
            if count != 1:
                reject(op, "not_found" if count == 0 else "ambiguous")
                continue
            if "\n\n" in op.text:
                reject(op, "paragraph_break")
                continue
            problem = _new_text_problem(op.text, masked, own[op.p - 1], citations)
            if problem:
                reject(op, problem)
                continue
            start = paragraph.index(op.find)
            end = start + len(op.find)
            if any(a < end and start < b for a, b, _ in replaced.get(op.p, [])):
                reject(op, "overlap")
                continue
            result = paragraph[:start] + op.text + paragraph[end:]
            if not kept_in_place(paragraph, result):
                reject(op, "protected")
                continue
            if _repeats(result, masked, citations):
                reject(op, "duplicate_token")
                continue
            replaced.setdefault(op.p, []).append((start, end, op.text))
        elif kind == "rewrite":
            if op.p in new_text or op.p in deleted or op.p in replaced:
                reject(op, "conflict")
                continue
            text = op.text.strip()
            if not text:
                reject(op, "empty")
                continue
            problem = _new_text_problem(text, masked, own[op.p - 1], citations)
            if problem:
                reject(op, problem)
                continue
            if not kept_in_place(paragraphs[op.p - 1], text):
                reject(op, "protected")
                continue
            new_text[op.p] = text
        elif kind == "insert_after":
            text = op.text.strip()
            if not text:
                reject(op, "empty")
                continue
            problem = _new_text_problem(text, masked, set(), citations)
            if problem:
                reject(op, problem)
                continue
            if any(masked.spans[i].strip() in text for i in blocks - citations):  # a heading, table, code block or figure copied
                reject(op, "duplicate_token")
                continue
            inserts.setdefault(op.p, []).append(text)
        elif kind == "delete":
            if op.p in new_text or op.p in deleted or op.p in replaced or op.p in moves:
                reject(op, "conflict")
                continue
            if own[op.p - 1] - droppable:  # a heading, figure, code block, table or link goes only by hand
                reject(op, "protected")
                continue
            deleted.add(op.p)
        elif kind == "move_after":
            # One move per paragraph, never onto or next to itself, never relative to a moving paragraph.
            if (op.p in moves or op.p in deleted or op.p in moves.values() or not 0 <= op.to <= n
                    or op.to in {op.p, op.p - 1} or op.to in moves):
                reject(op, "move")
                continue
            moves[op.p] = op.to
        plan.accepted.append(op)

    def apply_replaces(p: int) -> str:
        text = paragraphs[p - 1]
        for start, end, new in sorted(replaced.get(p, []), reverse=True):
            text = text[:start] + new + text[end:]
        return text

    final: dict[int, str] = {p: new_text.get(p) or apply_replaces(p) for p in range(1, n + 1) if p not in deleted}
    movers_after: dict[int, list[int]] = {}
    for p, to in moves.items():
        movers_after.setdefault(to, []).append(p)

    def place(p: int) -> list[str]:
        """Paragraph p (unless deleted) with what was inserted after it - wherever p ends up."""
        return ([final[p]] if p in final else []) + inserts.get(p, [])

    order: list[str] = [*inserts.get(0, [])]
    for m in sorted(movers_after.get(0, [])):
        order += place(m)
    for p in range(1, n + 1):
        if p not in moves:
            order += place(p)
        for m in sorted(movers_after.get(p, [])):
            order += place(m)
    result_masked = "\n\n".join(order)
    # Backstop: every non-citation span at most once (the per-operation rules should make this impossible).
    tokens = masked.tokens_in(result_masked)
    repeated = {i for i in tokens if tokens.count(i) > 1} - citations
    if repeated:
        plan.rejected += [Rejected(op.op, op.p, "duplicate_token") for op in plan.accepted]
        plan.accepted = []
        return plan
    plan.text = _unmask(masked, result_masked)
    if body.endswith("\n") and not plan.text.endswith("\n"):
        plan.text += "\n"
    return plan


_LABEL_RE = re.compile(r"^\s*\[\d+\]\s+")
_TOKEN_OR_SPACE_RE = re.compile(r"⟦\d+⟧|\s")


def _repeats(text: str, masked: Masked, citations: set[int]) -> bool:
    tokens = [i for i in masked.tokens_in(text) if i not in citations]
    return len(tokens) != len(set(tokens))


def _block_runs(paragraph: str, masked: Masked, blocks: set[int]) -> list[str]:
    """The runs of consecutive lines of `paragraph` that are each exactly one block token."""
    runs: list[list[str]] = []
    previous = False
    for line in paragraph.split("\n"):
        tokens = masked.tokens_in(line)
        is_block = len(tokens) == 1 and tokens[0] in blocks and line == masked.token(tokens[0])
        if is_block:
            if previous:
                runs[-1].append(line)
            else:
                runs.append([line])
        previous = is_block
    return ["\n".join(run) for run in runs]


def _is_block(span: str) -> bool:
    """A span that is a block of its own: it spans lines, or is a heading, table row, fenced or
    indented code, display formula or figure placement."""
    text = span.strip()
    return "\n" in text or text.startswith(("#", "|", "```", "~~~", "$$", "\\[", "\\begin", "![")) or span.startswith(("    ", "\t"))


def _retokenize(text: str, masked: Masked, prefer: set[int], only: set[int] | None) -> str:
    """`text` with each protected span written out verbatim replaced by its token, longest
    spans first; a span that occurs more than once maps to a token in `prefer` when it has
    one. `only` limits which tokens may be taken back (a new paragraph: only citations). A
    span ending in a word character or `/` matches only where the text does not go on (a URL
    is not the start of a longer one)."""
    if not text:
        return text
    by_span: dict[str, list[int]] = {}
    for i, span in enumerate(masked.spans):
        if span.strip() and (only is None or i in only):
            by_span.setdefault(span, []).append(i)
    for span in sorted(by_span, key=len, reverse=True):
        if span not in text:
            continue
        candidates = by_span[span]
        token = masked.token(next((i for i in candidates if i in prefer), candidates[0]))
        tail = r"(?![\w/])" if re.search(r"[\w/]$", span) else ""
        text = re.sub(re.escape(span) + tail, lambda _m: token, text)
    return text


def _unmask(masked: Masked, text: str) -> str:
    out = text
    for i in sorted(set(masked.tokens_in(text)), reverse=True):  # ⟦12⟧ before ⟦1⟧ cannot clash: tokens are delimited
        out = out.replace(masked.token(i), masked.spans[i])
    return out
