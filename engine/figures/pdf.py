"""Figures from PDF pages: embedded pictures, vector diagrams and charts.

Per page, every image, path and shading object's bounds go to
`layout.find_regions`; text labels touching a region are absorbed into it;
regions that are too small, sit in the running header/footer bands, are
boxed text or ruled tables are dropped; a caption line ("Figure 3: ...")
directly below or above a region is attached to it. Each surviving region is
rendered from the page at up to 200 dpi, so bitmaps, vector art and mixtures
come out the same way (masks, colour spaces and overlaid labels included).

Memory: one page (and its text page) is open at a time and closed right after
it is read; only the region is rendered, never the whole page (#178).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from engine.figures.captions import Caption, mentions, parse_caption
from engine.figures.layout import Box, Graphic, Region, TextLine, find_regions, group_lines, paragraph_lines, reading_order
from engine.retrieval.extract import PDFIUM_LOCK

DPI = 200
MAX_OBJECTS_PER_PAGE = 50_000
MAX_PAGE_SIDE = 14_400.0  # points: the largest page the PDF specification allows
MAX_REGIONS_PER_PAGE = 300  # more separate drawings than this: outlined text or confetti, not figures
_BAND = 0.06  # header/footer band as a share of the page height
_CAPTION_GAP = 48.0  # points between a region and its caption line
_CAPTION_CLEARANCE = 2.5  # points kept clear above (below) a caption's text box
_CONTEXT_CHARS = 400
_DRAWING_SEGMENTS = 16  # a few paths with this many segments are a drawing (bars, arrows), not a box or a rule


@dataclass
class PdfFigure:
    page: int  # 1-based
    box: Box
    origin: str
    image: Any  # PIL.Image.Image
    caption: Caption | None = None
    context: str = ""
    confidence: float = 0.5
    page_area: float = 0.0


@dataclass
class PdfMineOptions:
    dpi: int = DPI
    max_side: int = 2000
    min_width: float = 50.0
    min_height: float = 35.0
    min_area_share: float = 0.012
    max_aspect: float = 8.0


def mine_pdf(path: Path, options: PdfMineOptions | None = None, *, on_figure: Callable[[PdfFigure], None]) -> int:
    """Call `on_figure` for every figure candidate, page by page, and return
    the page count. Candidates are not filtered across pages here (repeated
    logos, duplicates): that needs the whole document, see `filters`."""
    import pypdfium2 as pdfium

    options = options or PdfMineOptions()
    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(str(path))
    try:
        with PDFIUM_LOCK:
            count = len(pdf)
        furniture = _page_furniture(pdf, count)
        for index in range(count):
            for figure in _mine_page(pdf, index, options, furniture):
                on_figure(figure)
        return count
    finally:
        with PDFIUM_LOCK:
            pdf.close()


def _page_box(page: Any) -> tuple[float, float, float, float]:
    """The visible page as pdfium renders it: the crop box clipped to the media
    box, both inherited from the page tree (`FPDF_GetPageBoundingBox`). A crop
    box reaching past the media box (a malformed file) would otherwise put every
    crop off by the difference."""
    return tuple(page.get_bbox())  # type: ignore[return-value]


def _signature(graphic: Graphic) -> tuple[str, int, int, int, int]:
    box = graphic.box
    return (graphic.kind, round(box.x0 / 3), round(box.top / 3), round(box.x1 / 3), round(box.bottom / 3))


def _page_furniture(pdf: Any, count: int) -> frozenset[tuple[str, int, int, int, int]]:
    """Graphics drawn at the same place on many pages: page design (header
    bars, logos, side strips, slide decorations), never a figure. A first,
    render-free pass over the document."""
    import pypdfium2.raw as pdfium_c

    if count < 3:
        return frozenset()
    seen: Counter[tuple[str, int, int, int, int]] = Counter()
    for index in range(count):
        with PDFIUM_LOCK:
            page = pdf[index]
            try:
                left, bottom, right, top = _page_box(page)
                if max(right - left, top - bottom) <= MAX_PAGE_SIDE:
                    seen.update({_signature(g) for g in _graphics(page, pdfium_c, left, top, right - left, top - bottom)})
            finally:
                page.close()
    threshold = max(3, int(0.25 * count))
    return frozenset(sig for sig, pages in seen.items() if pages >= threshold)


def _mine_page(pdf: Any, index: int, options: PdfMineOptions, furniture: frozenset[tuple[str, int, int, int, int]] = frozenset()) -> list[PdfFigure]:
    """The figures of one page. pdfium is held only while it is called (the
    objects and text are read, then each region is rendered); the layout
    analysis in between runs without the lock, so text extraction in other
    threads is not blocked by a busy page."""
    import pypdfium2.raw as pdfium_c

    with PDFIUM_LOCK:
        page = pdf[index]
    try:
        with PDFIUM_LOCK:
            rotation = page.get_rotation()
            left, bottom, right, top = _page_box(page)
            width, height = right - left, top - bottom
            if max(width, height) > MAX_PAGE_SIDE:
                return []  # beyond the PDF specification's page size: a hostile or broken file
            graphics = [g for g in _graphics(page, pdfium_c, left, top, width, height) if _signature(g) not in furniture]
            if not graphics:
                return []
            textpage = page.get_textpage()
            try:
                rects = _text_rects(textpage, left, top)
            finally:
                textpage.close()
        lines = group_lines(rects)
        graphics = [g for g in graphics if g.kind == "image" or not (_inside_text(g.box, lines) or _is_panel(g.box, lines, width * height))]
        regions = _figure_regions(graphics, lines, width, height, options)
        figures: list[PdfFigure] = []
        boxes = [r.box for r, _c, _cb in regions]
        for i in reading_order(boxes, width):
            region, caption, caption_box = regions[i]
            frame = _clear_of_caption(region.box.expand(4.0).clamp(width, height), caption_box)
            with PDFIUM_LOCK:
                if rotation:
                    page.set_rotation(0)  # render in the coordinates the boxes are in; turned back below
                image = _render(page, frame, width, height, options)
            ink = _graphics_ink(image, frame, lines)
            captioned = caption is not None and not caption.is_table
            if ink < 0.004 and not (captioned and _graphics_ink(image, frame, lines, strokes=True) >= 0.004):
                # Its objects are clipped away or invisible: only text shows there. A figure caption
                # vouches for a drawing of thin strokes (a line chart, outlined boxes), which the
                # coarse measure misses: there the strokes are thickened before they are measured.
                continue
            if caption is None and ink < 0.03 and _text_share(region, lines) > 0.14:
                continue  # text on cards and in light boxes (slide layouts, sidebars): text, not a picture
            if rotation:
                image = image.rotate(-rotation, expand=True)
            figure = PdfFigure(
                page=index + 1, box=region.box, origin=region.origin, image=image, caption=caption, page_area=width * height,
            )
            figure.context = _context(lines, caption, caption_box)
            figure.confidence = 0.9 if caption is not None else (0.6 if region.n_images else 0.45)
            figures.append(figure)
        return figures
    finally:
        with PDFIUM_LOCK:
            page.close()


def _graphics(page: Any, pdfium_c: Any, left: float, top: float, width: float, height: float) -> list[Graphic]:
    """Bounds of every image, path and shading object in page coordinates.

    Objects inside Form XObjects (an included PDF figure is one) report
    bounds in their form's space, so the walk carries each form's matrix
    down and maps children to the page."""
    import pypdfium2 as pdfium

    kinds = {pdfium_c.FPDF_PAGEOBJ_IMAGE: "image", pdfium_c.FPDF_PAGEOBJ_PATH: "path", pdfium_c.FPDF_PAGEOBJ_SHADING: "shading"}
    page_area = width * height
    out: list[Graphic] = []
    seen = 0

    def walk(form: Any, matrix: Any, depth: int) -> None:
        nonlocal seen
        for obj in page.get_objects(max_depth=1, form=form):
            seen += 1
            if seen > MAX_OBJECTS_PER_PAGE:
                return
            if obj.type == pdfium_c.FPDF_PAGEOBJ_FORM:
                if depth < 6:
                    inner = obj.get_matrix()
                    walk(obj, inner if matrix is None else inner.multiply(matrix), depth + 1)
                continue
            kind = kinds.get(obj.type)
            if kind is None:
                continue
            try:
                bounds = obj.get_bounds()
            except Exception:  # noqa: BLE001 - an unlocatable object is not a figure
                continue
            x0, y0, x1, y1 = bounds if matrix is None else matrix.on_rect(*bounds)
            box = Box(x0 - left, top - y1, x1 - left, top - y0).clamp(width, height)
            if box.width <= 0.5 and box.height <= 0.5:
                continue
            if box.area >= 0.85 * page_area:
                continue  # page background, frame or a scanned page
            if (box.height < 3.0 and box.width > 0.5 * width) or (box.width < 3.0 and box.height > 0.5 * height):
                continue  # rules and column separators
            in_band = box.bottom <= _BAND * height or box.top >= (1 - _BAND) * height
            if in_band and box.width > 0.3 * width:
                continue  # running header/footer bars (slide footlines, page headers)
            bleeds = box.x0 <= 1.0 or box.top <= 1.0 or box.x1 >= width - 1.0 or box.bottom >= height - 1.0
            if kind != "image" and bleeds and (box.width > 0.5 * width or box.height > 0.5 * height):
                continue  # page design running off the edge (bands, waves, side strips)
            segments = 1
            if kind == "path":
                segments = max(1, pdfium_c.FPDFPath_CountSegments(obj.raw))
            out.append(Graphic(box, kind, segments))

    assert pdfium.PdfMatrix  # the helper API the form matrices come from
    walk(None, None, 0)
    return out


def _text_rects(textpage: Any, left: float, top: float) -> list[tuple[Box, str]]:
    rects: list[tuple[Box, str]] = []
    for i in range(textpage.count_rects()):
        x0, y0, x1, y1 = textpage.get_rect(i)
        text = textpage.get_text_bounded(x0, y0, x1, y1) or ""
        text = text.replace("\r", " ").replace("\n", " ").replace("\x02", "").replace("￾", "")
        if text.strip():
            rects.append((Box(x0 - left, top - y1, x1 - left, top - y0), text))
    return rects


def _inside_text(box: Box, lines: list[TextLine]) -> bool:
    """A path within a text line's box (glyphs drawn as paths, underlines,
    highlights) is part of the text, not of a drawing."""
    return any(line.box.contains(box, 2.0) for line in lines if line.box.height < 40.0)


def _is_panel(box: Box, lines: list[TextLine], page_area: float) -> bool:
    """A large shape with running text on it is a background panel (a page
    design's coloured card or band), not a drawing: drawings' frames hold
    sparse labels."""
    if box.area < 0.2 * page_area:
        return False
    covered = sum(line.box.intersection(box) for line in lines)
    return covered / box.area >= 0.12


def _absorb_labels(region: Region, lines: list[TextLine], skip: set[int], page_width: float) -> None:
    """Short text lines touching a region (tick labels, then the axis titles
    beyond them, node labels, legends) become part of it, in two passes.
    Running text (`skip`: paragraph lines and captions) never does, so a
    paragraph under a chart is not swallowed line by line."""
    for _ in range(2):
        box = region.box
        for i, line in enumerate(lines):
            if i in skip or box.contains(line.box, 1.0) or not line.box.intersects(box.expand(8.0)):
                continue
            beside = line.box.top >= box.top - 2.0 and line.box.bottom <= box.bottom + 2.0
            outside = line.box.x1 <= box.x0 + 2.0 or line.box.x0 >= box.x1 - 2.0
            if beside and outside and line.box.width > max(0.5 * box.width, 0.25 * page_width):
                continue  # a line of the neighbouring column, not a label beside the drawing
            if beside or line.box.width <= 0.6 * box.width:
                region.box = region.box.union(line.box)
        if region.box == box:
            break


def _merge_satellites(regions: list[Region], lines: list[TextLine], reach: float = 40.0) -> list[Region]:
    """Parts of one drawing separated by white space (a box above a diagram,
    the panels of a figure) are merged when nothing but their own labels lies
    between them: no body text and no caption."""
    regions = sorted(regions, key=lambda r: (r.box.top, r.box.x0))
    i = 0
    while i < len(regions):
        a = regions[i]
        grown = False
        j = i + 1
        while j < len(regions):
            b = regions[j]
            limit = reach if (a.n_images == 0 or b.n_images == 0) else 12.0  # photos side by side stay apart
            if a.box.expand(limit).intersects(b.box) and not _separated(a.box, b.box, lines):
                a.box = a.box.union(b.box)
                a.members.extend(b.members)
                del regions[j]
                grown = True
                continue
            j += 1
        if not grown:
            i += 1  # a grown region is checked again against the rest
    return regions


def _separated(a: Box, b: Box, lines: list[TextLine]) -> bool:
    """Body text or a caption lies between the two boxes."""
    union = a.union(b)
    for line in lines:
        if line.box.intersection(union) <= 0 or a.expand(2.0).contains(line.box) or b.expand(2.0).contains(line.box):
            continue
        if line.box.width > 0.4 * union.width or parse_caption(line.text):
            return True
    return False


def _text_share(region: Region, lines: list[TextLine]) -> float:
    covered = sum(line.box.intersection(region.box) for line in lines)
    return covered / region.box.area if region.box.area else 1.0


def _is_ruled_table(region: Region) -> bool:
    """Only thin horizontal/vertical strokes: the rules of a table."""
    strokes = [g for g in region.members if g.kind == "path"]
    if not strokes or region.n_images:
        return False
    thin = sum(1 for g in strokes if g.box.height < 2.0 or g.box.width < 2.0)
    return thin / len(strokes) > 0.9


def _figure_regions(
    graphics: list[Graphic], lines: list[TextLine], width: float, height: float, options: PdfMineOptions
) -> list[tuple[Region, Caption | None, Box | None]]:
    captions = {i: c for i, line in enumerate(lines) if (c := parse_caption(line.text)) is not None}
    regions = find_regions(graphics, width, height)
    if len(regions) > MAX_REGIONS_PER_PAGE:
        return []
    running = paragraph_lines(lines) | set(captions)
    for region in regions:
        _absorb_labels(region, lines, running, width)
    candidates: list[Region] = []
    # Drawings the rules below would take for a box, boxed text or a ruled table: kept only
    # when a figure caption no other drawing claims sits next to them (#232 - outlined
    # flowcharts, line diagrams drawn as one path, dense labelled diagrams).
    doubtful: list[Region] = []
    for region in _merge_satellites(regions, lines):
        lone = region.n_images == 0 and region.n_paths < 4
        if lone and region.n_segments < _DRAWING_SEGMENTS:
            continue  # a lone box or underline
        _absorb_labels(region, lines, running, width)  # a merged drawing reaches labels its parts did not
        box = region.box
        if box.width < options.min_width or box.height < options.min_height or box.area < options.min_area_share * width * height:
            continue
        if box.bottom <= _BAND * height or box.top >= (1 - _BAND) * height:
            continue  # running header/footer furniture (logos, rules)
        if max(box.width / box.height, box.height / box.width) > options.max_aspect:
            continue
        if region.n_images == 0:
            share = _text_share(region, lines)
            if lone or (share > 0.33 and region.n_paths < 60) or (share > 0.2 and _is_ruled_table(region)):
                doubtful.append(region)  # a drawing of one path, boxed text, a ruled table
                continue
        candidates.append(region)
    paragraphs = {i: _caption_paragraph(lines, i, caption) for i, caption in captions.items()}
    chosen = _best_assignment(candidates, paragraphs)
    out: list[tuple[Region, Caption | None, Box | None]] = []
    for n, region in enumerate(candidates):
        index = chosen.get(n)
        if index is None:
            out.append((region, None, None))
            continue
        caption, caption_box = paragraphs[index]
        if caption.is_table and region.n_images == 0:
            continue  # a vector table: kept as a table by text extraction
        out.append((region, caption, caption_box))
    taken = {i for i in chosen.values() if i is not None}
    # Table captions stay in the pool: a ruled table next to its own "Table 1" claims it (and is
    # dropped) instead of reaching for a figure caption further away.
    free = {i: p for i, p in paragraphs.items() if i not in taken}
    for n, index in _best_assignment(doubtful, free).items():
        if index is not None and not free[index][0].is_table:
            out.append((doubtful[n], *free[index]))
    return out


def _best_assignment(regions: list[Region], paragraphs: dict[int, tuple[Caption, Box]]) -> dict[int, int | None]:
    """A page's captions sit on one side of their figures; try both sides and
    the nearest-caption rule, and keep whichever captions the most figures."""
    assignments = [_assign_captions(regions, paragraphs, side) for side in ("nearest", "below", "above")]
    return max(assignments, key=lambda a: sum(1 for v in a.values() if v is not None))


def _clear_of_caption(frame: Box, caption_box: Box | None) -> Box:
    """`frame` without the caption's lines: a caption set close under (or over)
    its drawing, or overlapping the drawing's last labels, would otherwise be
    rendered half into the picture and printed again as its caption. The text
    box pdfium reports starts at the glyphs' nominal top; accents, ascenders
    and anti-aliasing reach `_CAPTION_CLEARANCE` beyond it, so the crop stops
    that far short - a frame merely that close to the caption is trimmed too
    (otherwise a faint sliver of the caption's first line stays at the edge)."""
    if caption_box is None or not frame.expand(_CAPTION_CLEARANCE).intersects(caption_box):
        return frame
    if caption_box.top > frame.top + frame.height / 2:  # below the drawing
        trimmed = Box(frame.x0, frame.top, frame.x1, min(frame.bottom, caption_box.top - _CAPTION_CLEARANCE))
    else:
        trimmed = Box(frame.x0, max(frame.top, caption_box.bottom + _CAPTION_CLEARANCE), frame.x1, frame.bottom)
    return trimmed if trimmed.height >= 0.5 * frame.height else frame


def _assign_captions(regions: list[Region], paragraphs: dict[int, tuple[Caption, Box]], side: str) -> dict[int, int | None]:
    """Region index -> caption line index, each caption used once. `side`:
    "below", "above", or "nearest" (either side, below preferred on a tie)."""
    taken: set[int] = set()
    out: dict[int, int | None] = {}
    for n, region in enumerate(regions):
        best: tuple[float, int] | None = None
        for i, (_caption, cbox) in paragraphs.items():
            if i in taken or cbox.horizontal_overlap(region.box) < 0.3 * min(cbox.width, region.box.width):
                continue
            below = cbox.top - region.box.bottom
            if -12.0 <= below < 0 and cbox.top > region.box.top + region.box.height / 2:
                below = 0.0  # the caption overlaps the drawing's last labels
            above = region.box.top - cbox.bottom
            options = {"below": [below], "above": [above], "nearest": [below, above + 2.0]}[side]
            gap = min((g for g in options if g >= -2.0), default=None)
            if gap is not None and gap <= _CAPTION_GAP and (best is None or gap < best[0]):
                best = (gap, i)
        out[n] = best[1] if best else None
        if best:
            taken.add(best[1])
    return out


def _caption_paragraph(lines: list[TextLine], index: int, caption: Caption) -> tuple[Caption, Box]:
    """The caption line plus the lines that continue its paragraph."""
    first = lines[index]
    box = first.box
    texts = [caption.text]
    previous = first
    for line in lines[index + 1 : index + 6]:
        gap = line.box.top - previous.box.bottom
        if gap > 0.8 * max(previous.box.height, 1.0) or gap < -2.0 or line.box.horizontal_overlap(first.box.expand(40)) <= 0:
            break
        aligned = (
            min(abs(line.box.x0 - first.box.x0), abs(line.box.x0 - previous.box.x0)) <= 3.0
            or first.box.x0 <= line.box.x0 <= first.box.x0 + 0.25 * first.box.width  # a hanging indent
        )
        centred = abs((line.box.x0 + line.box.x1) - (first.box.x0 + first.box.x1)) / 2 <= 0.1 * first.box.width
        if not aligned and not centred and line.box.width < 0.5 * first.box.width:
            break  # a short line set apart from the caption: the drawing's first label
        if parse_caption(line.text) is not None:
            break
        texts.append(line.text)
        box = box.union(line.box)
        previous = line
    text = _join_hyphenated(texts)
    if len(text) > 600:
        text = text[:600].rsplit(" ", 1)[0] + "…"
    return Caption(caption.label, text, caption.is_table), box


def _join_hyphenated(parts: list[str]) -> str:
    text = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if text.endswith("-") and part[:1].islower():
            text = text[:-1] + part
        else:
            text = f"{text} {part}".strip()
    return text


def _context(lines: list[TextLine], caption: Caption | None, caption_box: Box | None) -> str:
    """Sentences of the page that mention the figure by its label."""
    if caption is None:
        return ""
    from engine.retrieval.chunking import split_sentences

    body = _join_hyphenated([line.text for line in lines if caption_box is None or not caption_box.contains(line.box, 1.0)])
    picked = [s for s in split_sentences(body) if mentions(s, caption.label) and not parse_caption(s)]
    text = " ".join(picked[:3])
    return text if len(text) <= _CONTEXT_CHARS else text[:_CONTEXT_CHARS].rsplit(" ", 1)[0] + "…"


def _graphics_ink(image: Any, frame: Box, lines: list[TextLine], *, strokes: bool = False) -> float:
    """Share of the rendered region that is drawn by something other than
    text: the text lines are painted out and the remaining ink measured.
    `strokes`: thin lines thickened first, so a drawing of hairlines counts."""
    from PIL import ImageDraw, ImageFilter

    from engine.figures.raster import ink_ratio

    # Thin lines thickened at full resolution, before they are scaled down past one pixel.
    probe = image.filter(ImageFilter.MinFilter(5)) if strokes else image.copy()
    probe.thumbnail((256, 256))
    sx, sy = probe.width / max(frame.width, 1.0), probe.height / max(frame.height, 1.0)
    draw = ImageDraw.Draw(probe)
    for line in lines:
        if line.box.intersects(frame):
            draw.rectangle(
                [(line.box.x0 - frame.x0) * sx - 1, (line.box.top - frame.top) * sy - 1,
                 (line.box.x1 - frame.x0) * sx + 1, (line.box.bottom - frame.top) * sy + 1],
                fill=(255, 255, 255),
            )
    return ink_ratio(probe)


def _render(page: Any, box: Box, width: float, height: float, options: PdfMineOptions) -> Any:
    scale = min(options.dpi / 72.0, options.max_side / max(box.width, box.height, 1.0))
    crop = (box.x0, height - box.bottom, width - box.x1, box.top)
    bitmap = page.render(scale=scale, crop=tuple(max(0.0, c) for c in crop), fill_color=(255, 255, 255, 255))
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()

