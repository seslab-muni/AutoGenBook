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
source is mined again. Exception: #232 changed the rules without a new
version (see `mine.MINER_VERSION`), so a file mined afresh - no cache entry -
can number a page's figures differently from the same file mined before.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Literal

from engine.retrieval.ids import sanitize_loc, source_marker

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


def make_credit_key(source_id: str, kind: LocatorKind, number: int | None) -> str:
    """The cite key of a figure's credit line: the citation seam's source
    marker (`engine.retrieval.ids.source_marker`) at the figure's page or
    slide, or the source as a whole when it has neither (a DOCX, an image)."""
    page = number if kind == "page" else None
    slide = number if kind == "slide" else None
    return source_marker(source_id, page=page, slide=slide)[1:-1]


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
    credit_key: str = ""  # the source marker the credit cites, set by engine.figures.kb
    # A table picture rebuilt as a real table (`engine.figures.tables`): its rows, header
    # first, and the check that confirmed every cell ("models": a second vision model's
    # reading); empty when the picture is printed instead.
    table: list[list[str]] = field(default_factory=list)
    table_check: str = ""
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
