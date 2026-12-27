"""A statement of how AI was used, closing an exported book (issue #384, D2b).

The caller hands the facts over (`AiUse`, read from the JSON file `--ai-use` names; the web API
writes it from a project's section history before an export). The statement says only what
those facts support: how many sections the system drafted, how many its automated review
revised, how many people wrote or changed, how many the AI assistant drafted at someone's request,
where people accepted the assistant's wording, how many people edited and commented, and how many chapter summaries with key terms the
system drafted (and people then edited) when the export prints them. It names
no one and never states a share of authorship: section counts are counts of sections, not of
words or effort. A section whose text predates the record is said to be unknown, never claimed.
It closes with the authors' declaration that they are responsible for the content
(`RESPONSIBILITY`): not a fact from the record but what switching the statement on declares, so
it closes every variant, and names no one either (the title page names the authors). Czech for a
Czech book, English otherwise.

    statement_markdown(AiUse.from_json(data), language="cs")  # -> Markdown parts, heading first
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping


# The statement's last paragraph, in every variant (issue #397 follow-up: the owner's decision).
RESPONSIBILITY = {
    "cs": "Za obsah textu odpovídají jeho autoři.",
    "en": "The authors are responsible for the content of this text.",
}


@dataclass(frozen=True)
class AiUse:
    sections: int = 0
    """Sections with text (those the export prints)."""
    drafted: int = 0
    """Sections whose text the system drafted (a run wrote it)."""
    revised: int = 0
    """Of those, sections the automated review revised."""
    edited: int = 0
    """Sections whose text people changed after the system's draft (it differs from the draft)."""
    by_people: int = 0
    """Sections people wrote without a system draft."""
    by_assistant: int = 0
    """Sections the AI assistant drafted at a person's request (accepted suggestions only)."""
    unknown: int = 0
    """Sections whose text predates the record: how it came to be is not known."""
    suggestions: int = 0
    """Sections where people accepted wording the AI assistant suggested."""
    runs: int = 0
    """Generation runs that wrote text into the project (some may predate the record)."""
    web: bool = False
    """A drafting run also searched the web."""
    models: list[str] = field(default_factory=list)
    """The main language models of the drafting runs and the assistant (helper models not listed)."""
    editors: int = 0
    """People whose changes are in the text."""
    commenters: int = 0
    """People who commented."""
    digests: int = 0
    """Chapters whose summary and key terms the export prints and the system drafted (0: the export
    prints none, or only ones people wrote)."""
    digests_edited: int = 0
    """Of those, chapters whose summary or key terms people changed after the system's draft."""
    glossary: bool = True
    """The export prints a glossary of the digests' key terms (the engine sets it from what it prints)."""
    alts: int = 0
    """Printed figures whose text alternative the system drafted (the engine counts what it prints)."""
    alts_confirmed: int = 0
    """Of those, the ones people confirmed or corrected."""

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "AiUse":
        def count(name: str) -> int:
            value = data.get(name)
            if isinstance(value, list):  # a list of names counts its people
                return len([v for v in value if str(v).strip()])
            try:
                return max(0, int(value or 0))
            except (TypeError, ValueError):
                return 0

        models = data.get("models") or []
        return cls(
            sections=count("sections"), drafted=count("drafted"), revised=count("revised"),
            edited=count("edited"), by_people=count("by_people"), by_assistant=count("by_assistant"),
            unknown=count("unknown"), suggestions=count("suggestions"), runs=count("runs"),
            web=bool(data.get("web")),
            models=[str(m).strip() for m in models if str(m).strip()][:10] if isinstance(models, list) else [],
            editors=count("editors"), commenters=count("commenters"),
            digests=count("digests"), digests_edited=min(count("digests_edited"), count("digests")),
            glossary=bool(data.get("glossary", True)),
            alts=count("alts"), alts_confirmed=min(count("alts_confirmed"), count("alts")),
        )

    @property
    def ai_used(self) -> bool:
        """AI wrote text that is in the book."""
        return self.drafted > 0 or self.suggestions > 0 or self.by_assistant > 0 or self.digests > 0 or self.alts > 0

    @property
    def ai_maybe(self) -> bool:
        """AI generated text in the project, but the record cannot say whether any of it is in the
        book (its sections predate the record)."""
        return not self.ai_used and self.runs > 0 and self.unknown > 0


def _plain(text: str) -> str:
    """A model's name as literal text in Markdown."""
    return re.sub(r"([\\`*_{}\[\]()#+!|<>$~])", r"\\\1", text)


def _join(names: list[str], conjunction: str) -> str:
    names = [_plain(n) for n in names]
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {conjunction} {names[-1]}"


def _cs(n: int, one: str, few: str, many: str) -> str:
    return one if n == 1 else few if 2 <= n <= 4 else many


def _en(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def _english(use: AiUse) -> list[str]:
    parts = ["## How this text was prepared {.unnumbered}"]
    if use.ai_used:
        label = _en(len(use.models), "main language model", "main language models")
        model = f" ({label}: {_join(use.models, 'and')})" if use.models else ""
        origin = "sources the authors selected and uploaded" + (" and from web searches" if use.web else "")
        parts.append(
            f"This text was prepared with AutoGenBook, a system that uses generative AI{model} to draft text from {origin}."
        )
    elif use.ai_maybe:
        parts.append(
            "AutoGenBook, a system that uses generative AI to draft text from sources the authors selected and uploaded, "
            "was used in this project."
        )
    elif not use.unknown:
        parts.append("No part of this text was drafted by an AI system.")
    sentences: list[str] = []
    if use.drafted:
        revised = f"; its automated review then revised {use.revised} of them" if use.revised else ""
        sentences.append(
            f"The system drafted {use.drafted} of the {use.sections} {_en(use.sections, 'section', 'sections')}{revised}."
        )
    if use.by_assistant:
        sentences.append(
            f"The AI assistant drafted {use.by_assistant} {_en(use.by_assistant, 'section', 'sections')} at people's request."
        )
    if use.by_people:
        sentences.append(f"People wrote {use.by_people} {_en(use.by_people, 'section', 'sections')} without a system draft.")
    if use.edited:
        sentences.append(f"People changed {use.edited} {_en(use.edited, 'section', 'sections')} after the system's draft.")
    if use.suggestions:
        sentences.append(
            f"In {use.suggestions} {_en(use.suggestions, 'section', 'sections')}, people accepted wording suggested by the AI assistant."
        )
    if use.digests:
        n, m = use.digests, use.digests_edited
        edited = "" if not m else f"; people edited {m} of them" if m < n else "; people then edited them" if n == 1 else "; people edited all of them"
        sentences.append(f"The system drafted the summary and key terms of {n} {_en(n, 'chapter', 'chapters')}{edited}.")
        if use.glossary:
            sentences.append("The glossary is compiled from these key terms.")
    if use.alts:
        n, m = use.alts, use.alts_confirmed
        confirmed = "" if not m else f"; people confirmed or corrected {m} of them" if m < n else "; people confirmed or corrected it" if n == 1 else "; people confirmed or corrected all of them"
        sentences.append(f"The system drafted the text alternatives of {n} {_en(n, 'figure', 'figures')}{confirmed}.")
    if use.unknown:
        sentences.append(
            f"For {use.unknown} {_en(use.unknown, 'section', 'sections')}, the record does not show how the text came to be "
            "(it was written before the record began)."
        )
    if sentences:
        parts.append(" ".join(sentences))
    people: list[str] = []
    if use.editors:
        people.append(f"{use.editors} {_en(use.editors, 'person', 'people')} edited the text.")
    if use.commenters:
        people.append(f"{use.commenters} {_en(use.commenters, 'person', 'people')} commented on it.")
    if people:
        parts.append(" ".join(people))
    parts.append(RESPONSIBILITY["en"])
    return parts


def _czech(use: AiUse) -> list[str]:
    parts = ["## Jak text vznikl {.unnumbered}"]
    if use.ai_used:
        label = _cs(len(use.models), "hlavní jazykový model", "hlavní jazykové modely", "hlavní jazykové modely")
        model = f" ({label}: {_join(use.models, 'a')})" if use.models else ""
        origin = "ze zdrojů, jež vybrali a nahráli autoři" + (", a z výsledků vyhledávání na webu" if use.web else "")
        parts.append(
            f"Text vznikl s pomocí systému AutoGenBook, který s využitím generativní umělé inteligence{model} "
            f"navrhuje text {origin}."
        )
    elif use.ai_maybe:
        parts.append(
            "V tomto projektu byl použit systém AutoGenBook, který s využitím generativní umělé inteligence navrhuje "
            "text ze zdrojů, jež vybrali a nahráli autoři."
        )
    elif not use.unknown:
        parts.append("Žádnou část textu nenavrhl systém umělé inteligence.")
    sentences: list[str] = []
    if use.drafted:
        revised = f" a jeho automatická kontrola z nich následně upravila {use.revised}" if use.revised else ""
        sentences.append(
            f"Systém navrhl {use.drafted} z {use.sections} {_cs(use.sections, 'oddílu', 'oddílů', 'oddílů')}{revised}."
        )
    if use.by_assistant:
        sentences.append(
            f"Asistent AI na žádost lidí navrhl {use.by_assistant} {_cs(use.by_assistant, 'oddíl', 'oddíly', 'oddílů')}."
        )
    if use.by_people:
        sentences.append(f"Lidé napsali {use.by_people} {_cs(use.by_people, 'oddíl', 'oddíly', 'oddílů')} bez návrhu systému.")
    if use.edited:
        sentences.append(f"Lidé upravili {use.edited} {_cs(use.edited, 'oddíl', 'oddíly', 'oddílů')} po návrhu systému.")
    if use.suggestions:
        where = "oddílu" if use.suggestions == 1 else "oddílech"
        sentences.append(f"V {use.suggestions} {where} lidé přijali formulace navržené asistentem AI.")
    if use.digests:
        n, m = use.digests, use.digests_edited
        edited = "" if not m else f"; lidé je u {m} z nich upravili" if m < n else "; lidé je poté upravili" if n == 1 else "; lidé je u všech upravili"
        sentences.append(f"Systém navrhl shrnutí a klíčové pojmy {n} {_cs(n, 'kapitoly', 'kapitol', 'kapitol')}{edited}.")
        if use.glossary:
            sentences.append("Slovník pojmů je sestaven z těchto klíčových pojmů.")
    if use.alts:
        n, m = use.alts, use.alts_confirmed
        confirmed = "" if not m else f"; lidé z nich {m} potvrdili nebo opravili" if m < n else "; lidé ji potvrdili nebo opravili" if n == 1 else "; lidé je všechny potvrdili nebo opravili"
        sentences.append(f"Systém navrhl textové alternativy {n} {_cs(n, 'obrázku', 'obrázků', 'obrázků')}{confirmed}.")
    if use.unknown:
        which = "oddílu" if use.unknown == 1 else "oddílů"
        sentences.append(
            f"U {use.unknown} {which} záznam neuvádí, jak text vznikl (vznikl dříve, než se záznam začal vést)."
        )
    if sentences:
        parts.append(" ".join(sentences))
    people: list[str] = []
    if use.editors:
        people.append(
            "Text "
            + _cs(use.editors, f"upravoval {use.editors} člověk", f"upravovali {use.editors} lidé", f"upravovalo {use.editors} lidí")
            + "."
        )
    if use.commenters:
        people.append(
            "Text "
            + _cs(use.commenters, f"komentoval {use.commenters} člověk", f"komentovali {use.commenters} lidé",
                  f"komentovalo {use.commenters} lidí")
            + "."
        )
    if people:
        parts.append(" ".join(people))
    parts.append(RESPONSIBILITY["cs"])
    return parts


def statement_markdown(use: AiUse, *, language: str) -> list[str]:
    """The statement as Markdown parts (an unnumbered heading, then paragraphs)."""
    return _czech(use) if (language or "").lower().startswith("cs") else _english(use)
