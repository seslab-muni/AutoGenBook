"""Figure captions as sources print them: "Figure 3.2: ...", "Obr. 3 – ...",
"Abb. 2.1 ...", "Exhibit 4", "Chart 1"."""

from __future__ import annotations

import re
from dataclasses import dataclass

_FIGURE_WORDS = (
    r"fig(?:ure)?s?|obr(?:ázek|azek|\.)?|obrázok|abb(?:ildung)?|graf|chart|diagram|schéma|schema|exhibit|illustration"
    r"|plate|image|scheme|rys(?:unek)?|ilustrace"
)
_TABLE_WORDS = r"tab(?:le|ulka|elle|\.)?"
_NUMBER = r"[A-Z]?\d+(?:[.\-–]\d+)*[a-z]?"
CAPTION_RE = re.compile(
    rf"^\s*(?P<word>{_FIGURE_WORDS}|{_TABLE_WORDS})\.?\s*(?P<number>{_NUMBER})\s*(?:[:.\-–—|]\s*|\s+(?=[A-ZÀ-Ž(\"“]))(?P<rest>.*)$",
    re.IGNORECASE,
)
_TABLE_RE = re.compile(rf"^{_TABLE_WORDS}$", re.IGNORECASE)


@dataclass(frozen=True)
class Caption:
    label: str  # "Figure 3.2"
    text: str  # the caption without its label
    is_table: bool


def parse_caption(line: str) -> Caption | None:
    """The caption in `line` when it opens with a figure (or table) label."""
    match = CAPTION_RE.match(line.strip())
    if match is None:
        return None
    word = match.group("word")
    label = f"{word.rstrip('.')}{'.' if word.endswith('.') else ''} {match.group('number')}".strip()
    rest = match.group("rest").strip()
    return Caption(label=re.sub(r"\s+", " ", label), text=rest, is_table=bool(_TABLE_RE.match(word.rstrip("."))))


def mentions(text: str, label: str) -> bool:
    """Whether `text` refers to the figure labelled `label` ("Figure 3" in
    "as Figure 3 shows", "(Fig. 3)")."""
    match = re.search(r"(\d+(?:[.\-–]\d+)*[a-z]?)$", label)
    if match is None:
        return False
    number = re.escape(match.group(1))
    return re.search(rf"\b(?:{_FIGURE_WORDS})\.?\s*{number}(?![\d.]\d)", text, re.IGNORECASE) is not None
