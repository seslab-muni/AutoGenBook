"""Document-level junk filtering of mined figures.

Per figure the miners already dropped what is obviously not a figure (tiny
objects, rules, header/footer furniture, boxed text, ruled tables). What is
left is judged here against the whole document:

- blank: almost no ink (a white box, an empty placeholder);
- repeated: the same picture (difference hash within `REPEAT_DISTANCE`) on
  `REPEAT_MIN` or more pages/slides - logos, watermarks, slide decorations;
- duplicate: the same picture twice otherwise - the better one is kept;
- small: no caption and a small share of the page - icons, author photos,
  publisher marks;
- decorative: no caption on the first page of a longer document - covers,
  title-slide art, publisher and journal marks.

A captioned figure is never "repeated" (a logo has no caption) and is a
duplicate only of a figure with the same label (charts in one house style
look alike to a 64-bit hash).

Excluded figures are kept (with the reason) so a user can bring one back.
"""

from __future__ import annotations

from dataclasses import dataclass

from engine.figures.raster import hamming

REPEAT_DISTANCE = 3
REPEAT_MIN = 3
MIN_INK = 0.01
SMALL_SHARE = 0.03


@dataclass
class Judged:
    """What the filter needs to know about a figure candidate."""

    locator: int  # page/slide number, or the ordinal for sources without pages
    phash: str
    label: str
    ink: float
    has_caption: bool
    area_share: float  # share of the page/slide; 1.0 for a picture that is the whole source
    confidence: float
    reason: str = ""


def judge(items: list[Judged], *, pages: int = 0) -> None:
    """Set `reason` on every item that should be excluded. `pages`: the page
    or slide count of a paged source (0: DOCX ordinals or a lone image)."""
    for item in items:
        if item.ink < MIN_INK:
            item.reason = "blank"
    live = [i for i, item in enumerate(items) if not item.reason]
    clusters: list[list[int]] = []
    for i in live:
        for cluster in clusters:
            first = items[cluster[0]]
            if first.label != items[i].label:
                continue
            if hamming(first.phash, items[i].phash) <= REPEAT_DISTANCE:
                cluster.append(i)
                break
        else:
            clusters.append([i])
    for cluster in clusters:
        if len(cluster) < 2:
            continue
        if not items[cluster[0]].has_caption and len({items[i].locator for i in cluster}) >= REPEAT_MIN:
            for i in cluster:
                items[i].reason = "repeated"
            continue
        best = max(cluster, key=lambda i: (items[i].has_caption, items[i].confidence, items[i].area_share))
        for i in cluster:
            if i != best:
                items[i].reason = "duplicate"
    for item in items:
        if item.reason or item.has_caption:
            continue
        if item.area_share < SMALL_SHARE:
            item.reason = "small"
        elif pages > 2 and item.locator == 1:
            item.reason = "decorative"
