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
        """Share of the original paragraphs a structural operation touched
        (rewritten, deleted or moved; each insert counts as one)."""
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
    plan = OperationPlan(text=body, paragraphs=n)
    citations = _citation_tokens(masked, index)
    # What may go with the claim it belongs to: citations and formulas (an invented formula
    # is a grounding issue like any claim). Code, figures, links and headings stay.
    droppable = citations | {i for i, span in enumerate(masked.spans) if _kind(span) == "formula"}
    own = [set(masked.tokens_in(p)) for p in paragraphs]

    new_text: dict[int, str] = {}  # p -> rewritten paragraph (masked)
    deleted: set[int] = set()
    replaced: dict[int, list[tuple[int, int, str]]] = {}  # p -> (start, end, new) in the masked paragraph
    inserts: dict[int, list[str]] = {}
    moves: dict[int, int] = {}

    def reject(op: ParagraphOp, reason: str) -> None:
        plan.rejected.append(Rejected(op.op, op.p, reason, op.find[:200], op.text[:200]))

    for op in ops:
        # A model often writes a protected span out instead of its token: take it back as the token.
        op = op.model_copy(update={"find": _retokenize(op.find, masked), "text": _retokenize(op.text, masked)})
        kind = op.op
        if kind not in OPS:
            reject(op, "unknown_op")
            continue
        low = 0 if kind == "insert_after" else 1
        if not low <= op.p <= n:
            reject(op, "paragraph")
            continue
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
            # Code, figures, links and headings stay as they are; citations and formulas may go, citations come.
            kept = [i for i in masked.tokens_in(op.text) if i not in citations]
            if [i for i in masked.tokens_in(op.find) if i not in droppable] != [i for i in kept if i not in droppable] or not set(kept) <= set(masked.tokens_in(op.find)):
                reject(op, "protected")
                continue
            start = paragraph.index(op.find)
            end = start + len(op.find)
            if any(a < end and start < b for a, b, _ in replaced.get(op.p, [])):
                reject(op, "overlap")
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
            # Code, figures, links and headings of the paragraph stay; citations and formulas may go.
            if (own[op.p - 1] - droppable) - set(masked.tokens_in(text)):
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
            inserts.setdefault(op.p, []).append(text)
        elif kind == "delete":
            if op.p in new_text or op.p in deleted or op.p in replaced or op.p in moves:
                reject(op, "conflict")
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
    order: list[str] = [*inserts.get(0, [])]
    movers_after: dict[int, list[int]] = {}
    for p, to in moves.items():
        movers_after.setdefault(to, []).append(p)
    order += [final[p] for p in sorted(movers_after.get(0, []))]
    for p in range(1, n + 1):
        if p not in moves and p in final:
            order.append(final[p])
        order += [final[m] for m in sorted(movers_after.get(p, [])) if m in final]
        order += inserts.get(p, [])
    result_masked = "\n\n".join(order)
    # A token may occur twice only when it is a citation (citing the same source again is fine).
    tokens = masked.tokens_in(result_masked)
    repeated = {i for i in tokens if tokens.count(i) > 1} - citations
    if repeated:  # e.g. a rewrite kept a formula that a replace elsewhere also kept: refuse everything
        plan.rejected += [Rejected(op.op, op.p, "duplicate_token") for op in plan.accepted]
        plan.accepted = []
        return plan
    plan.text = _unmask(masked, result_masked)
    if body.endswith("\n") and not plan.text.endswith("\n"):
        plan.text += "\n"
    return plan


def _retokenize(text: str, masked: Masked) -> str:
    """`text` with every protected span written out verbatim replaced by its
    token (longest spans first; a citation written several times maps to its
    first token, which is the same marker)."""
    if not text:
        return text
    for i in sorted(range(len(masked.spans)), key=lambda i: -len(masked.spans[i])):
        span = masked.spans[i]
        if span.strip() and span in text:
            text = text.replace(span, masked.token(i))
    return text


def _unmask(masked: Masked, text: str) -> str:
    out = text
    for i in sorted(set(masked.tokens_in(text)), reverse=True):  # ⟦12⟧ before ⟦1⟧ cannot clash: tokens are delimited
        out = out.replace(masked.token(i), masked.spans[i])
    return out
