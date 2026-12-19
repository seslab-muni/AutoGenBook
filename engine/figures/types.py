"""Figure records: one picture, chart or diagram mined from a source.

A record is what `figures.json` (one per source, written by the miner) and the
run's `kb_figures.json` carry. Ids follow the chunk ids of
`engine.retrieval.ids` so a figure names its source and locator the same way a
citation does: `fig_<source_id>_<locator>_<j>`, with `j` counting the figures
of that locator in reading order from 1. Locators: `page_N` (PDF), `slide_N`
(PPTX), `figure_N` (the N-th picture of a DOCX, which has no pages) and
`image` (an image file that is a source on its own).

Ids are positions, stable for one file content and one `MINER_VERSION` (the
miner is deterministic and its results are cached by content). A new miner
version may number figures differently: whoever stores ids (section Markdown,
the API) keeps `sha256`/`phash` next to them and remaps by those when a
source is mined again.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Literal

from engine.retrieval.ids import sanitize_loc

LocatorKind = Literal["page", "slide", "figure", "image"]
Origin = Literal["raster", "vector", "mixed", "picture", "rendered", "upload"]

# Why the miner set a figure aside. Excluded figures stay in the manifest so a
# user can bring one back; the writer is never offered them.
EXCLUDE_REASONS = ("repeated", "duplicate", "blank", "decorative", "small")


def locator_key(kind: LocatorKind, number: int | None) -> str:
    """`page_12`, `slide_3`, `figure_2`, `image`: the `<loc>` part of figure ids."""
    return kind if kind == "image" or number is None else sanitize_loc(f"{kind} {number}")


def make_figure_id(source_id: str, kind: LocatorKind, number: int | None, index: int) -> str:
    return f"fig_{source_id}_{locator_key(kind, number)}_{index}"


def credit_loc_key(kind: LocatorKind, number: int | None) -> str:
    """The chunk locator a figure is credited to: its page or slide; sources
    without pages are cited as a whole (chunks of those use `chunk`)."""
    return locator_key(kind, number) if kind in ("page", "slide") and number is not None else "chunk"


def make_credit_key(source_id: str, kind: LocatorKind, number: int | None, index: int = 0) -> str:
    """The cite key a figure's credit line cites: a real chunk of the source at
    the figure's locator when there is one (index >= 1), else the reserved
    index 0, which no chunk ever has (chunk indices start at 1)."""
    return f"kb_{source_id}_{credit_loc_key(kind, number)}_{index}"


@dataclass
class FigureRecord:
    id: str
    source_id: str
    rel_path: str
    locator: LocatorKind
    number: int | None  # page or slide number (1-based); None for an image source
    index: int  # 1-based position among the figures of the same locator
    asset: str  # file name of the image, relative to the manifest's directory
    width: int
    height: int
    sha256: str
    phash: str  # 64-bit difference hash, 16 hex digits
    origin: Origin
    # x0, top, x1, bottom in points from the top-left of the page as stored,
    # i.e. before the page's /Rotate (the image itself is turned for display)
    bbox: list[float] | None = None
    label: str = ""  # "Figure 3.2" as printed in the source
    caption: str = ""  # caption text as printed, label removed
    context: str = ""  # text around the figure that mentions it
    description: str = ""  # what the picture shows (vision model)
    kind: str = ""  # diagram | chart | photo | screenshot | map | table | equation | decorative | other
    confidence: float = 0.5
    excluded: bool = False
    exclude_reason: str = ""
    credit_key: str = ""  # set when the figure joins a knowledge base (see engine.figures.kb)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def loc(self) -> str:
        """Human locator in the `loc` style of chunks: "page 12", "slide 3",
        "figure 2", or "" for an image source."""
        return "" if self.locator == "image" or self.number is None else f"{self.locator} {self.number}"

    @property
    def text(self) -> str:
        """What retrieval indexes and the writer reads about the figure."""
        parts = [" ".join(p for p in (self.label, self.caption) if p), self.description, self.context]
        return "\n".join(p for p in parts if p).strip()

    def rebind(self, source_id: str, rel_path: str) -> None:
        """Give a cached record the identity of the source it was mined for
        (the miner's cache is keyed by content, ids by relative path)."""
        self.source_id = source_id
        self.rel_path = rel_path
        self.id = make_figure_id(source_id, self.locator, self.number, self.index)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "FigureRecord":
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        return cls(**values)
