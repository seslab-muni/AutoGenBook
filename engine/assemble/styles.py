"""Citation styles: the CSL files shipped in `engine/styles/` (see its NOTICE).

A style id is the file name without `.csl` (`apa`, `iso690-numeric-cs`, ...).
A few short aliases keep older values and common names working; the default
depends on the document language, so a Czech book gets the Czech ISO 690
numeric style without anyone choosing it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

STYLES_DIR = Path(__file__).resolve().parent.parent / "styles"

ALIASES = {
    "numeric": "ieee",
    "harvard": "harvard-cite-them-right",
    "mla": "modern-language-association",
    "vancouver": "nlm-citation-sequence",
    "chicago": "chicago-author-date",
    "footnote": "chicago-notes-bibliography",
    "bibtex": "ieee",  # the old paper default (natbib numbers)
}
_DEFAULT_BY_LANGUAGE = {"cs": "iso690-numeric-cs", "sk": "iso690-numeric-cs"}
DEFAULT_STYLE = "iso690-numeric-en"

_TITLE_RE = re.compile(r"<title>([^<]+)</title>")
_FORMAT_RE = re.compile(r'citation-format="([a-z-]+)"')
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")


class UnknownStyle(ValueError):
    pass


@dataclass(frozen=True)
class CitationStyle:
    id: str
    title: str
    format: str  # numeric | author-date | author | note | label
    path: Path

    @property
    def numeric(self) -> bool:
        return self.format == "numeric"


@lru_cache(maxsize=None)
def _load(style_id: str) -> CitationStyle | None:
    path = STYLES_DIR / f"{style_id}.csl"
    if not path.is_file():
        return None
    head = path.read_text(encoding="utf-8")[:4096]
    title = _TITLE_RE.search(head)
    fmt = _FORMAT_RE.search(head)
    return CitationStyle(
        id=style_id,
        title=title.group(1).strip() if title else style_id,
        format=fmt.group(1) if fmt else "author-date",
        path=path,
    )


def available_styles() -> list[CitationStyle]:
    styles = (_load(path.stem) for path in sorted(STYLES_DIR.glob("*.csl")))
    return [style for style in styles if style is not None]


def canonical_style_id(value: str) -> str:
    value = value.strip().lower()
    return ALIASES.get(value, value)


def default_style_id(language: str) -> str:
    return _DEFAULT_BY_LANGUAGE.get(language.split("-")[0].lower(), DEFAULT_STYLE)


def get_style(value: str | None, language: str = "en") -> CitationStyle:
    """The style for a `--citation-style` value; empty means the language's default."""
    style_id = canonical_style_id(value) if value else default_style_id(language)
    style = _load(style_id) if _ID_RE.match(style_id) else None
    if style is None:
        raise UnknownStyle(f"unknown citation style '{value}' (known: {', '.join(s.id for s in available_styles())})")
    return style
