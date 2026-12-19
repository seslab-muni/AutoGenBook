"""Validating a copy-editor's proposed edits and turning them into hunks.

A model proposes edits over the *masked* section (`engine.polish.protect`,
`⟦n⟧` tokens, one numbered paragraph per block). `plan_edits` checks each
edit on its own and returns the accepted ones as `textdiff.Hunk`s over the
*original* text, plus every rejected edit with its reason. An edit is
accepted only when all of these hold:

- it names an existing paragraph, changes something, and its `find` occurs
  exactly once in that paragraph;
- `find` and `replace` carry the same protected tokens in the same order and
  the same Markdown markup and line breaks;
- digits, number words and negations are unchanged (a correction never
  changes a fact);
- it is small: at most `MAX_EDIT_WORDS` words on either side, and a long
  `find` keeps at least `MIN_SIMILARITY` of its characters;
- it does not overlap an edit accepted before it.

Then the section as a whole: when the accepted edits would change more than
`MAX_CHANGED_SHARE` of the text, none is applied (the model was rewriting,
not correcting). `apply_plan` applies the hunks and checks that every
protected span is still byte-identical; otherwise it returns the original.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from typing import Any

from engine.agents.models import CopyEdit
from engine.assemble.citations import CitationIndex
from engine.polish.protect import Masked, protected_spans
from engine.util.textdiff import Hunk, apply_hunks

MAX_EDIT_WORDS = 20
MIN_SIMILARITY = 0.5
MAX_CHANGED_SHARE = 0.1
MIN_CHANGED_ALLOWANCE = 200  # characters a short section may always change

_WORD_RE = re.compile(r"\w+(?:['’]\w+)*")
# A number with its sign, separators and decimal part, and the word right after
# it (its unit): `-5`, `1,000`, `3.5 %`, `10 ms` must survive an edit unchanged.
_NUMBER_RE = re.compile(r"[-−+±]?\d+(?:[.,\u00a0\u202f ]\d+)*")
_AFTER_NUMBER_RE = re.compile(r"[\s,;:]*(%|‰|[^\W\d_]+)?")
# Line-start list/definition markers first (they include the line break), then inline markup.
_MARKUP_RE = re.compile(r"(?:^|\n)[ \t]*(?:[-+*:]|\d+[.)])(?=[ \t])|\*\*|~~|[*_`$#|>\[\]\n\\^~]")
_TOKEN_PIECE_RE = re.compile(r"⟦\d+⟧")
_NUMBER_WORDS = frozenset(
    """
    zero one two three four five six seven eight nine ten eleven twelve twenty thirty forty fifty hundred
    thousand million billion half double triple twice thrice first second third fourth fifth single
    nula jedna jeden jedno dva dvě tři čtyři pět šest sedm osm devět deset jedenáct dvanáct dvacet třicet
    sto tisíc milion miliarda polovina dvojnásobek trojnásobek první druhý druhá druhé třetí čtvrtý pátý
    jednoho jednomu jedním jedné jednou jedni jedny dvou dvěma třech třem třemi čtyř čtyřech čtyřem čtyřmi
    pěti šesti sedmi osmi devíti deseti dvaceti třiceti sta stech tisíce tisíci milionu milionů
    """.split()
)
_EN_NEGATIONS = frozenset({
    "not", "no", "never", "none", "nor", "cannot", "neither", "nothing", "without", "nobody", "nowhere",
    "hardly", "barely", "scarcely", "few", "little", "seldom", "rarely",
})
_CS_NEGATIONS = frozenset({
    "ne", "ani", "nikdy", "nic", "nikdo", "nikde", "nikam", "nijak", "žádný", "žádná", "žádné", "žádní", "žádného",
    "žádnou", "žádném", "žádnému", "žádných", "žádnými", "nejsem", "nejsi", "nejsme", "nejste", "nejsou", "nejde",
    "nejdou", "nejedná",
})
_CS_NEGATIVE_PREFIX_EXCEPTIONS = ("nej", "nebo", "než", "neboť", "nejen", "neb")
_BARE_CONTRACTIONS = frozenset(
    "dont doesnt didnt cant cannot couldnt wont wouldnt isnt arent wasnt werent hasnt havent hadnt shouldnt mustnt neednt".split()
)
_NEGATIVE_PREFIXES = ("un", "in", "im", "il", "ir", "non", "dis", "ne")


@dataclass(frozen=True)
class PlannedEdit:
    """An accepted edit: the hunk over the original text and its kind."""

    hunk: Hunk
    kind: str
    paragraph: int


@dataclass(frozen=True)
class RejectedEdit:
    paragraph: int
    find: str
    replace: str
    kind: str
    reason: str


@dataclass
class EditPlan:
    accepted: list[PlannedEdit] = field(default_factory=list)
    rejected: list[RejectedEdit] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied": [{**asdict(e.hunk), "kind": e.kind, "paragraph": e.paragraph} for e in self.accepted],
            "rejected": [asdict(r) for r in self.rejected],
        }


def _words(text: str) -> list[str]:
    return [w.casefold() for w in _WORD_RE.findall(text)]


def _numbers(text: str) -> list[str]:
    """Numbers with sign and separators, each with the word after it (its
    unit: `10 ms` vs `10 s`; a comma or space between them does not count, so
    `2020 we` -> `2020, we` passes), then number words, in order."""
    found = []
    for m in _NUMBER_RE.finditer(text):
        after = _AFTER_NUMBER_RE.match(text, m.end())
        unit = after.group(1) if after and after.group(1) else ""
        found.append(f"{' '.join(m.group().split())}|{unit.casefold()}")
    return found + [w for w in _words(text) if w in _NUMBER_WORDS]


def _negations(text: str) -> tuple[list[str], int]:
    """Negation words (English, Czech, contractions), and the number of Czech
    words with the negative prefix `ne-` (superlatives `nej-` and `nebo`,
    `než`, ... aside)."""
    words = _words(text)
    # `isn't`, `is’nt`, `isnt` and `cannot` are one negation, whatever the spelling.
    listed = sorted(
        "n't" if (re.search(r"n['’]t$|['’]nt$", w) or w in _BARE_CONTRACTIONS) else w
        for w in words
        if w in _EN_NEGATIONS or w in _CS_NEGATIONS or w in _BARE_CONTRACTIONS
        or re.search(r"n['’]t$|['’]nt$", w) or w.startswith("žádn")
    )
    prefixed = sum(
        1 for w in words
        if w.startswith("ne") and len(w) > 3 and w not in _CS_NEGATIONS and not w.startswith(_CS_NEGATIVE_PREFIX_EXCEPTIONS)
    )
    return listed, prefixed


def _negation_flip(find: str, replace: str) -> bool:
    """A negation added or removed (`is` -> `isn't`, `je` -> `není`,
    `jsou` -> `nejsou`, `vždy` -> `nikdy`, `likely` -> `unlikely`)."""
    if _negations(find) != _negations(replace):
        return True
    before, after = set(_words(find)), set(_words(replace))
    for added, removed in ((after - before, before), (before - after, after)):
        for word in added:
            if any(word.startswith(prefix) and word[len(prefix):] in removed for prefix in _NEGATIVE_PREFIXES):
                return True
    return False


def _cuts_a_token(text: str) -> bool:
    """`⟦` or `⟧` outside a whole `⟦n⟧` token: the edit splits a protected span."""
    rest = _TOKEN_PIECE_RE.sub("", text)
    return "⟦" in rest or "⟧" in rest


def _reason(paragraph: str, edit: CopyEdit, masked: Masked) -> str | None:
    find, replace = edit.find, edit.replace
    if not find or find == replace:
        return "noop"
    count = paragraph.count(find)
    if count == 0:
        return "not_found"
    if count > 1:
        return "ambiguous"
    if _cuts_a_token(find) or _cuts_a_token(replace) or masked.tokens_in(find) != masked.tokens_in(replace):
        return "protected"
    if _MARKUP_RE.findall(find) != _MARKUP_RE.findall(replace):
        return "markup"
    if _numbers(find) != _numbers(replace):
        return "number"
    if _negation_flip(find, replace):
        return "negation"
    if len(_words(find)) > MAX_EDIT_WORDS or len(_words(replace)) > MAX_EDIT_WORDS:
        return "too_long"
    if len(find) > 20 and SequenceMatcher(None, find, replace, autojunk=False).ratio() < MIN_SIMILARITY:
        return "drift"
    return None


def _original_offset(masked: Masked, masked_pos: int) -> int:
    """Offset in the original text of position `masked_pos` of the masked text
    (every token stands for its whole span)."""
    shift = 0
    for i in range(len(masked.spans)):
        token = masked.token(i)
        at = masked.text.find(token)
        if at < 0 or at >= masked_pos:
            break
        shift += len(masked.spans[i]) - len(token)
    return masked_pos + shift


def _unmask_fragment(masked: Masked, fragment: str) -> str:
    for i in masked.tokens_in(fragment):
        fragment = fragment.replace(masked.token(i), masked.spans[i], 1)
    return fragment


def paragraph_starts(text: str) -> list[int]:
    """Start offsets of the paragraphs `split_paragraphs` yields."""
    starts = [0]
    for m in re.finditer(r"\n\n", text):
        starts.append(m.end())
    return starts


def split_paragraphs(text: str) -> list[str]:
    return text.split("\n\n")


def plan_edits(original: str, masked: Masked, edits: list[CopyEdit]) -> EditPlan:
    """Validate `edits` (paragraph numbers 1-based over `masked.text`) and
    map the accepted ones onto `original`."""
    paragraphs = split_paragraphs(masked.text)
    starts = paragraph_starts(masked.text)
    plan = EditPlan()
    taken: list[tuple[int, int]] = []
    seen: set[tuple[int, str, str]] = set()
    for edit in edits:
        if (edit.p, edit.find, edit.replace) in seen:
            continue  # the same edit from another model (or chunk): once is enough
        seen.add((edit.p, edit.find, edit.replace))
        if not 1 <= edit.p <= len(paragraphs):
            plan.rejected.append(RejectedEdit(edit.p, edit.find, edit.replace, edit.type, "paragraph"))
            continue
        paragraph = paragraphs[edit.p - 1]
        reason = _reason(paragraph, edit, masked)
        if reason is None:
            m_start = starts[edit.p - 1] + paragraph.index(edit.find)
            m_end = m_start + len(edit.find)
            if any(a < m_end and m_start < b for a, b in taken):
                reason = "overlap"
            else:
                taken.append((m_start, m_end))
                start, end = _original_offset(masked, m_start), _original_offset(masked, m_end)
                hunk = Hunk(start, end, original[start:end], _unmask_fragment(masked, edit.replace))
                plan.accepted.append(PlannedEdit(hunk, edit.type, edit.p))
                continue
        plan.rejected.append(RejectedEdit(edit.p, edit.find, edit.replace, edit.type, reason))
    changed = sum(max(len(e.hunk.removed), len(e.hunk.added)) for e in plan.accepted)
    if plan.accepted and changed > max(MAX_CHANGED_SHARE * len(original), MIN_CHANGED_ALLOWANCE):
        plan.rejected += [
            RejectedEdit(e.paragraph, e.hunk.removed, e.hunk.added, e.kind, "section_share") for e in plan.accepted
        ]
        plan.accepted = []
    plan.accepted.sort(key=lambda e: e.hunk.start)
    return plan


def apply_plan(original: str, plan: EditPlan, index: CitationIndex | None = None) -> str:
    """`original` with the accepted hunks applied; the original itself when a
    protected span would not survive byte for byte (then `plan.accepted` is
    moved to `plan.rejected`)."""
    if not plan.accepted:
        return original
    result = apply_hunks(original, [e.hunk for e in plan.accepted])
    before = [original[s.start : s.end] for s in protected_spans(original, index)]
    after = [result[s.start : s.end] for s in protected_spans(result, index)]
    if before != after:
        plan.rejected += [
            RejectedEdit(e.paragraph, e.hunk.removed, e.hunk.added, e.kind, "protected_check") for e in plan.accepted
        ]
        plan.accepted = []
        return original
    return result
