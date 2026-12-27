"""A chapter's summary and key terms, grounded in the chapter's own text.

`draft_digest(llm, chapter, ...)` asks one writer request for the chapter's
summary sentences and key terms. Each item comes with the section it rests
on and a short passage quoted verbatim from that section, and nothing is kept
on the model's word alone:

1. The quote must stand in the named section of this chapter
   (`engine.util.anchors.resolve_quote`, tolerant of typographic changes). If it
   does not, the item is dropped (`quote_not_found`). A key term must also occur
   in its section (`term_not_in_section`). A term the chapter already lists is
   dropped as a `duplicate`.
2. The citation-support judge (`engine.pipeline.support.judge_support`, issue
   #354) then checks each sentence and each "term: definition" against the
   paragraph around its quote, all in one request. `unsupported` is dropped.
   An item the judge gave no verdict is dropped too (`no_verdict`): better no
   entry than an unchecked one. `partial` is kept, as the citation check keeps
   it. With the citation check off (`AUTOGENBOOK_CITATION_CHECK=0`) only step 1
   runs, and the kept items say `unchecked`.

A key term points to the section of its quote: the one that defines it, or
that first uses it. The candidate terms are those the run already collected
(the writer's `key_terms` per section, the planned glossary's terms that occur
in the chapter), so terms are not extracted twice. Definitions written for
other chapters go into the prompt, so a term keeps one definition across the
book. Conflicts that remain (an author's edit, a different sense) are
reported by the glossary (`engine.assemble.glossary`), never resolved by it.

`out/digests.json` holds one entry per chapter key; the assembly renders it
(`--digests`), and the web API writes the authors' current digests there
before an export.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from engine.agents.base import Agent
from engine.agents.models import ChapterDigest
from engine.assemble.citations import find_citations
from engine.assemble.glossary import definition_key, term_key
from engine.pipeline.support import CitedPair, CitedSentence, judge_support
from engine.util.anchors import resolve_quote
from engine.util.fs import atomic_write_json, read_json

if TYPE_CHECKING:
    from engine.llm.client import LLMClient

DIGESTS_FILE = "digests.json"
DIGEST = Agent("book/digest", ChapterDigest, "book.digest", temperature=0.1, text_fields=("text", "definition"))
# The chapter text the writer is shown: longer chapters show each section's beginning.
CHAPTER_CHARS = 60000
EXCERPT_MIN = 400
EXCERPT_MAX = 1500
_FIGURE_LINE_RE = re.compile(r"^\s*!\[[^\]]*\]\(fig:[^)]*\)\s*$", re.MULTILINE)
_WORD_RE = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    body: str


@dataclass(frozen=True)
class Chapter:
    key: str
    title: str
    sections: tuple[Section, ...]

    @property
    def basis(self) -> str:
        return basis_hash(s.body for s in self.sections)


def basis_hash(texts: Iterable[str]) -> str:
    """What a digest was drafted from: the hash of its chapter's section texts in
    order (as stored: line ends normalised, outer whitespace trimmed). The web API
    computes the same over its sections to show that a chapter changed since."""
    digest = hashlib.sha256()
    for text in texts:
        digest.update(str(text or "").replace("\r\n", "\n").strip().encode("utf-8"))
        digest.update(b"\x1e")
    return digest.hexdigest()[:32]


def plain_text(body: str) -> str:
    """A section as the digest reads it: no citation markers, no figure lines."""
    matches = find_citations(body)
    out: list[str] = []
    pos = 0
    for match in matches:
        head = body[pos : match.start]
        out.append(head[:-1] if head.endswith(" ") and body[match.end : match.end + 1] in {".", ",", ";", ":", ")"} else head)
        pos = match.end
    out.append(body[pos:])
    text = _FIGURE_LINE_RE.sub("", "".join(out))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


@dataclass
class DigestOutcome:
    """A chapter's digest after the checks, as `digests.json` stores it."""

    summary: list[dict[str, str]] = field(default_factory=list)
    terms: list[dict[str, str]] = field(default_factory=list)
    dropped: list[dict[str, str]] = field(default_factory=list)
    stats: dict[str, dict[str, int]] = field(default_factory=dict)

    def entry(self, chapter: Chapter) -> dict[str, Any]:
        return {
            "title": chapter.title,
            "summary": self.summary,
            "terms": self.terms,
            "basis": chapter.basis,
            "dropped": self.dropped,
            "stats": self.stats,
            "drafted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }


def max_sentences(chapter: Chapter) -> int:
    words = sum(len(s.body.split()) for s in chapter.sections)
    return max(3, min(7, 3 + words // 2000))


def max_terms(chapter: Chapter) -> int:
    words = sum(len(s.body.split()) for s in chapter.sections)
    return max(4, min(12, 4 + words // 1000))


def _shown_sections(chapter: Chapter) -> str:
    texts = [plain_text(s.body) for s in chapter.sections]
    total = sum(len(t) for t in texts) or 1
    blocks = []
    for section, text in zip(chapter.sections, texts):
        if total > CHAPTER_CHARS:
            limit = max(1500, int(len(text) * CHAPTER_CHARS / total))
            if len(text) > limit:
                text = text[:limit].rsplit(" ", 1)[0] + " [...]"
        text = text.replace("<<<", "< < <").replace(">>>", "> > >")
        blocks.append(f"[{section.key}] {section.title}\n<<<\n{text}\n>>>")
    return "\n\n".join(blocks)


def _bullets(items: Iterable[str]) -> str:
    lines = [f"- {item}" for item in items if item.strip()]
    return "\n".join(lines) or "(none)"


def _stems(text: str) -> list[str]:
    return [w[: max(4, len(w) - 2)] if len(w) > 4 else w for w in _WORD_RE.findall(text.casefold())]


def occurs_in(term: str, text: str) -> bool:
    """Every word of `term` starts a word of `text`, allowing for inflected endings
    (Czech `služba` in `službou`): a loose test that the section uses the term."""
    words = set(_WORD_RE.findall(text.casefold()))
    stems = _stems(term)
    return bool(stems) and all(any(w.startswith(stem) for w in words) for stem in stems)


def _excerpt(text: str, start: int, end: int) -> str:
    """The paragraph around a quote, widened by neighbouring paragraphs to at
    least `EXCERPT_MIN` characters and cut to at most `EXCERPT_MAX`."""
    lo = text.rfind("\n\n", 0, start)
    lo = 0 if lo < 0 else lo + 2
    hi = text.find("\n\n", end)
    hi = len(text) if hi < 0 else hi
    while hi - lo < EXCERPT_MIN and (lo > 0 or hi < len(text)):
        if lo > 0:
            prev = text.rfind("\n\n", 0, max(0, lo - 2))
            lo = 0 if prev < 0 else prev + 2
        if hi < len(text) and hi - lo < EXCERPT_MIN:
            nxt = text.find("\n\n", hi + 2)
            hi = len(text) if nxt < 0 else nxt
    if hi - lo > EXCERPT_MAX:
        middle = (start + end) // 2
        lo = max(lo, middle - EXCERPT_MAX // 2)
        hi = min(hi, lo + EXCERPT_MAX)
    return text[lo:hi].strip()


def _clean(text: str) -> str:
    return " ".join(plain_text(str(text or "")).split())


async def draft_digest(
    llm: "LLMClient",
    chapter: Chapter,
    *,
    language_name: str,
    document_kind: str = "book",
    book_title: str = "",
    candidates: Sequence[str] = (),
    defined: Mapping[str, str] | None = None,
    judge: bool = True,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> DigestOutcome:
    """The chapter's digest: one writer request, the quote checks, one judge request."""
    defined = dict(defined or {})
    draft = await DIGEST.run(
        llm,
        {
            "language_name": language_name,
            "document_kind": document_kind,
            "book_title": book_title or "(untitled)",
            "chapter_title": chapter.title,
            "max_sentences": max_sentences(chapter),
            "max_terms": max_terms(chapter),
            "candidates": _bullets(dict.fromkeys(c.strip() for c in candidates)),
            "defined": _bullets(f"{term}: {definition}" for term, definition in defined.items()),
            "sections": _shown_sections(chapter),
        },
        node_key=chapter.key,
        model=model,
        reasoning_effort=reasoning_effort,
    )
    plain = {s.key: plain_text(s.body) for s in chapter.sections}
    outcome = DigestOutcome()
    counts = {kind: {"drafted": 0, "kept": 0} for kind in ("summary", "terms")}
    # (kind, item, excerpt) of everything that passed the deterministic checks.
    candidates_kept: list[tuple[str, dict[str, str], str]] = []

    def drop(kind: str, item: dict[str, str], reason: str) -> None:
        counts[kind][reason] = counts[kind].get(reason, 0) + 1
        outcome.dropped.append({"kind": kind, "reason": reason, **item})

    def anchored(kind: str, item: dict[str, str], quote: str) -> str | None:
        text = plain.get(item["section"])
        if text is None:
            drop(kind, item, "unknown_section")
            return None
        anchor = resolve_quote(text, quote)
        if anchor.get("start") is None or anchor.get("end") is None:
            drop(kind, item, "quote_not_found")
            return None
        return _excerpt(text, int(anchor["start"]), int(anchor["end"]))

    for sentence in draft.summary:
        item = {"text": _clean(sentence.text), "section": sentence.section.strip()}
        if not item["text"]:
            continue
        counts["summary"]["drafted"] += 1
        excerpt = anchored("summary", item, sentence.quote)
        if excerpt is not None:
            candidates_kept.append(("summary", item, excerpt))
    seen: set[str] = set()
    for term in draft.terms:
        item = {"term": _clean(term.term).strip(" .:;"), "definition": _clean(term.definition), "section": term.section.strip()}
        if not item["term"] or not item["definition"]:
            continue
        counts["terms"]["drafted"] += 1
        if term_key(item["term"]) in seen:
            drop("terms", item, "duplicate")
            continue
        excerpt = anchored("terms", item, term.quote)
        if excerpt is None:
            continue
        if not occurs_in(item["term"], plain[item["section"]]):
            drop("terms", item, "term_not_in_section")
            continue
        seen.add(term_key(item["term"]))
        candidates_kept.append(("terms", item, excerpt))

    verdicts: list[str] = ["unchecked"] * len(candidates_kept)
    if judge and candidates_kept:
        pairs = [
            CitedPair(
                CitedSentence(start=i, end=i + 1, text=(item["text"] if kind == "summary" else f"{item['term']}: {item['definition']}"),
                              keys=(f"S{i}",)),
                f"S{i}", excerpt,
            )
            for i, (kind, item, excerpt) in enumerate(candidates_kept)
        ]
        judged = await judge_support(llm, pairs, model=model, reasoning_effort=reasoning_effort, node_key=chapter.key)
        verdicts = [v.verdict if v is not None else "no_verdict" for v in judged]
    for (kind, item, _excerpt_text), verdict in zip(candidates_kept, verdicts):
        if verdict in {"unsupported", "no_verdict"}:
            drop(kind, item, verdict)
            continue
        counts[kind]["kept"] += 1
        (outcome.summary if kind == "summary" else outcome.terms).append({**item, "support": verdict})
    outcome.stats = counts
    return outcome


# ------------------------------------------------------------------ the file
def load_digests(out_dir: Path) -> dict[str, dict[str, Any]]:
    """`out/digests.json`'s chapters by key ({} when there is none)."""
    data = read_json(out_dir / DIGESTS_FILE)
    chapters = data.get("chapters") if isinstance(data, dict) else None
    return {str(k): v for k, v in chapters.items() if isinstance(v, dict)} if isinstance(chapters, dict) else {}


def save_digests(out_dir: Path, chapters: Mapping[str, Mapping[str, Any]], *, language: str) -> Path:
    path = out_dir / DIGESTS_FILE
    atomic_write_json(path, {"version": 1, "language": language, "chapters": dict(chapters)})
    return path


def defined_terms(chapters: Mapping[str, Mapping[str, Any]], *, besides: str) -> dict[str, str]:
    """Term -> definition of every other chapter's digest (the first chapter's wording of a term wins)."""
    out: dict[str, str] = {}
    keys: set[str] = set()
    for key, entry in chapters.items():
        if key == besides:
            continue
        for term in entry.get("terms") or []:
            name, definition = str(term.get("term") or "").strip(), str(term.get("definition") or "").strip()
            if name and definition and term_key(name) not in keys:
                keys.add(term_key(name))
                out[name] = definition
    return out


def conflicts(chapters: Mapping[str, Mapping[str, Any]]) -> int:
    """How many terms have more than one definition across the chapters."""
    seen: dict[str, set[str]] = {}
    for entry in chapters.values():
        for term in entry.get("terms") or []:
            name, definition = str(term.get("term") or ""), str(term.get("definition") or "")
            if name.strip() and definition.strip():
                seen.setdefault(term_key(name), set()).add(definition_key(definition))
    return sum(1 for defs in seen.values() if len(defs) > 1)
