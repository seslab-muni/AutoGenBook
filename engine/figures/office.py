"""Pictures embedded in PPTX slides and DOCX documents.

PPTX: every picture shape on a slide (inside groups too), cropped the way the
slide shows it; the slide's title and text are its context, a text box on the
slide that reads like a caption is its caption. Pictures of slide layouts and
masters (logos, backgrounds) are not slide shapes and never show up here.

DOCX: every picture in the body, in document order; a following paragraph in a
caption style (or one that reads "Figure N: ...") is its caption.

Vector content (charts, SmartArt, drawn diagrams) needs a renderer: see
`engine.figures.render_office`, which renders the document through
LibreOffice when it is installed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from engine.figures.captions import Caption, mentions, parse_caption
from engine.figures.raster import open_image

EMU_PER_POINT = 12700
# Formats Pillow decodes everywhere. EMF/WMF (vector) need a renderer.
_RASTER_TYPES = {"png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff", "webp"}


@dataclass
class OfficePicture:
    number: int  # slide number, or the picture's ordinal in a DOCX
    image: Any  # PIL.Image.Image
    bbox: list[float] | None  # points from the slide's top-left (PPTX only)
    area_share: float
    caption: Caption | None = None
    context: str = ""


def _crop(image: Any, shape: Any) -> Any:
    """Apply the picture's crop (fractions of each side, possibly negative)."""
    try:
        left, top = float(shape.crop_left or 0), float(shape.crop_top or 0)
        right, bottom = float(shape.crop_right or 0), float(shape.crop_bottom or 0)
    except (AttributeError, ValueError):
        return image
    if not any((left, top, right, bottom)):
        return image
    w, h = image.size
    box = (max(0, round(left * w)), max(0, round(top * h)), min(w, round(w - right * w)), min(h, round(h - bottom * h)))
    if box[2] - box[0] < 2 or box[3] - box[1] < 2:
        return image
    return image.crop(box)


def _shape_type(shape: Any) -> Any:
    """python-pptx raises for shapes it cannot classify (a `p:sp` without
    geometry): those are simply not pictures."""
    try:
        return shape.shape_type
    except (NotImplementedError, ValueError, KeyError, AttributeError):
        return None


def _walk_shapes(shapes: Any) -> list[Any]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    out: list[Any] = []
    for shape in shapes:
        if _shape_type(shape) == MSO_SHAPE_TYPE.GROUP:
            out.extend(_walk_shapes(shape.shapes))
        else:
            out.append(shape)
    return out


MAX_UNPACKED_BYTES = 2 * 1024**3
MAX_COMPRESSION_RATIO = 200


def check_package(path: Path) -> None:
    """Refuse Office files that would unpack to an absurd size (zip bombs)."""
    import zipfile

    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
    unpacked = sum(i.file_size for i in infos)
    packed = sum(i.compress_size for i in infos) or 1
    if unpacked > MAX_UNPACKED_BYTES or unpacked / packed > MAX_COMPRESSION_RATIO:
        raise ValueError(f"{path.name} unpacks to {unpacked:,} bytes; refusing it")


def _shape_text(shape: Any) -> str:
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        return " ".join(p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip())
    return ""


def mine_pptx(path: Path, *, on_picture: Callable[[OfficePicture], None], warn: Callable[[str], None]) -> int:
    from pptx import Presentation

    check_package(path)
    presentation = Presentation(str(path))
    slide_w = float(presentation.slide_width or 9144000) / EMU_PER_POINT
    slide_h = float(presentation.slide_height or 6858000) / EMU_PER_POINT
    count = 0
    for number, slide in enumerate(presentation.slides, start=1):
        count = number
        shapes = _walk_shapes(slide.shapes)
        title_shape = slide.shapes.title
        title_id = title_shape.shape_id if title_shape is not None else None
        title = (title_shape.text or "").strip() if title_shape is not None else ""
        texts = [(s, t) for s in shapes if s.shape_id != title_id and (t := _shape_text(s))]
        context = _clip(" ".join(p for p in [title, *(t for _s, t in texts)] if p))
        pictures: list[OfficePicture] = []
        for shape in shapes:
            image_part = getattr(shape, "image", None) if _is_picture(shape) else None
            if image_part is None:
                continue
            ext = (image_part.ext or "").lower()
            if ext not in _RASTER_TYPES:
                warn(f"slide {number}: a {ext.upper() or 'non-raster'} picture needs LibreOffice to render; skipped")
                continue
            try:
                image = _crop(open_image(image_part.blob), shape)
            except Exception as exc:  # noqa: BLE001 - one broken picture must not lose the deck
                warn(f"slide {number}: unreadable picture ({exc})")
                continue
            box = _shape_box(shape)
            area = (box[2] - box[0]) * (box[3] - box[1]) if box else 0.0
            pictures.append(OfficePicture(
                number=number, image=image, bbox=box, area_share=area / (slide_w * slide_h) if area else 1.0, context=context,
            ))
        _caption_pictures(pictures, [(_shape_box(s), c) for s, t in texts if (c := parse_caption(t)) is not None and not c.is_table])
        for picture in pictures:
            on_picture(picture)
    return count


def _caption_pictures(pictures: list[OfficePicture], captions: list[tuple[list[float] | None, Caption]]) -> None:
    """Each caption text box goes to the picture it sits closest to (above or
    below, overlapping horizontally); a picture gets at most one."""
    pairs: list[tuple[float, float, int, int]] = []
    for p, picture in enumerate(pictures):
        if picture.bbox is None:
            continue
        x0, top, x1, bottom = picture.bbox
        for c, (cbox, _caption) in enumerate(captions):
            if cbox is None or min(x1, cbox[2]) - max(x0, cbox[0]) <= 0:
                continue
            gap = max(cbox[1] - bottom, top - cbox[3], 0.0)
            pairs.append((gap, -picture.area_share, p, c))
    used_pictures: set[int] = set()
    used_captions: set[int] = set()
    for _gap, _area, p, c in sorted(pairs):
        if p in used_pictures or c in used_captions:
            continue
        pictures[p].caption = captions[c][1]
        used_pictures.add(p)
        used_captions.add(c)


def _is_picture(shape: Any) -> bool:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    kind = _shape_type(shape)
    if kind == MSO_SHAPE_TYPE.PICTURE:
        return True
    # Picture placeholders filled with an image are placeholders, not pictures.
    return kind == MSO_SHAPE_TYPE.PLACEHOLDER and hasattr(shape, "image")


def _shape_box(shape: Any) -> list[float] | None:
    try:
        left, top, width, height = (float(v) / EMU_PER_POINT for v in (shape.left, shape.top, shape.width, shape.height))
    except (TypeError, ValueError):
        return None
    return [round(left, 1), round(top, 1), round(left + width, 1), round(top + height, 1)]


def _clip(text: str, limit: int = 400) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def mine_docx(path: Path, *, on_picture: Callable[[OfficePicture], None], warn: Callable[[str], None]) -> int:
    from docx import Document
    from docx.text.paragraph import Paragraph

    check_package(path)
    document = Document(str(path))
    paragraphs = [Paragraph(el, document) for el in document.element.body.iterchildren() if el.tag.endswith("}p")]
    texts = [p.text.strip() for p in paragraphs]
    ordinal = 0
    for i, paragraph in enumerate(paragraphs):
        for blip in paragraph._element.iter(_BLIP):
            rid = blip.get(_EMBED)
            part = document.part.related_parts.get(rid) if rid else None
            if part is None:
                continue
            ordinal += 1
            ext = Path(str(getattr(part, "partname", ""))).suffix.lstrip(".").lower()
            if ext not in _RASTER_TYPES:
                warn(f"picture {ordinal}: a {ext.upper() or 'non-raster'} picture needs LibreOffice to render; skipped")
                continue
            try:
                image = open_image(part.blob)
            except Exception as exc:  # noqa: BLE001
                warn(f"picture {ordinal}: unreadable ({exc})")
                continue
            caption = _docx_caption(paragraphs, texts, i)
            context = ""
            if caption is not None:
                context = " ".join(t for j, t in enumerate(texts) if t and j != i and mentions(t, caption.label) and parse_caption(t) is None)
            on_picture(OfficePicture(number=ordinal, image=image, bbox=None, area_share=1.0, caption=caption, context=_clip(context)))
    return ordinal


def _docx_caption(paragraphs: list[Any], texts: list[str], index: int) -> Caption | None:
    """A caption right after the picture (or right before it, as tables have)."""
    for j in (index + 1, index, index - 1):
        if not 0 <= j < len(paragraphs) or not texts[j]:
            continue
        style = (paragraphs[j].style.name if paragraphs[j].style is not None else "") or ""
        caption = parse_caption(texts[j])
        if caption is not None and not caption.is_table:
            return caption
        if "caption" in style.lower() and j != index:
            return Caption(label="", text=texts[j], is_table=False)
    return None
