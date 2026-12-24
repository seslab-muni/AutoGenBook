"""Small generated documents for the figure-mining tests: no binary fixtures in
the repository, every file is built from code (matplotlib for PDF pages,
python-pptx, python-docx, Pillow)."""

from __future__ import annotations

import io
from pathlib import Path

A4 = (8.27, 11.69)
BODY = (
    "Service systems combine people, technology and information. As Figure 1 shows, the share of services "
    "in employment has grown for decades while manufacturing declined. The text around a figure is ordinary "
    "running prose set in one column, several lines long, so the miner can tell it from labels."
)


def logo_png(colour: tuple[int, int, int] = (200, 30, 30), size: int = 120) -> bytes:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (size, size), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse([8, 8, size - 8, size - 8], fill=colour)
    draw.rectangle([size // 3, size // 3, 2 * size // 3, 2 * size // 3], fill="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def photo_png(width: int = 480, height: int = 320, seed: int = 7) -> bytes:
    """A photograph-like picture: smooth gradients plus noise (thousands of colours)."""
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:height, 0:width]
    base = np.stack([x / width * 255, y / height * 255, (x + y) / (width + height) * 255], axis=-1)
    noisy = np.clip(base + rng.normal(0, 18, base.shape), 0, 255).astype("uint8")
    buffer = io.BytesIO()
    Image.fromarray(noisy, "RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def _paragraph(fig, top: float, text: str = BODY, size: float = 10.0) -> float:
    import textwrap

    for line in textwrap.wrap(text, 95):
        fig.text(0.1, top, line, fontsize=size, va="top")
        top -= 0.018
    return top


def _logo(fig) -> None:
    import numpy as np
    from PIL import Image

    logo = np.asarray(Image.open(io.BytesIO(logo_png())))
    ax = fig.add_axes([0.82, 0.86, 0.08, 0.06])
    ax.imshow(logo)
    ax.axis("off")


def make_pdf(path: Path) -> Path:
    """Four A4 pages:

    1. title, a paragraph and the logo (top right; the logo is on every page);
    2. a paragraph, a vector line chart, "Figure 1: ..." below it;
    3. a raster photograph with "Figure 2: ..." below it;
    4. a boxed paragraph (a frame around text, not a figure).
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.patches import Rectangle
    from PIL import Image

    plt.rcParams["pdf.fonttype"] = 42
    with PdfPages(path) as pdf:
        fig = plt.figure(figsize=A4)
        fig.text(0.1, 0.9, "Services and the economy", fontsize=20, va="top")
        _paragraph(fig, 0.8)
        _logo(fig)
        pdf.savefig(fig)
        plt.close(fig)

        fig = plt.figure(figsize=A4)
        _logo(fig)
        top = _paragraph(fig, 0.82)
        ax = fig.add_axes([0.15, top - 0.36, 0.7, 0.3])
        years = np.arange(1950, 2021)
        ax.plot(years, 30 + (years - 1950) * 0.6, label="Services")
        ax.plot(years, 45 - (years - 1950) * 0.3, label="Manufacturing")
        ax.set_xlabel("Year")
        ax.set_ylabel("Share of employment (%)")
        ax.legend()
        fig.text(0.1, top - 0.42, "Figure 1: Growth of service employment, 1950-2020.", fontsize=9, va="top")
        _paragraph(fig, top - 0.47, "The chart makes the long trend visible. " * 4)
        pdf.savefig(fig)
        plt.close(fig)

        fig = plt.figure(figsize=A4)
        _logo(fig)
        top = _paragraph(fig, 0.82, "A photograph documents a service encounter in a bank branch. " * 3)
        ax = fig.add_axes([0.2, top - 0.33, 0.6, 0.28])
        ax.imshow(np.asarray(Image.open(io.BytesIO(photo_png()))))
        ax.axis("off")
        fig.text(0.1, top - 0.36, "Figure 2: A service encounter at a bank counter.", fontsize=9, va="top")
        pdf.savefig(fig)
        plt.close(fig)

        fig = plt.figure(figsize=A4)
        _logo(fig)
        fig.add_artist(Rectangle((0.08, 0.55), 0.84, 0.3, transform=fig.transFigure, fill=False, linewidth=1.0))
        _paragraph(fig, 0.83, "Key point. " + BODY + " " + BODY)
        pdf.savefig(fig)
        plt.close(fig)
    return path


def make_pptx(path: Path) -> Path:
    """Three slides with the logo picture on each; slide 2 has a large
    picture and a caption text box."""
    from pptx import Presentation
    from pptx.util import Inches, Pt

    presentation = Presentation()
    layout = presentation.slide_layouts[5]  # title only
    for number in range(1, 4):
        slide = presentation.slides.add_slide(layout)
        slide.shapes.title.text = f"Slide {number}: service design"
        slide.shapes.add_picture(io.BytesIO(logo_png()), Inches(9.0), Inches(0.1), width=Inches(0.6))
        if number == 2:
            slide.shapes.add_picture(io.BytesIO(photo_png()), Inches(1.5), Inches(1.8), width=Inches(6.0))
            box = slide.shapes.add_textbox(Inches(1.5), Inches(6.0), Inches(6.0), Inches(0.5))
            box.text_frame.text = "Figure 3: Customers queueing at a service desk."
            box.text_frame.paragraphs[0].runs[0].font.size = Pt(12)
    presentation.save(str(path))
    return path


def make_docx(path: Path) -> Path:
    from docx import Document
    from docx.shared import Inches

    document = Document()
    document.add_paragraph("Service blueprints map the front and back stage of a service. Figure 4 shows one.")
    document.add_picture(io.BytesIO(photo_png(seed=11)), width=Inches(4.0))
    document.add_paragraph("Figure 4: A service blueprint drawn on a whiteboard.")
    document.add_paragraph("The blueprint is discussed in the workshop.")
    document.save(str(path))
    return path


def make_image(path: Path) -> Path:
    path.write_bytes(photo_png(seed=3))
    return path


def make_long_pdf(path: Path, pages: int) -> Path:
    """`pages` pages, each with a paragraph and a captioned line chart whose
    position shifts from page to page (identical objects at one place on many
    pages would be page furniture, not figures)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.backends.backend_pdf import PdfPages

    plt.rcParams["pdf.fonttype"] = 42
    x = np.linspace(0, 10, 50)
    with PdfPages(path) as pdf:
        for n in range(pages):
            fig = plt.figure(figsize=A4)
            top = _paragraph(fig, 0.9 - (n % 25) * 0.01)
            ax = fig.add_axes([0.15 + (n % 7) * 0.01, top - 0.35, 0.6, 0.28])
            ax.plot(x, np.sin(x + n))
            fig.text(0.1, top - 0.41, f"Figure {n + 1}: Signal number {n + 1}.", fontsize=9, va="top")
            pdf.savefig(fig)
            plt.close(fig)
    return path


def make_chart_pptx(path: Path) -> Path:
    """Two slides: a title slide, and a native (vector) bar chart with a
    caption - content only a renderer can turn into a picture."""
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    presentation = Presentation()
    presentation.slides.add_slide(presentation.slide_layouts[0]).shapes.title.text = "Service growth"
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Employment by sector"
    data = CategoryChartData()
    data.categories = ["1990", "2000", "2010", "2020"]
    data.add_series("Services", (55, 61, 68, 72))
    data.add_series("Industry", (30, 27, 24, 21))
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.6), Inches(8), Inches(4.4), data)
    box = slide.shapes.add_textbox(Inches(1), Inches(6.2), Inches(8), Inches(0.5))
    box.text_frame.text = "Figure 5: Employment shares by sector, 1990-2020."
    presentation.save(str(path))
    return path


def every_figure_fits(monkeypatch) -> None:  # noqa: ANN001
    """For whole runs of the bench book: its sections (history of computing) fit
    none of these figures (services), and the fake embeddings are bags of words.
    Without a similarity floor each figure is still offered only to the section
    it matches best (`engine.figures.select`)."""
    monkeypatch.setattr("engine.figures.select.DENSE_FLOOR", -1.0)


def _hairline_flowchart(fig, bottom: float) -> None:
    """Four outlined boxes joined by arrows, grey hairline strokes only (no fill, no image)."""
    from matplotlib.patches import FancyArrowPatch, Rectangle

    steps = ["Request", "Triage", "Resolve", "Follow-up"]
    for i, step in enumerate(steps):
        x = 0.14 + i * 0.2
        fig.add_artist(Rectangle((x, bottom), 0.13, 0.08, transform=fig.transFigure, fill=False, linewidth=0.3, edgecolor="0.6"))
        fig.text(x + 0.065, bottom + 0.04, step, fontsize=6, ha="center", va="center")
        if i:
            fig.add_artist(FancyArrowPatch((x - 0.07, bottom + 0.04), (x, bottom + 0.04), transform=fig.transFigure,
                                           arrowstyle="->", linewidth=0.3, color="0.6", mutation_scale=6))
    for i in range(3):  # a feedback loop under the boxes
        x = 0.205 + i * 0.2
        fig.add_artist(FancyArrowPatch((x + 0.2, bottom - 0.005), (x, bottom - 0.005), transform=fig.transFigure,
                                       arrowstyle="->", linewidth=0.3, color="0.6", mutation_scale=6, connectionstyle="arc3,rad=0.4"))


def _one_path_diagram(fig, bottom: float) -> None:
    """Three labelled nodes whose four arrows are drawn as one path."""
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as MplPath

    points, codes = [], []
    for (x0, y0), (x1, y1) in [((0.3, 0.2), (0.5, 0.0)), ((0.5, 0.0), (0.7, 0.2)), ((0.7, 0.2), (0.3, 0.2)), ((0.62, 0.03), (0.42, 0.13))]:
        points += [(x0, y0), (x1, y1), (x1 - 0.02, y1 + 0.01), (x1, y1), (x1 - 0.01, y1 + 0.02)]
        codes += [MplPath.MOVETO, MplPath.LINETO, MplPath.MOVETO, MplPath.LINETO, MplPath.LINETO]
    points = [(x, bottom + y) for x, y in points]
    fig.add_artist(PathPatch(MplPath(points, codes), transform=fig.transFigure, fill=False, linewidth=0.8))
    for (x, y), name in zip([(0.3, 0.215), (0.5, -0.02), (0.7, 0.215)], ["Institution", "Practices", "Technology"]):
        fig.text(x, bottom + y, name, fontsize=8, ha="center")


def make_outline_pdf(path: Path) -> Path:
    """Drawings without fills or images (issue #232), four A4 pages:

    1. a hairline flowchart of outlined boxes with "Figure 1: ..." below it;
    2. a diagram whose arrows are one path, "Figure 2: ..." above it;
    3. the same one-path diagram with no caption (a lone path: not a figure);
    4. the hairline flowchart with no caption (too faint to be sure: not a figure).
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages

    plt.rcParams["pdf.fonttype"] = 42
    with PdfPages(path) as pdf:
        for page in range(4):
            fig = plt.figure(figsize=A4)
            top = _paragraph(fig, 0.9)
            if page in (0, 3):
                _hairline_flowchart(fig, top - 0.12)
                if page == 0:
                    fig.text(0.1, top - 0.16, "Figure 1: How a service request moves through the desk.", fontsize=9, va="top")
            else:
                if page == 1:
                    fig.text(0.1, top - 0.07, "Figure 2: Structuration in service ecosystems.", fontsize=9, va="top")
                _one_path_diagram(fig, top - 0.32)
            _paragraph(fig, top - 0.4, "The drawing sums up the argument of this section. " * 4)
            pdf.savefig(fig)
            plt.close(fig)
    return path


def make_caption_race_pdf(path: Path) -> Path:
    """One A4 page (review of #232): "Table 1: ..." over a dense ruled table, then "Figure 2: ..."
    over a flowchart of boxes full of text. Both drawings are doubtful (a ruled table, boxed text);
    the table must claim its own caption, not the figure's, and the flowchart gets "Figure 2". The
    figure caption's short second line, aligned with the first, continues it."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.patches import Rectangle

    plt.rcParams["pdf.fonttype"] = 42
    with PdfPages(path) as pdf:
        fig = plt.figure(figsize=A4)
        top = _paragraph(fig, 0.9)
        fig.text(0.1, top - 0.02, "Table 1: Revenue by segment.", fontsize=9, va="top")
        y0, rows = top - 0.04, 6
        for r in range(rows + 1):
            fig.add_artist(Rectangle((0.1, y0 - r * 0.016), 0.45, 0.0005, transform=fig.transFigure, color="k", lw=0))
            if r < rows:
                for c, word in enumerate(["Model A", "Owner X", "Revenue", "Risk Hi"]):
                    fig.text(0.105 + c * 0.11, y0 - r * 0.016 - 0.003, f"{word}{r}", fontsize=9, va="top")
        bottom = y0 - rows * 0.016
        fig.text(0.1, bottom - 0.02, "Figure 2: The service desk process, from the initial request", fontsize=9, va="top")
        fig.text(0.1, bottom - 0.034, "on our own crews", fontsize=9, va="top")
        yb = bottom - 0.13
        for i in range(3):
            x = 0.1 + i * 0.17
            fig.add_artist(Rectangle((x, yb), 0.10, 0.06, transform=fig.transFigure, fill=False, lw=0.8))
            for k, word in enumerate(["Receive the", "customer's", "request now"]):
                fig.text(x + 0.005, yb + 0.058 - k * 0.019, word, fontsize=12, va="top")
            if i:
                fig.add_artist(Rectangle((x - 0.04, yb + 0.035), 0.04, 0.0008, transform=fig.transFigure, color="k"))
        _paragraph(fig, yb - 0.05)
        pdf.savefig(fig)
        plt.close(fig)
    return path
