"""Text alternatives (alt text) of the figures a book prints, drafted by the vision model.

`draft_alt_text` shows the vision model (the `vision` role, as `engine.figures.describe` uses it)
the picture, the caption the book prints under it and the paragraph of the book that refers to
it, and asks for a short text alternative in the book's language: what the picture shows that the
caption does not say (for a chart the trend and the key values), never "image of". A draft is a
draft: research on alt text for STEM figures finds errors automatic metrics miss, so the web app
shows it as drafted until a person confirms or corrects it.

`out/figure_alts.json` holds one entry per figure id: `{alt, state, drafted, source?, caption?}`: `state`
`drafted` or `confirmed`; `drafted` whether the system drafted the text (false: a person wrote it;
a missing one counts as drafted); `source` `"authors"` on the ones the web API writes (the authors'
current ones), absent on the engine's own drafts, which a fresh run drops. Exports
print a confirmed one (`printed_alts`; a draft nobody checked is not printed) as the picture's
alternative text: `alt` in Markdown, the picture's description in Word,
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
# Only English openings that say nothing: "Image of a chart …" -> "A chart …". Not "Figure shows
# that …" (a clause would be left) nor a Czech one: "Obrázek zobrazuje mapu" without its opening
# would leave the accusative behind ("Mapu"); the prompt asks the model not to open so.
_OPENERS = re.compile(
    r"^(?:an?\s+|the\s+)?(?:image|picture|photo(?:graph)?|illustration)\s+(?:of|showing|depicting)\s+(?!that\b)",
    re.IGNORECASE,
)
_EMPTY_PARENS = re.compile(r"\s*\((?:\s*(?:see|viz|cf\.|srov\.)?[\s;,]*)\)", re.IGNORECASE)
_QUOTE_PAIRS = {'"': '"', "“": "”", "„": "“", "'": "'"}


class AltText(BaseModel):
    alt: str = Field(description="The text alternative, at most 40 words")


def strip_markers(text: str) -> str:
    """A text without the book's markers: citations (`[kb_…]`, `\\cite{…}`), figure placements and
    references, on one line. An alt text must not carry them (the citation step would rewrite them
    inside the attribute), nor a paragraph shown to the model."""
    from engine.assemble.citations import find_citations  # noqa: PLC0415 - figures load first
    from engine.figures.markers import PLACEMENT_RE, remove_references  # noqa: PLC0415

    original = " ".join(str(text or "").split())
    text = PLACEMENT_RE.sub("", original)
    text = remove_references(re.sub(r"\(\s*fig:([A-Za-z0-9_]+)\s*\)", r"([fig:\1])", text), frozenset())[0]
    for match in reversed(find_citations(text)):
        text = text[: match.start] + text[match.end :]
    text = " ".join(text.split())
    if text != original:  # tidy only where a marker went: a person's own spacing stays as it is
        text = _EMPTY_PARENS.sub("", text)
        text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    return text.strip()


def clean_alt(text: str) -> str:
    """One line, no markers, no quotes around it, no "Image of" opening, at most `MAX_ALT_CHARS`."""
    text = strip_markers(text)
    # Quotes around the whole text go; quotes inside it ("Labels read "Yes"") stay whole.
    if len(text) >= 2 and _QUOTE_PAIRS.get(text[0]) == text[-1]:
        inner = text[1:-1]
        if text[0] not in inner and text[-1] not in inner:
            text = inner.strip()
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
        "language_name": language_name, "caption": strip_markers(caption) or "(none)",
        "paragraph": strip_markers(paragraph) or "(none)",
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


def printed_alts(alts: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """The text alternatives an export prints: only the ones a person confirmed or wrote
    (`state: confirmed`). A draft nobody checked is not printed - the caption stands in, as for a
    figure without one: measured, about one draft in ten was wrong and some named labels the
    picture does not have, and a blind reader cannot tell (docs/ENGINE_REWRITE.md A.16)."""
    out = {}
    for key, entry in alts.items():
        text = strip_markers(str(entry.get("alt") or ""))
        if entry.get("state") == "confirmed" and text:
            out[key] = text
    return out


def save_alts(out_dir: Path, figures: Mapping[str, Mapping[str, Any]]) -> Path:
    path = out_dir / ALT_FILE
    atomic_write_json(path, {"version": 1, "figures": dict(figures)})
    return path


def attribute_value(text: str) -> str:
    """A text as a pandoc attribute value inside double quotes."""
    return " ".join(text.split()).replace("\\", "\\\\").replace('"', '\\"')
