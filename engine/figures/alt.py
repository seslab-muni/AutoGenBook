"""Text alternatives (alt text) of the figures a book prints, drafted by the vision model.

`draft_alt_text` shows the vision model (the `vision` role, as `engine.figures.describe` uses it)
the picture, the caption the book prints under it and the paragraph of the book that refers to
it, and asks for a short text alternative in the book's language: what the picture shows that the
caption does not say (for a chart the trend and the key values), never "image of". A draft is a
draft: research on alt text for STEM figures finds errors automatic metrics miss, so the web app
shows it as drafted until a person confirms or corrects it.

`out/figure_alts.json` holds one entry per figure id: `{alt, state, source?}` (`state` drafted or
confirmed; the web API writes the authors' current ones, marked `"source": "authors"`). Exports
print it as the picture's alternative text: `alt` in Markdown, the picture's description in Word,
`\\includegraphics[alt=...]` in LaTeX (a tagged PDF only would carry it to a screen reader; the
book template does not tag the PDF).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from pydantic import BaseModel, Field

from engine.figures.describe import image_data_url
from engine.llm.client import LLMClient
from engine.prompts import render
from engine.util.fs import atomic_write_json, read_json

ALT_FILE = "figure_alts.json"
MAX_ALT_CHARS = 400
_OPENERS = re.compile(
    r"^(?:an?\s+|the\s+)?(?:image|picture|photo(?:graph)?|figure|graphic|illustration|obrázek|snímek|fotografie|graf)"
    r"\s+(?:of|showing|shows|depicting|that shows|zobrazuje|ukazuje|zachycuje|s)\s+",
    re.IGNORECASE,
)


class AltText(BaseModel):
    alt: str = Field(description="The text alternative, at most 40 words")


def clean_alt(text: str) -> str:
    """One line, no quotes around it, no "Image of" opening, at most `MAX_ALT_CHARS`."""
    text = " ".join(str(text or "").split()).strip().strip('"“”„')
    text = _OPENERS.sub("", text).strip()
    if text:
        text = text[0].upper() + text[1:]
    if len(text) > MAX_ALT_CHARS:
        text = text[:MAX_ALT_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text


async def draft_alt_text(
    llm: LLMClient, image: Path, *, caption: str, paragraph: str, language_name: str,
    api_key: str | None = None,
) -> str:
    """One figure's drafted text alternative (cleaned); raises on a model or network failure."""
    messages = render("figures/alt", {
        "language_name": language_name, "caption": caption.strip() or "(none)",
        "paragraph": paragraph.strip() or "(none)",
    })
    url = image_data_url(image)
    for message in messages:
        if message["role"] == "user":
            message["content"] = [  # type: ignore[assignment]
                {"type": "text", "text": message["content"]},
                {"type": "image_url", "image_url": {"url": url}},
            ]
    settings = llm.settings
    out = await llm.structured(
        messages, AltText, label="figures.alt", role="vision", temperature=0.1,
        base_url=settings.vision_base_url, api_key=api_key,
    )
    return clean_alt(out.alt)


def load_alts(out_dir: Path) -> dict[str, dict[str, Any]]:
    data = read_json(out_dir / ALT_FILE)
    figures = data.get("figures") if isinstance(data, dict) else None
    return {str(k): v for k, v in figures.items() if isinstance(v, dict) and str(v.get("alt") or "").strip()} if isinstance(figures, dict) else {}


def save_alts(out_dir: Path, figures: Mapping[str, Mapping[str, Any]]) -> Path:
    path = out_dir / ALT_FILE
    atomic_write_json(path, {"version": 1, "figures": dict(figures)})
    return path


def attribute_value(text: str) -> str:
    """A text as a pandoc attribute value inside double quotes."""
    return " ".join(text.split()).replace("\\", "\\\\").replace('"', '\\"')
