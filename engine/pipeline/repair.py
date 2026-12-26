"""Repairing an unsupported citation (A2b): a sentence the citation check found
its cited excerpt does not state is, in this order,

1. **re-cited**: the project's sources are searched for the sentence, and when
   the check finds that one of the excerpts found (not one the sentence already
   cites) states it, the unsupported key in its marker is replaced by that
   excerpt's key - the words of the sentence stay exactly as they were;
2. **rewritten** (only with `rewrite`; off by default, `AUTOGENBOOK_CITATION_REWRITE`): else the sentence is rewritten to what its cited excerpt does
   say (the reviser model, given only that sentence and that excerpt), and kept
   only when the check finds the excerpt states the new sentence and its
   citation markers are exactly the old ones;
3. **left**: else nothing is changed here; the review loop's reviser gets the
   issue as before (#366: it may soften the claim or remove the citation, which
   leaves an "Unsupported claim" card).

Nothing changes what the text asserts without a record: each repair says which
of the three happened, the sentence before and after, and the key before and
after (`Repair`); the review loop writes them into the round
(`engine/pipeline/rounds.py`: outcomes `recited` / `rewritten`).
"""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Sequence

from engine.pipeline.support import CitedPair, Excerpts, Finding, judge_support

if TYPE_CHECKING:  # pragma: no cover
    from engine.assemble.citations import CitationIndex
    from engine.llm.client import LLMClient
    from engine.retrieval.kb import KnowledgeBase

# Candidate excerpts judged per unsupported sentence: the best few the search finds.
CANDIDATES = 3
_MARKER_RE = re.compile(r"\[[^\[\]\n]+\]")


@dataclass(frozen=True)
class Candidate:
    """An excerpt the search found: its citation key and its text."""

    key: str
    text: str
    title: str = ""


@dataclass(frozen=True)
class Repair:
    """What happened to one unsupported sentence: `outcome` is `recited`,
    `rewritten` or `left`; `before`/`after` the sentence's whole span in the
    body (its markers included); `keys` the unsupported keys; `new_key` the
    key it cites instead (`recited`); `note` a line for the record."""

    finding: Finding
    outcome: str
    before: str
    after: str
    keys: tuple[str, ...]
    new_key: str = ""
    note: str = ""
    issue: Any = None  # the review issue the repair answered (`ReviewIssue`), when there was one


Search = Callable[[str], Awaitable[Sequence[Candidate]]]
Rewrite = Callable[[str, str], Awaitable[str]]
# Whether a rewrite only narrows the sentence or corrects a detail to its excerpt - never a different claim.
Faithful = Callable[[str, str], Awaitable[bool]]


def _recite_span(body: str, finding: Finding, new_key: str, index: "CitationIndex") -> str:
    """The sentence's span with each marker naming an unsupported key rewritten
    to cite `new_key` in its place (the marker's other keys kept)."""
    s = finding.sentence
    bad = set(finding.keys)
    out = []
    at = s.start
    for start, end, written in s.markers:
        if not any(index.canonical(token) in bad for token in written):
            continue
        kept = [token for token in written if index.canonical(token) not in bad]
        if new_key not in (index.canonical(t) for t in kept):
            kept.append(new_key)
        out.append(body[at:start])
        out.append("[" + "; ".join(kept) + "]")
        at = end
    out.append(body[at:s.end])
    return "".join(out)


def _markers(text: str) -> list[str]:
    return _MARKER_RE.findall(text)


async def repair_findings(
    body: str,
    findings: Sequence[Finding],
    *,
    context: str,
    index: "CitationIndex",
    kb: "KnowledgeBase | None",
    llm: "LLMClient",
    search: Search,
    rewrite: Rewrite | None,
    faithful: Faithful | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    node_key: str | None = None,
) -> tuple[str, list[Repair]]:
    """`body` with its unsupported sentences repaired where the evidence allows,
    and a `Repair` per finding (see the module docstring). One judge request for
    every candidate excerpt of every sentence, one rewrite request and one judge
    request per sentence that could not be re-cited."""
    if not findings:
        return body, []
    # 1. Re-cite: candidates for every sentence, judged in one request.
    # Each candidate is judged against the excerpt every later check reads for its key (the
    # section's own excerpt under it, else the knowledge base's chunk or page) - the text the search
    # returned only when the key has none - so a re-citation keeps its verdict to the final check.
    excerpts = Excerpts(context, kb, {})
    candidates: dict[int, list[Candidate]] = {}
    pairs: list[CitedPair] = []
    owners: list[tuple[int, Candidate]] = []
    for number, finding in enumerate(findings):
        found = []
        for c in await search(finding.sentence.text):
            key = index.canonical(c.key)
            if key in finding.sentence.keys:
                continue
            text = (excerpts.get(key, finding.sentence.text) or c.text).strip()
            if text:
                found.append(dataclasses.replace(c, key=key, text=text))
        candidates[number] = found[:CANDIDATES]
        for candidate in candidates[number]:
            pairs.append(CitedPair(finding.sentence, candidate.key, candidate.text))
            owners.append((number, candidate))
    verdicts = await judge_support(llm, pairs, model=model, reasoning_effort=reasoning_effort, node_key=node_key) if pairs else []
    recited: dict[int, Candidate] = {}
    for (number, candidate), verdict in zip(owners, verdicts):
        if number not in recited and verdict is not None and verdict.verdict == "supported":
            recited[number] = candidate
    # 2. Rewrite what could not be re-cited, to what its cited excerpt says.
    rewritten: dict[int, str] = {}
    checks: list[CitedPair] = []
    pending: list[tuple[int, str]] = []
    for number, finding in enumerate(findings):
        if number in recited or rewrite is None:
            continue
        key = finding.keys[0]
        excerpt = (excerpts.get(key, finding.sentence.text) or "").strip()
        if not excerpt:
            continue
        span = body[finding.sentence.start:finding.sentence.end]
        new = (await rewrite(span, excerpt)).strip()
        if not new or new == span or sorted(_markers(new)) != sorted(_markers(span)):
            continue  # nothing usable: a citation must not be dropped or invented here
        if faithful is not None and not await faithful(span, new):
            continue  # another claim, not this one narrowed or corrected: left to the reviser
        plain = re.sub(r"\s+", " ", _MARKER_RE.sub(" ", new)).strip()
        plain = re.sub(r"\s+([.,;:!?…)])", r"\1", plain)
        checks.append(CitedPair(dataclasses.replace(finding.sentence, text=plain), key, excerpt))
        pending.append((number, new))
    verdicts = await judge_support(llm, checks, model=model, reasoning_effort=reasoning_effort, node_key=node_key) if checks else []
    for (number, new), verdict in zip(pending, verdicts):
        if verdict is not None and verdict.verdict == "supported":
            rewritten[number] = new
    # 3. Apply, from the end of the body, so earlier spans keep their offsets.
    repairs: list[Repair] = []
    edits: list[tuple[int, int, str]] = []
    for number, finding in enumerate(findings):
        s = finding.sentence
        span = body[s.start:s.end]
        if number in recited:
            candidate = recited[number]
            after = _recite_span(body, finding, index.canonical(candidate.key), index)
            source = candidate.title or candidate.key
            repairs.append(Repair(finding, "recited", span, after, finding.keys, index.canonical(candidate.key),
                                  f"Cited {source} instead: the check found its excerpt states the sentence."))
            edits.append((s.start, s.end, after))
        elif number in rewritten:
            repairs.append(Repair(finding, "rewritten", span, rewritten[number], finding.keys, "",
                                  "Rewritten to what the cited excerpt states: the check found it supports the new sentence."))
            edits.append((s.start, s.end, rewritten[number]))
        else:
            repairs.append(Repair(finding, "left", span, span, finding.keys))
    for start, end, text in sorted(edits, reverse=True):
        body = body[:start] + text + body[end:]
    return body, repairs
