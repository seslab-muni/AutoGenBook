"""Prompt-building helpers shared by the document pipelines."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Iterable

from engine.agents.models import Glossary
from engine.assemble.citations import CODE_RE, KEY_CHARS, KEY_PREFIXES, CitationIndex, find_citations
from engine.assemble.markdown import normalize_body, strip_writing_instructions
from engine.graph.doc_graph import DocGraph
from engine.graph.keys import ROOT
from engine.polish.typography import normalize as normalize_typography

# Page budget: a page is 40 typeset lines of ~90 characters. A Markdown
# paragraph is one source line, so a non-blank line counts ceil(len/90).
LINES_PER_PAGE = 40
CHARS_PER_LINE = 90
WORDS_PER_LINE = 13.5
LENGTH_TOLERANCE = 0.25

EQUATION_GUIDANCE = {
    1: "Avoid formulas; explain everything in words. Use an equation only when it cannot be avoided.",
    2: "Use formulas sparingly; prose carries the explanation and simple equations support it.",
    3: "Balance prose and formulas: equations state key relationships, prose explains them.",
    4: "Use formulas actively to state concepts precisely, always explained in the surrounding prose.",
    5: "Express concepts and relationships through equations wherever it helps; derive where appropriate.",
}


def effective_lines(text: str) -> int:
    return sum(max(1, math.ceil(len(line.strip()) / CHARS_PER_LINE)) for line in text.splitlines() if line.strip())


def target_lines(n_pages: float) -> int:
    return max(4, int(round(float(n_pages or 1.0) * LINES_PER_PAGE)))


def lines_to_words(lines: int) -> int:
    return max(40, int(round(lines * WORDS_PER_LINE)))


def word_count(text: str) -> int:
    return len(re.findall(r"\w+", text))


def equation_guidance(level: Any) -> str:
    try:
        return EQUATION_GUIDANCE[max(1, min(5, int(level)))]
    except (TypeError, ValueError):
        return EQUATION_GUIDANCE[3]


def outline_text(graph: DocGraph, *, focus: str | None = None, with_summaries: str = "focus-chapter", max_summary: int = 220) -> str:
    """Indented outline. Summaries are shown for the focus node's chapter only
    (titles elsewhere), which keeps prompts of 100-leaf books compact."""
    focus_chapter = None
    if focus is not None and focus != ROOT:
        chain = [focus] + graph.ancestors(focus)
        focus_chapter = next((k for k in chain if graph.parent.get(k) == ROOT), focus)
    lines: list[str] = []
    for key in graph.dfs():
        if key == ROOT:
            continue
        node = graph.nodes[key]
        depth = graph.depth(key)
        pages = node.get("n_pages")
        marker = "   <== THIS SECTION" if key == focus else ""
        page_text = f" ({float(pages):g} p.)" if isinstance(pages, (int, float)) else ""
        lines.append(f"{'  ' * (depth - 1)}{key} {node.get('title', '')}{page_text}{marker}")
        show = with_summaries == "all" or (
            with_summaries == "focus-chapter" and focus_chapter is not None
            and (key == focus_chapter or focus_chapter in graph.ancestors(key))
        )
        summary = strip_writing_instructions(str(node.get("summary") or ""))
        if show and summary:
            short = summary if len(summary) <= max_summary else summary[: max_summary - 3].rstrip() + "..."
            lines.append(f"{'  ' * depth}- {short}")
    return "\n".join(lines) or "(no outline)"


def glossary_text(glossary: Glossary | None, max_chars: int = 4000) -> str:
    if glossary is None:
        return "(none)"
    parts: list[str] = []
    if glossary.terms:
        parts.append("Terms:")
        parts += [f"- {t.term}: {t.definition}" + (f" ({t.note})" if t.note else "") for t in glossary.terms]
    if glossary.notation:
        parts.append("Notation:")
        parts += [f"- {n.symbol}: {n.meaning}" for n in glossary.notation]
    if glossary.audience:
        parts.append(f"Audience: {glossary.audience}")
    if glossary.tone:
        parts.append(f"Tone: {glossary.tone}")
    if glossary.conventions:
        parts.append("Conventions:")
        parts += [f"- {c}" for c in glossary.conventions]
    text = "\n".join(parts) or "(none)"
    return text if len(text) <= max_chars else text[: max_chars - 3] + "..."


NO_BODY_HEADINGS = (
    "Do not use headings, title lines or horizontal rules inside the body: the outline is the document's only structure. "
    "Where a topic shift needs a signpost, start that paragraph with a short bold lead-in phrase ending with a period "
    "and continue the text in the same paragraph, e.g. `**Resource integration.** Value emerges when ...`. "
    "Never put a title on its own line (not even in bold or italics) and never separate blocks with `---`."
)


def heading_rule(graph: DocGraph, key: str, *, allow: bool = False) -> str:
    # Default: no body headings (`RunConfig.body_headings`), so the outline the
    # user authored is the whole hierarchy of the Markdown and the PDF. When
    # allowed, the node's own heading is level depth+1 in the assembled
    # document, so body sub-headings start one level below it; past `######`
    # there is none.
    if not allow:
        return NO_BODY_HEADINGS
    level = graph.depth(key) + 2
    if level > 6:
        return "Do not use headings inside the body."
    return f"Use sub-headings only if the section is long, starting at level {'#' * level} (never higher)."


_FENCE_WRAP_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*)\n```\s*$", re.DOTALL | re.IGNORECASE)


def unwrap_fence(body: str) -> str:
    """`\\r\\n` -> `\\n`, trimmed, and a code fence around the whole body removed."""
    text = (body or "").replace("\r\n", "\n").strip()
    match = _FENCE_WRAP_RE.match(text)
    return match.group(1).strip() if match else text


def clean_body(
    body: str,
    title: str,
    graph: DocGraph,
    key: str,
    index: CitationIndex,
    *,
    language: str | None,
    allow_headings: bool = False,
    lead_ins: bool = True,
) -> str:
    """Normalise a model-written body: unwrap a whole-body code fence, repair
    malformed citation markers, rewrite `\\cite{}` and `\\footnote{Source:
    RID:...}` into `[cite_key]` markers, drop a repeated title heading, flatten
    (or, with `allow_headings`, re-level) body headings (`lead_ins=False`,
    slides: ATX headings only), and apply the typography of `language`
    (`engine.polish.typography`)."""
    text = unwrap_fence(body)
    text = repair_citation_markers(text, index)
    text = single_key_citations(text, index)
    level = min(6, graph.depth(key) + 1)
    text = normalize_body(text, title, level, allow_headings=allow_headings, lead_ins=lead_ins)
    return normalize_typography(text, language, index)


_KEY_LIST = rf"[{KEY_CHARS}]+(?:\s*[,;]\s*[{KEY_CHARS}]+)*"
# `[**key**]`, `[*key*]`, `**[key]**`, `*[key]*`, and a bracket glued
# to the word before it (`word[key]`): forms models write that the citation
# grammar (`engine.assemble.citations`) rightly does not read as markers.
_WRAPPED_MARKER_RE = re.compile(
    rf"(?:(?P<outer>\*\*|\*)\[(?P<a>{_KEY_LIST})\](?P=outer)"
    rf"|\[(?P<inner>\*\*|\*)(?P<b>{_KEY_LIST})(?P=inner)\]"
    rf"|(?<=\w)\[(?P<c>{_KEY_LIST})\](?![(\[]))"
)


# `[`key`]`: the key in a code span inside the brackets (fenced blocks excluded).
_CODE_QUOTED_MARKER_RE = re.compile(rf"\[`(?P<b>{_KEY_LIST})`\]")
_FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)


def _citation_tokens(body: str, index: CitationIndex, *, known_only: bool = False) -> bool:
    tokens = [t.strip() for t in re.split(r"[,;]", body) if t.strip()]
    return bool(tokens) and all(index.known(t) or (not known_only and t.startswith(KEY_PREFIXES)) for t in tokens)


def repair_citation_markers(text: str, index: CitationIndex) -> str:
    """Rewrite emphasised, code-quoted or glued citation markers outside code
    into plain `[key]` markers preceded by a space. Only bodies whose every
    token is a citation key (known to `index`, or with a key prefix) are
    touched (a glued bracket only when the index knows every key); `a[i]`,
    `data[ref_count]` or `**[note]**` stay as they are."""
    text = _repair_outside(_FENCE_RE, _CODE_QUOTED_MARKER_RE, text, index)
    return _repair_outside(CODE_RE, _WRAPPED_MARKER_RE, text, index)


def _repair_outside(code_re: re.Pattern[str], marker_re: re.Pattern[str], text: str, index: CitationIndex) -> str:
    out: list[str] = []
    pos = 0
    for code in [*code_re.finditer(text), None]:
        end = code.start() if code is not None else len(text)
        out.append(marker_re.sub(lambda m: _repair(m, index), text[pos:end]))
        if code is not None:
            out.append(code.group())
            pos = code.end()
    return "".join(out)


def _repair(match: re.Match[str], index: CitationIndex) -> str:
    groups = match.groupdict()
    body = groups.get("a") or groups.get("b") or groups.get("c") or ""
    # A bracket glued to a word is a citation only when the index knows every
    # key (`data[ref_count]` is code-like prose, not a marker to strip later).
    glued = bool(groups.get("c"))
    if not _citation_tokens(body, index, known_only=glued):
        return match.group()
    before = match.string[match.start() - 1] if match.start() > 0 else ""
    space = " " if before and not before.isspace() and before not in "([" else ""
    return f"{space}[{body}]"


def single_key_citations(text: str, index: CitationIndex) -> str:
    """Every citation marker outside code becomes one `[cite_key]` bracket per
    key, separated by spaces: `\\cite{a,b}`, `\\footnote{Source: RID:...}` and
    `[a; b]` alike: the one form the stored section text uses. Code spans and
    blocks are left alone."""
    out: list[str] = []
    pos = 0
    matches = find_citations(text, index)
    starts = {m.start for m in matches}
    for match in matches:
        keys = list(dict.fromkeys(index.canonical(k) for k in match.keys))
        if match.form == "bracket" and keys == match.keys and len(keys) == 1:
            continue
        before = text[pos : match.start]
        rendered = " ".join(f"[{k}]" for k in keys)
        if before and not before[-1].isspace() and before[-1] not in "([":
            rendered = " " + rendered  # `word\cite{k}` -> `word [k]`: a bracket glued to a word is no citation
        if text[match.end : match.end + 1] in ("[", "(") or match.end in starts:
            rendered += " "  # `\cite{a}\cite{b}` / `\cite{a}(p. 5)`: not a link, still two citations
        out += [before, rendered]
        pos = match.end
    out.append(text[pos:])
    return "".join(out)


def invalid_citations(body: str, index: CitationIndex) -> list[str]:
    bad: list[str] = []
    for match in find_citations(body, index):
        for token in match.keys:
            if not index.known(token) and token not in bad:
                bad.append(token)
    return bad


def strip_new_invalid_citations(text: str, reference: str, index: CitationIndex) -> tuple[str, list[str]]:
    """`text` without the citations of keys that are not in `index` and not
    already in `reference` (the text it was made from): the keys a model
    invented in this step, also returned. Keys `reference` already had are
    left for whoever flagged them there."""
    known = set(invalid_citations(reference, index))
    bad = [k for k in invalid_citations(text, index) if k not in known]
    return (strip_citations(text, bad, index) if bad else text), bad


def strip_citations(body: str, tokens: Iterable[str], index: CitationIndex | None = None) -> str:
    """Remove the given citation tokens (hallucinated keys) from the markers
    `invalid_citations` found - the same spans, so code blocks and link
    labels are never touched. A marker left without keys disappears together
    with the space before it."""
    drop = set(tokens)
    out: list[str] = []
    pos = 0
    for match in find_citations(body, index or CitationIndex()):
        if not any(k.strip() in drop for k in match.keys):
            continue
        out.append(body[pos : match.start])
        kept = [k.strip() for k in match.keys if k.strip() not in drop]
        if kept:
            out.append(" ".join(f"[{k}]" for k in kept))
        elif out and out[-1].endswith(" "):
            out[-1] = out[-1].rstrip(" ")
        pos = match.end
    out.append(body[pos:])
    return "".join(out)


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


_SENTENCE_END_RE = re.compile(r"(?<=[.!?…])\s+|\n")


def removed_sentences(before: str, after: str, *, limit: int = 3000) -> str:
    """The sentences of `before` that `after` no longer has (whitespace
    ignored), one per line, cut at `limit` characters: what a revision took
    out, for the reviewer who checks it lost nothing the brief needs."""
    def sentences(text: str) -> list[str]:
        return [" ".join(s.split()) for s in _SENTENCE_END_RE.split(text) if s.strip()]

    kept = set(sentences(after))
    flat = " ".join(after.split())
    # A line or sentence of the old text still there (also inside a longer one) was not removed.
    gone = [s for s in sentences(before) if s not in kept and s not in flat]
    out: list[str] = []
    size = 0
    for sentence in gone:
        if size + len(sentence) > limit:
            out.append(f"... and {len(gone) - len(out)} more")
            break
        out.append(f"- {sentence}")
        size += len(sentence) + 3
    return "\n".join(out) or "(nothing removed)"


# Issue #372: a required fix that says nothing needs changing, and nothing else: "None. This is
# correct.", "No change needed.", "Keep as is.", "Žádná změna není nutná." Such an issue would be a card
# with nothing for the author to do. The whole fix must say so: a fix that goes on ("No change needed;
# the term should be replaced", "No immediate fix required, but consider an example") asks for
# something, however it is worded, and is kept.
_NO_OP = (
    r"(?:none|n/?a|nothing|ok|okay)(?: (?:is |are )?(?:required|needed|necessary|to (?:fix|change))|"
    r" needs to (?:be )?(?:fixed|changed))?(?: (?:here|now|at this (?:time|stage)))?"
    r"|no (?:\w+ )?(?:fix|change|action|edit|correction|revision|update|modification)s?"
    r"(?: (?:is |are )?(?:strictly |currently |really )?(?:required|needed|necessary))?(?: (?:here|now|at this (?:time|stage)))?"
    r"|not (?:strictly )?(?:required|needed|necessary)(?: (?:here|now|at this (?:time|stage)))?"
    r"|(?:keep|leave)(?: it)? as(?: it)? is|(?:it is |this is )?(?:fine|ok|okay|acceptable) as (?:it is|is|written)"
    r"|(?:this|it|the (?:text|sentence|section|term|reference|passage|wording))(?: is| reads)(?: already)?"
    r" (?:correct|fine|valid|accurate|acceptable|consistent)(?: as (?:it is|is|written))?"
    r"|žádn[áéý] (?:změn[ay]|úprav[ay]|oprav[ay]|akce)(?: (?:není|nejsou) (?:nutn[áé]|potřeb(?:a|n[áéý])|třeba))?"
    r"|beze? (?:změn[y]?|úprav)|nic(?: není)? (?:třeba|potřeba|nutné)(?: měnit)?|není (?:třeba|potřeba|nutné)(?: nic)?(?: měnit)?"
    r"|není nutná žádná (?:úprava|změna)|nic|netřeba|ponechat(?: beze změny| jak je)?"
    r"|(?:to )?je správně"
)
_NO_FIX_RE = re.compile(rf"\W*(?:{_NO_OP})(?:\W+(?:{_NO_OP}))*\W*", re.IGNORECASE)


# The longest no-op seen is about 40 characters. Past this the text says more, and the repeated
# pattern could backtrack exponentially on a degenerate input ("nic není třeba " twenty times).
_NO_OP_MAX = 200


def no_fix_needed(required_fix: str) -> bool:
    """Whether a review issue's required fix says that nothing needs to change, and nothing more (issue #372)."""
    text = (required_fix or "").strip()
    return 0 < len(text) <= _NO_OP_MAX and bool(_NO_FIX_RE.fullmatch(text))
