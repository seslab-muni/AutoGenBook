"""Raster helpers shared by the miners: hashing, blank detection, encoding.

Every picture the miner keeps is re-encoded here (PNG for line art, JPEG for
photographs), which also drops whatever metadata or trailing bytes the
original file carried. Pillow's decompression-bomb guard stays on.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL.Image import Image

MAX_SIDE = 2000  # longest side of a stored figure, in pixels
MAX_SOURCE_PIXELS = 60_000_000  # refuse larger decoded images (decompression bombs)
# Formats decoded from untrusted bytes. Pillow picks a decoder from the content,
# not the name: without this list an "image" could be EPS (run through
# Ghostscript) or another exotic format.
SAFE_FORMATS = ["PNG", "JPEG", "GIF", "BMP", "TIFF", "WEBP"]
_PHOTO_COLOURS = 4096  # more distinct colours than this in a thumbnail: a photograph


@dataclass(frozen=True)
class Encoded:
    data: bytes
    ext: str  # "png" | "jpg"
    width: int
    height: int
    sha256: str
    phash: str


def dhash(image: "Image", size: int = 8) -> str:
    """64-bit difference hash as 16 hex digits: robust to scaling and small
    rendering differences, used for duplicate and repeated-logo detection."""
    from PIL import Image as PILImage

    small = image.convert("L").resize((size + 1, size), PILImage.Resampling.LANCZOS)
    pixels = small.tobytes()
    bits = 0
    for row in range(size):
        for col in range(size):
            left = pixels[row * (size + 1) + col]
            right = pixels[row * (size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:016x}"


def hamming(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def ink_ratio(image: "Image") -> float:
    """Share of pixels that differ visibly from the dominant (background)
    colour, on a 64-pixel thumbnail. Near zero: a blank or uniform area."""
    from PIL import Image as PILImage

    small = image.convert("L").resize((64, 64), PILImage.Resampling.BILINEAR)
    values = small.tobytes()
    histogram = small.histogram()
    background = max(range(256), key=lambda v: histogram[v])
    return sum(1 for v in values if abs(v - background) > 24) / len(values)


def is_photographic(image: "Image") -> bool:
    thumb = image.convert("RGB")
    thumb.thumbnail((128, 128))
    return thumb.getcolors(maxcolors=_PHOTO_COLOURS) is None


def flatten(image: "Image") -> "Image":
    """RGB (or L) on a white background: PDFs and slides put pictures with
    transparency on white pages, and JPEG/LaTeX want no alpha."""
    from PIL import Image as PILImage

    if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = PILImage.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    if image.mode not in ("RGB", "L"):
        return image.convert("RGB")
    return image


def encode(image: "Image", *, max_side: int = MAX_SIDE) -> Encoded:
    image = flatten(image)
    if max(image.size) > max_side:
        from PIL import Image as PILImage

        image = image.copy()
        image.thumbnail((max_side, max_side), PILImage.Resampling.LANCZOS)
    buffer = io.BytesIO()
    if is_photographic(image):
        image.convert("RGB").save(buffer, format="JPEG", quality=88)
        ext = "jpg"
    else:
        image.save(buffer, format="PNG", compress_level=6)
        ext = "png"
    data = buffer.getvalue()
    return Encoded(data, ext, image.size[0], image.size[1], hashlib.sha256(data).hexdigest(), dhash(image))


def open_image(data: bytes, *, max_side: int = MAX_SIDE) -> "Image":
    """Decode untrusted image bytes (first frame of an animation) in one of
    `SAFE_FORMATS`, refusing decompression bombs and truncated files, and
    shrink it to `max_side` right away so a large picture never sits in
    memory at full size."""
    from PIL import Image as PILImage
    from PIL import ImageOps

    with PILImage.open(io.BytesIO(data), formats=SAFE_FORMATS) as probe:
        width, height = probe.size
        if width * height > MAX_SOURCE_PIXELS:
            raise ValueError(f"image of {width}x{height} pixels exceeds the {MAX_SOURCE_PIXELS:,} pixel limit")
        probe.verify()
    image = PILImage.open(io.BytesIO(data), formats=SAFE_FORMATS)
    image.seek(0)
    if image.format == "JPEG":
        image.draft("RGB", (max_side, max_side))  # decode at a reduced scale where JPEG allows it
    image.load()
    image = ImageOps.exif_transpose(image) or image
    if max(image.size) > max_side:
        image.thumbnail((max_side, max_side), PILImage.Resampling.LANCZOS)
    return image
