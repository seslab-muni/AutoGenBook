"""Mine the figures of one source file into a directory: `figures.json` plus
one image file per figure.

    mine_source(path, root, out_dir, MineOptions(...)) -> SourceFigures

The manifest lists every candidate, excluded ones with their reason, so a
user can bring one back. Results are cached by file content (sha256) and
miner settings under `MineOptions.cache_dir`; a cached manifest is rebound to
the source's current relative path, which is what ids are made from.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from engine.figures.captions import Caption
from engine.figures.filters import Judged, judge
from engine.figures.raster import encode, ink_ratio, open_image
from engine.figures.types import FigureRecord, LocatorKind, locator_key, make_figure_id
from engine.retrieval.ids import source_id_from_path
from engine.util.fs import atomic_write_bytes, atomic_write_json, sha256_file

MINER_VERSION = "figures-v3"  # v2: Office files rendered by LibreOffice, text-card regions; v3: crops clear of captions
# Not bumped for #232 (captioned outline drawings, crop box within the media box): a bump re-mines every
# source and can renumber the figures of a page that gains one, which would break placements in existing
# books. Files mined before keep their figures (miner cache and stored rows); files mined afresh get the rules.
MANIFEST = "figures.json"
PDF_EXTS = {".pdf"}
OFFICE_EXTS = {".pptx", ".docx"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff", ".bmp"}
SUPPORTED_EXTS = PDF_EXTS | OFFICE_EXTS | IMAGE_EXTS
MAX_IMAGE_BYTES = 40 * 1024 * 1024


@dataclass
class MineOptions:
    cache_dir: Path | None = None
    force: bool = False
    max_figures: int = 200
    dpi: int = 200
    office_render: bool = True  # render PPTX/DOCX through LibreOffice when it is installed

    def tag(self) -> str:
        """Cache key part: whether Office files are actually rendered matters
        (a result mined without LibreOffice must not stand in for one with it)."""
        rendered = self.office_render and _soffice() is not None
        return f"{MINER_VERSION}:dpi={self.dpi}:max={self.max_figures}:office={int(rendered)}"


@dataclass
class SourceFigures:
    source_id: str
    rel_path: str
    sha256: str
    figures: list[FigureRecord]
    directory: Path
    warnings: list[str] = field(default_factory=list)
    from_cache: bool = False
    own_work: bool = False  # set by the API: the user made these pictures, they get no credit line
    # Office files only: True rendered by LibreOffice, False embedded pictures
    # only (ids differ between the two), None for PDFs and images.
    rendered: bool | None = None

    @property
    def kept(self) -> list[FigureRecord]:
        return [f for f in self.figures if not f.excluded]

    def manifest(self) -> dict[str, Any]:
        return {
            "miner": MINER_VERSION, "source_id": self.source_id, "rel_path": self.rel_path, "sha256": self.sha256,
            "warnings": self.warnings, "own_work": self.own_work, "rendered": self.rendered,
            "figures": [f.to_json() for f in self.figures],
        }

    @classmethod
    def load(cls, directory: Path) -> "SourceFigures | None":
        """The manifest in `directory`, or None when there is none (or it is
        unreadable or from another miner version)."""
        try:
            data = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
            if data.get("miner") != MINER_VERSION:
                return None
            figures = [FigureRecord.from_json(f) for f in data.get("figures") or []]
        except (OSError, ValueError, TypeError, KeyError):
            return None
        # A manifest can come from elsewhere (the API's staging): its images must
        # be plain files of this folder, never a path out of it.
        figures = [f for f in figures if _safe_asset(f.asset)]
        return cls(
            source_id=str(data.get("source_id") or ""), rel_path=str(data.get("rel_path") or ""),
            sha256=str(data.get("sha256") or ""), figures=figures, directory=directory,
            warnings=[str(w) for w in data.get("warnings") or []], own_work=bool(data.get("own_work")),
            rendered=data.get("rendered") if isinstance(data.get("rendered"), bool) else None,
        )


def _soffice() -> str | None:
    from engine.figures.render_office import soffice

    return soffice()


CANDIDATE_FACTOR = 3  # candidates mined at most, as a multiple of `max_figures`


class _Enough(Exception):
    """Raised from the candidate callback to stop mining a hostile or huge file."""


@dataclass
class _Candidate:
    locator: LocatorKind
    number: int | None
    image: Any
    origin: str
    area_share: float
    bbox: list[float] | None = None
    caption: Caption | None = None
    context: str = ""
    confidence: float = 0.5


_ASSET_RE = re.compile(r"[A-Za-z0-9_.-]+\.(?:png|jpg|jpeg)")


def _safe_asset(name: str) -> bool:
    return bool(_ASSET_RE.fullmatch(name)) and not name.startswith(".")


def supported(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_EXTS


def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTS


def _cache_dir(options: MineOptions, sha: str) -> Path | None:
    if options.cache_dir is None:
        return None
    key = hashlib.sha256(f"{sha}:{options.tag()}".encode()).hexdigest()[:40]
    return options.cache_dir / f"figures_{key}"


def mine_source(path: Path, root: Path, out_dir: Path, options: MineOptions | None = None) -> SourceFigures:
    """Mine `path` (a file under the KB `root`; outside it, ids are made from
    the file name) into `out_dir`."""
    options = options or MineOptions()
    if not path.is_relative_to(root):
        root = path.parent
    sha = sha256_file(path)
    source_id = source_id_from_path(path, root)
    rel_path = path.relative_to(root).as_posix()
    cache = _cache_dir(options, sha)
    if cache is not None and not options.force:
        cached = SourceFigures.load(cache)
        if cached is not None and cached.sha256 == sha:
            try:
                result = _copy_to(cached, out_dir)
            except OSError:
                result = None  # an entry half written by another worker, or pruned: mine again
            if result is not None:
                for record in result.figures:
                    record.rebind(source_id, rel_path)
                result.source_id, result.rel_path, result.from_cache = source_id, rel_path, True
                atomic_write_json(out_dir / MANIFEST, result.manifest())
                return result
    result = _mine(path, sha, source_id, rel_path, out_dir, options)
    atomic_write_json(out_dir / MANIFEST, result.manifest())
    rendering_failed = result.rendered is False and options.office_render and _soffice() is not None
    if cache is not None and cache.resolve() != out_dir.resolve() and not rendering_failed:
        # A fallback after a failed LibreOffice run is not cached: the next mining tries again.
        _store_in_cache(result, cache)
    return result


def _store_in_cache(result: SourceFigures, cache: Path) -> None:
    """Write the entry next to its final place and rename it in, so a reader
    never sees half an entry (the cache is shared by workers)."""
    staging = cache.with_name(f".{cache.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        _copy_to(result, staging)
        atomic_write_json(staging / MANIFEST, result.manifest())
        try:
            os.replace(staging, cache)
        except OSError:
            pass  # another worker stored the same entry first
    except OSError:
        pass  # a cache may only make mining faster, never fail it
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _copy_to(source: SourceFigures, target: Path) -> SourceFigures:
    if source.directory.resolve() != target.resolve():
        target.mkdir(parents=True, exist_ok=True)
        for record in source.figures:
            shutil.copyfile(source.directory / record.asset, target / record.asset)
    return SourceFigures(
        source_id=source.source_id, rel_path=source.rel_path, sha256=source.sha256,
        figures=[FigureRecord.from_json(f.to_json()) for f in source.figures], directory=target,
        warnings=list(source.warnings), own_work=source.own_work, rendered=source.rendered,
    )


def _mine(path: Path, sha: str, source_id: str, rel_path: str, out_dir: Path, options: MineOptions) -> SourceFigures:
    out_dir.mkdir(parents=True, exist_ok=True)
    result = SourceFigures(source_id=source_id, rel_path=rel_path, sha256=sha, figures=[], directory=out_dir)
    judged: list[Judged] = []
    counters: dict[str, int] = {}
    budget = CANDIDATE_FACTOR * options.max_figures

    def keep(candidate: _Candidate) -> None:
        if len(result.figures) >= budget:
            raise _Enough
        loc = locator_key(candidate.locator, candidate.number)
        index = counters.get(loc, 0) + 1
        counters[loc] = index
        encoded = encode(candidate.image)
        ink = ink_ratio(candidate.image)
        candidate.image = None  # release the pixels as soon as they are on disk
        asset = f"{loc}_{index}.{encoded.ext}"
        atomic_write_bytes(out_dir / asset, encoded.data)
        caption = candidate.caption
        result.figures.append(FigureRecord(
            id=make_figure_id(source_id, candidate.locator, candidate.number, index), source_id=source_id,
            rel_path=rel_path, locator=candidate.locator, number=candidate.number, index=index, asset=asset,
            width=encoded.width, height=encoded.height, sha256=encoded.sha256, phash=encoded.phash,
            origin=candidate.origin,  # type: ignore[arg-type]
            bbox=candidate.bbox, label=caption.label if caption else "", caption=caption.text if caption else "",
            context=candidate.context, confidence=candidate.confidence,
        ))
        judged.append(Judged(
            locator=candidate.number or 0, phash=encoded.phash, label=caption.label if caption else "",
            ink=ink, has_caption=caption is not None,
            area_share=candidate.area_share, confidence=candidate.confidence,
        ))

    ext = path.suffix.lower()
    warn: Callable[[str], None] = result.warnings.append
    pages = 0
    paged = ext in PDF_EXTS or ext == ".pptx"
    try:
        if ext in PDF_EXTS:
            pages = _mine_pdf(path, options, keep)
        elif ext in OFFICE_EXTS:
            pages, rendered = _mine_office(path, options, keep, warn)
            result.rendered = rendered
        elif ext in IMAGE_EXTS:
            _mine_image(path, keep)
    except _Enough:
        warn(f"stopped after {budget} figure candidates; the rest of the file was not mined")
    judge(judged, pages=pages if paged else 0)
    for record, verdict in zip(result.figures, judged):
        if verdict.reason:
            record.excluded, record.exclude_reason = True, verdict.reason
    _enforce_limit(result, options.max_figures)
    return result


def _mine_pdf(
    path: Path, options: MineOptions, keep: Callable[[_Candidate], None], *,
    locator: LocatorKind = "page", origin: str | None = None, ordinal: bool = False,
) -> int:
    """PDF figures; `locator`/`origin` name them for a document rendered from
    PPTX ("slide") or DOCX ("figure", numbered by `ordinal` in reading order)."""
    from engine.figures.pdf import PdfMineOptions, mine_pdf

    seen = 0

    def on_figure(figure: Any) -> None:
        nonlocal seen
        seen += 1
        page_area = max(1.0, figure.page_area)
        keep(_Candidate(
            locator=locator, number=seen if ordinal else figure.page, image=figure.image, origin=origin or figure.origin,
            area_share=figure.box.area / page_area, bbox=figure.box.as_list(), caption=figure.caption,
            context=figure.context, confidence=figure.confidence,
        ))

    return mine_pdf(path, PdfMineOptions(dpi=options.dpi), on_figure=on_figure)


def _mine_office(path: Path, options: MineOptions, keep: Callable[[_Candidate], None], warn: Callable[[str], None]) -> tuple[int, bool]:
    """(page or slide count, whether it was rendered). Rendered through
    LibreOffice when it is installed (charts, SmartArt and drawings included),
    else the embedded pictures only."""
    from engine.figures.office import OfficePicture, check_package, mine_docx, mine_pptx
    from engine.figures.render_office import OfficeRenderError, render_to_pdf, soffice

    is_pptx = path.suffix.lower() == ".pptx"
    binary = soffice() if options.office_render else None
    if binary is not None:
        check_package(path)
        with tempfile.TemporaryDirectory(prefix="engine-figures-office-") as tmp:
            try:
                pdf = render_to_pdf(path, Path(tmp), binary=binary)
            except OfficeRenderError as exc:
                warn(f"{exc}; only embedded pictures are mined")
            else:
                # A DOCX keeps its `figure_N` locator (LibreOffice's page breaks are not the author's).
                count = _mine_pdf(pdf, options, keep, locator="slide" if is_pptx else "figure", origin="rendered", ordinal=not is_pptx)
                return count, True

    def on_picture(picture: OfficePicture) -> None:
        keep(_Candidate(
            locator="slide" if is_pptx else "figure", number=picture.number, image=picture.image, origin="picture",
            area_share=picture.area_share, bbox=picture.bbox, caption=picture.caption, context=picture.context,
            confidence=0.8 if picture.caption is not None else 0.55,
        ))

    return (mine_pptx if is_pptx else mine_docx)(path, on_picture=on_picture, warn=warn), False


def _mine_image(path: Path, keep: Callable[[_Candidate], None]) -> None:
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"{path.name} is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB")
    image = open_image(path.read_bytes())
    keep(_Candidate(locator="image", number=None, image=image, origin="upload", area_share=1.0,
                    caption=_caption_from_name(path), confidence=0.9))


def _caption_from_name(path: Path) -> Caption | None:
    """A file name made of words ("service-blueprint.png") says what the
    picture shows; camera and screenshot names ("IMG_2031") do not."""
    words = [w for w in re.split(r"[\s_\-.]+", path.stem) if w]
    letters = [w for w in words if re.fullmatch(r"[^\W\d_]{2,}", w)]
    if len(letters) < 2 or len(letters) < len(words) - 1:
        return None
    text = " ".join(words)
    return Caption(label="", text=text[:1].upper() + text[1:], is_table=False)


def _enforce_limit(result: SourceFigures, limit: int) -> None:
    """Keep at most `limit` figures: the best by (kept, confidence), in their
    original order; the files of the dropped ones are removed."""
    if len(result.figures) <= limit:
        return
    ranked = sorted(range(len(result.figures)), key=lambda i: (not result.figures[i].excluded, result.figures[i].confidence), reverse=True)
    chosen = set(ranked[:limit])
    for i, record in enumerate(result.figures):
        if i not in chosen:
            (result.directory / record.asset).unlink(missing_ok=True)
    result.figures = [r for i, r in enumerate(result.figures) if i in chosen]
    result.warnings.append(f"more than {limit} figure candidates; kept the {limit} most likely")
