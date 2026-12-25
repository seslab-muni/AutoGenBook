"""Page geometry for figure detection: boxes, text lines, and grouping the
graphics of a page into figure regions.

Coordinates are PDF points with the origin at the page's top-left (y grows
downwards), the convention of `engine.retrieval.extract` and pdfplumber.

Region detection marks every graphics object's box on a coarse occupancy grid,
dilates it by the gap that still counts as "the same drawing", and takes the
connected components: linear in the number of objects and grid cells, so a
page of a few thousand vector strokes stays cheap.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass(frozen=True)
class Box:
    x0: float
    top: float
    x1: float
    bottom: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.bottom - self.top)

    @property
    def area(self) -> float:
        return self.width * self.height

    def union(self, other: "Box") -> "Box":
        return Box(min(self.x0, other.x0), min(self.top, other.top), max(self.x1, other.x1), max(self.bottom, other.bottom))

    def expand(self, margin: float) -> "Box":
        return Box(self.x0 - margin, self.top - margin, self.x1 + margin, self.bottom + margin)

    def intersection(self, other: "Box") -> float:
        w = min(self.x1, other.x1) - max(self.x0, other.x0)
        h = min(self.bottom, other.bottom) - max(self.top, other.top)
        return w * h if w > 0 and h > 0 else 0.0

    def intersects(self, other: "Box") -> bool:
        return self.x0 <= other.x1 and other.x0 <= self.x1 and self.top <= other.bottom and other.top <= self.bottom

    def contains(self, other: "Box", tolerance: float = 0.0) -> bool:
        return (
            other.x0 >= self.x0 - tolerance and other.x1 <= self.x1 + tolerance
            and other.top >= self.top - tolerance and other.bottom <= self.bottom + tolerance
        )

    def horizontal_overlap(self, other: "Box") -> float:
        return max(0.0, min(self.x1, other.x1) - max(self.x0, other.x0))

    def clamp(self, width: float, height: float) -> "Box":
        return Box(max(0.0, self.x0), max(0.0, self.top), min(width, self.x1), min(height, self.bottom))

    def as_list(self) -> list[float]:
        return [round(self.x0, 1), round(self.top, 1), round(self.x1, 1), round(self.bottom, 1)]


@dataclass
class TextLine:
    box: Box
    text: str


@dataclass
class Graphic:
    box: Box
    kind: str  # image | path | shading
    segments: int = 1  # a path's line and curve segments (a box is 4-5, a whole diagram can be one path)


@dataclass
class Region:
    box: Box
    members: list[Graphic] = field(default_factory=list)

    @property
    def n_paths(self) -> int:
        return sum(1 for g in self.members if g.kind != "image")

    @property
    def n_images(self) -> int:
        return sum(1 for g in self.members if g.kind == "image")

    @property
    def n_segments(self) -> int:
        return sum(max(1, g.segments) for g in self.members if g.kind != "image")

    @property
    def image_area(self) -> float:
        return sum(g.box.area for g in self.members if g.kind == "image")

    @property
    def origin(self) -> str:
        if self.n_images and self.n_paths >= 3:
            return "mixed"
        return "raster" if self.n_images else "vector"


def group_lines(rects: list[tuple[Box, str]]) -> list[TextLine]:
    """Text rectangles (pdfium's text runs, in content order) joined into
    lines: consecutive runs on the same baseline band with a small gap."""
    lines: list[TextLine] = []
    for box, text in rects:
        text = " ".join(text.split())
        if not text:
            continue
        if lines:
            last = lines[-1]
            overlap = min(last.box.bottom, box.bottom) - max(last.box.top, box.top)
            height = max(1.0, min(last.box.height, box.height))
            gap = box.x0 - last.box.x1
            if overlap > 0.5 * height and -2.0 <= gap <= 2.5 * height:
                last.box = last.box.union(box)
                # pdfium splits runs inside words too (kerning, font changes): no space then.
                joiner = "" if gap < 0.15 * height and not last.text.endswith("-") else " "
                last.text = f"{last.text}{joiner}{text}"
                continue
        lines.append(TextLine(box, text))
    return lines


def paragraph_lines(lines: list[TextLine], min_lines: int = 3) -> set[int]:
    """Indices of lines that belong to running text: `min_lines` or more lines
    stacked at a regular line spacing with (nearly) the same left edge. Labels
    in drawings rarely form such blocks outside the drawing's own box."""
    order = sorted(range(len(lines)), key=lambda i: (round(lines[i].box.x0 / 3), lines[i].box.top))
    out: set[int] = set()
    block: list[int] = []

    def flush() -> None:
        if len(block) >= min_lines:
            out.update(block)
        block.clear()

    for i in order:
        if block:
            prev = lines[block[-1]].box
            box = lines[i].box
            gap = box.top - prev.bottom
            if abs(box.x0 - prev.x0) <= 3.0 and -1.0 <= gap <= 0.8 * max(prev.height, 1.0):
                block.append(i)
                continue
            flush()
        block.append(i)
    flush()
    return out


def _label_components(grid: np.ndarray) -> tuple[np.ndarray, int]:
    """4-connected components of a boolean grid via row runs and union-find."""
    rows, _cols = grid.shape
    labels = np.zeros(grid.shape, dtype=np.int32)
    parent: list[int] = [0]

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    previous: list[tuple[int, int, int]] = []  # (start, end, label) runs of the row above
    for r in range(rows):
        row = grid[r]
        if not row.any():
            previous = []
            continue
        padded = np.concatenate(([False], row, [False]))
        edges = np.flatnonzero(padded[1:] != padded[:-1])
        runs: list[tuple[int, int, int]] = []
        for start, end in zip(edges[::2], edges[1::2]):
            label = 0
            for p_start, p_end, p_label in previous:
                if p_start < end and start < p_end:
                    root = find(p_label)
                    if label == 0:
                        label = root
                    elif root != label:
                        parent[max(root, label)] = min(root, label)
                        label = min(root, label)
            if label == 0:
                label = len(parent)
                parent.append(label)
            labels[r, start:end] = label
            runs.append((int(start), int(end), label))
        previous = runs
    roots = np.array([find(i) for i in range(len(parent))], dtype=np.int32)
    return roots[labels], len(parent) - 1


MAX_GRID_SIDE = 1500  # cells; larger pages get coarser cells so memory stays bounded


def find_regions(graphics: list[Graphic], width: float, height: float, *, cell: float = 4.0, gap: float = 8.0) -> list[Region]:
    """Graphics grouped into regions: objects closer than `gap` points belong
    to the same region; overlapping regions are merged. The grid has at most
    `MAX_GRID_SIDE` cells a side (cells and gap grow with the page)."""
    if not graphics:
        return []
    scale = max(1.0, max(width, height) / (cell * MAX_GRID_SIDE))
    cell, gap = cell * scale, gap * scale
    cols = max(1, int(np.ceil(width / cell)))
    rows = max(1, int(np.ceil(height / cell)))
    grid = np.zeros((rows, cols), dtype=bool)
    reach = max(0, int(round(gap / cell / 2)))
    cells: list[tuple[int, int, int, int]] = []
    for g in graphics:
        c0 = min(cols - 1, max(0, int(g.box.x0 // cell) - reach))
        c1 = min(cols, int(np.ceil(g.box.x1 / cell)) + reach)
        r0 = min(rows - 1, max(0, int(g.box.top // cell) - reach))
        r1 = min(rows, int(np.ceil(g.box.bottom / cell)) + reach)
        c1, r1 = max(c1, c0 + 1), max(r1, r0 + 1)
        grid[r0:r1, c0:c1] = True
        cells.append((r0, c0, r1, c1))
    labels, _count = _label_components(grid)
    by_label: dict[int, Region] = {}
    for g, (r0, c0, _r1, _c1) in zip(graphics, cells):
        label = int(labels[r0, c0])
        region = by_label.get(label)
        if region is None:
            by_label[label] = Region(g.box, [g])
        else:
            region.box = region.box.union(g.box)
            region.members.append(g)
    return merge_overlapping(list(by_label.values()))


def merge_overlapping(regions: list[Region], margin: float = 0.0) -> list[Region]:
    merged = True
    regions = list(regions)
    while merged:
        merged = False
        out: list[Region] = []
        for region in regions:
            for other in out:
                if other.box.expand(margin).intersects(region.box) and other.box.intersection(region.box.expand(margin)) > 0:
                    other.box = other.box.union(region.box)
                    other.members.extend(region.members)
                    merged = True
                    break
            else:
                out.append(region)
        regions = out
    return regions


def reading_order(boxes: list[Box], page_width: float) -> list[int]:
    """Indices of `boxes` in reading order: left column before right column
    for boxes narrower than half the page, top to bottom within a column."""

    def key(i: int) -> tuple[int, float, float]:
        box = boxes[i]
        column = 1 if box.width < page_width / 2 and box.x0 >= page_width / 2 - 10 else 0
        return (column, round(box.top, 0), box.x0)

    return sorted(range(len(boxes)), key=key)
