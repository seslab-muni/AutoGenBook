"""A statement of how AI was used, closing an exported book (issue #384, D2b).

The caller hands the facts over (`AiUse`, read from the JSON file `--ai-use` names; the web API
writes it from a project's section history before an export). The statement says only what
those facts support: how many sections the system drafted, how many its automated review
revised, how many people wrote or changed, where they accepted the assistant's wording, who
edited and who commented. It never states a share of authorship: section counts are counts of
sections, not of words or effort. Czech for a Czech book, English otherwise.

    statement_markdown(AiUse.from_json(data), language="cs")  # -> Markdown parts, heading first
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class AiUse:
    sections: int = 0
    """Sections with text."""
    drafted: int = 0
    """Sections whose text the system drafted (a run wrote it)."""
    revised: int = 0
    """Of those, sections the automated review revised."""
    edited: int = 0
    """Sections people changed after the system's draft."""
    by_people: int = 0
    """Sections people wrote without a system draft."""
    unknown: int = 0
    """Sections whose text predates the record: how it came to be is not known."""
    suggestions: int = 0
    """Sections where people accepted wording the AI assistant suggested."""
    models: list[str] = field(default_factory=list)
    editors: list[str] = field(default_factory=list)
    commenters: list[str] = field(default_factory=list)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "AiUse":
        def count(name: str) -> int:
            try:
                return max(0, int(data.get(name) or 0))
            except (TypeError, ValueError):
                return 0

        def names(name: str) -> list[str]:
            value = data.get(name) or []
            return [str(v).strip() for v in value if str(v).strip()][:50] if isinstance(value, list) else []

        return cls(
            sections=count("sections"), drafted=count("drafted"), revised=count("revised"),
            edited=count("edited"), by_people=count("by_people"), unknown=count("unknown"),
            suggestions=count("suggestions"), models=names("models"), editors=names("editors"),
            commenters=names("commenters"),
        )

    @property
    def ai_used(self) -> bool:
        return self.drafted > 0 or self.suggestions > 0


def _join(names: list[str], conjunction: str) -> str:
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {conjunction} {names[-1]}"


def _cs_sections(n: int) -> str:
    """oddíl / oddíly / oddílů after a number (nominative/accusative)."""
    return "oddíl" if n == 1 else "oddíly" if 2 <= n <= 4 else "oddílů"


def _en_sections(n: int) -> str:
    return "section" if n == 1 else "sections"


def _english(use: AiUse) -> list[str]:
    parts = ["## How this text was prepared {.unnumbered}"]
    if use.ai_used:
        model = f" (language model: {_join(use.models, 'and')})" if use.models else ""
        parts.append(
            f"This text was prepared with AutoGenBook, a system that uses generative AI{model} to draft "
            "text from sources the authors selected and uploaded."
        )
    else:
        parts.append("No part of this text was drafted by an AI system.")
    sentences: list[str] = []
    if use.drafted:
        revised = f"; its automated review then revised {use.revised} of them" if use.revised else ""
        sentences.append(f"The system drafted {use.drafted} of the {use.sections} sections{revised}.")
    if use.by_people:
        sentences.append(f"People wrote {use.by_people} {_en_sections(use.by_people)} without a system draft.")
    if use.edited:
        sentences.append(f"People changed {use.edited} {_en_sections(use.edited)} after the system's draft.")
    if use.suggestions:
        sentences.append(
            f"In {use.suggestions} {_en_sections(use.suggestions)}, people accepted wording suggested by the AI assistant."
        )
    if use.unknown:
        sentences.append(
            f"For {use.unknown} {_en_sections(use.unknown)}, the record does not show how the text came to be "
            "(it was written before the record began)."
        )
    if sentences:
        parts.append(" ".join(sentences))
    people: list[str] = []
    if use.editors:
        people.append(f"Edited by {_join(use.editors, 'and')}.")
    if use.commenters:
        people.append(f"Commented on by {_join(use.commenters, 'and')}.")
    if people:
        parts.append(" ".join(people))
    if use.drafted:
        parts.append(
            "The system checked its citations automatically against the cited passages of the sources. "
            "Such a check can miss errors and does not replace reading by a person."
        )
    return parts


def _czech(use: AiUse) -> list[str]:
    parts = ["## Jak text vznikl {.unnumbered}"]
    if use.ai_used:
        model = f" (jazykový model: {_join(use.models, 'a')})" if use.models else ""
        parts.append(
            f"Text vznikl s pomocí systému AutoGenBook, který s využitím generativní umělé inteligence{model} "
            "navrhuje text ze zdrojů, jež vybrali a nahráli autoři."
        )
    else:
        parts.append("Žádnou část textu nenavrhl systém umělé inteligence.")
    sentences: list[str] = []
    if use.drafted:
        revised = f" a jeho automatická kontrola z nich následně upravila {use.revised}" if use.revised else ""
        sentences.append(f"Systém navrhl {use.drafted} z {use.sections} oddílů{revised}.")
    if use.by_people:
        sentences.append(f"Lidé napsali {use.by_people} {_cs_sections(use.by_people)} bez návrhu systému.")
    if use.edited:
        sentences.append(f"Lidé upravili {use.edited} {_cs_sections(use.edited)} po návrhu systému.")
    if use.suggestions:
        where = "oddílu" if use.suggestions == 1 else "oddílech"
        sentences.append(f"V {use.suggestions} {where} lidé přijali formulace navržené asistentem AI.")
    if use.unknown:
        which = "oddílu" if use.unknown == 1 else "oddílů"
        sentences.append(
            f"U {use.unknown} {which} záznam neuvádí, jak text vznikl (vznikl dříve, než se záznam začal vést)."
        )
    if sentences:
        parts.append(" ".join(sentences))
    people: list[str] = []
    if use.editors:
        people.append(f"Text upravovali: {_join(use.editors, 'a')}.")
    if use.commenters:
        people.append(f"Text komentovali: {_join(use.commenters, 'a')}.")
    if people:
        parts.append(" ".join(people))
    if use.drafted:
        parts.append(
            "Citace systém automaticky zkontroloval proti citovaným pasážím zdrojů. "
            "Taková kontrola může chyby přehlédnout a nenahrazuje čtení člověkem."
        )
    return parts


def statement_markdown(use: AiUse, *, language: str) -> list[str]:
    """The statement as Markdown parts (an unnumbered heading, then paragraphs)."""
    return _czech(use) if (language or "").lower().startswith("cs") else _english(use)
