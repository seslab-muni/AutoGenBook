"""Figures in the assembled document: numbers, label words, captions and the
source credit, for the Markdown and the LaTeX output.

Section Markdown places a figure with `![caption](fig:<id>)` and refers to it
with `[fig:<id>]` (`engine.figures.markers`). Here placements get their
number (per chapter in a book, "3.2"; straight through otherwise), the
language's label ("Obrázek 3.2", "Figure 3.2") and the credit line
"Zdroj: [<credit key>]". The credit is an ordinary citation marker, resolved
by the citation step that runs on the same text afterwards, so a figure's
source is cited in whatever style the references use. References become the
number with the short label ("obr. 3.2", "Fig. 3.2").

A rebuilt table (`engine.figures.tables`) is printed as a Markdown table
under its own numbering and labels ("Tabulka 1.1", "tab. 1.1"), with the same
credit; in the LaTeX build pandoc makes it a captioned table.

The images of placed figures are copied to `out/figures/`, where both the
Markdown (`figures/<file>`) and the LaTeX build (graphics path `out/`) find
them.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping, Sequence

from engine.assemble.citeproc import ADJOIN_CLOSE, ADJOIN_OPEN
from engine.figures.alt import attribute_value, strip_markers
from engine.figures.kb import RunFigures
from engine.figures.markers import (
    PLACEMENT_RE,
    REFERENCE_RE,
    clean_caption,
    code_spans,
    drop_lone_references,
    remove_references,
    sub_outside,
    table_markdown,
    tidy_references,
)
from engine.graph.keys import section_number

FIGURES_DIR = "figures"
FIGURE_LABEL = {
    "cs": "Obrázek", "sk": "Obrázok", "de": "Abbildung", "pl": "Rysunek", "fr": "Figure", "es": "Figura",
    "it": "Figura", "pt": "Figura", "nl": "Figuur", "hu": "ábra", "uk": "Рисунок",
}
FIGURE_REF = {
    "cs": "obr.", "sk": "obr.", "de": "Abb.", "pl": "rys.", "fr": "fig.", "es": "fig.", "it": "fig.", "pt": "fig.",
    "nl": "fig.", "hu": "ábra", "uk": "рис.",
}
TABLE_LABEL = {
    "cs": "Tabulka", "sk": "Tabuľka", "de": "Tabelle", "pl": "Tabela", "fr": "Tableau", "es": "Tabla",
    "it": "Tabella", "pt": "Tabela", "nl": "Tabel", "hu": "táblázat", "uk": "Таблиця",
}
TABLE_REF = {
    "cs": "tab.", "sk": "tab.", "de": "Tab.", "pl": "tab.", "fr": "tabl.", "es": "tabla", "it": "tab.", "pt": "tab.",
    "nl": "tab.", "hu": "táblázat", "uk": "табл.",
}
SOURCE_WORD = {
    "cs": "Zdroj:", "sk": "Zdroj:", "de": "Quelle:", "pl": "Źródło:", "fr": "Source :", "es": "Fuente:", "it": "Fonte:",
    "pt": "Fonte:", "nl": "Bron:", "hu": "Forrás:", "uk": "Джерело:",
}
_SENTENCE_START = re.compile(r"(?:^|[.!?]\s+|\n\s*|^\s*[-*+]\s+)$")
# A reference standing in parentheses of its own ("([fig:x])", "(viz [fig:x])" - the short carrier
# of `markers._PAREN_REF_RE`): handed to the citation step, which may join it with a citation.
_OWN_PARENS_RE = re.compile(rf"\((?P<inner>(?:[^()\[\]\n]{{0,12}}[ \t])?\[fig:[A-Za-z0-9_]+\])\)")


def figure_label(language: str) -> str:
    return FIGURE_LABEL.get(language, "Figure")


def figure_ref_label(language: str) -> str:
    return FIGURE_REF.get(language, "Fig.")


def table_label(language: str) -> str:
    return TABLE_LABEL.get(language, "Table")


def table_ref_label(language: str) -> str:
    return TABLE_REF.get(language, "Tab.")


def source_word(language: str) -> str:
    return SOURCE_WORD.get(language, "Source:")


@dataclass
class FigureRenderer:
    """Renders the figure markers of one assembled document. Number with
    `number_sections` first (document order), then `render` each body."""

    run: RunFigures
    language: str
    mode: Literal["markdown", "latex"] = "markdown"
    per_chapter: bool = True
    numbers: dict[str, str] = field(default_factory=dict)  # figure id -> "3.2"
    missing: list[tuple[str, str]] = field(default_factory=list)  # (node key, figure id) placed but unknown
    printed: set[str] = field(default_factory=set)
    # Figure id -> its text alternative (`engine.figures.alt`, `figure_alts.json`); a figure without
    # one is described by its caption, as before.
    alts: Mapping[str, str] = field(default_factory=dict)
    # (node key, figure id) of each picture printed without a text alternative of its own: its
    # caption stands in (`captioned_warning`).
    captioned: list[tuple[str, str]] = field(default_factory=list)

    def number_sections(self, sections: Sequence[tuple[str, int, str]]) -> None:
        """`sections`: (node key, chapter number, body) in document order.
        Rebuilt tables are numbered on their own ("Table 1.1" next to "Figure 1.1")."""
        counts: dict[tuple[int, bool], int] = {}
        for _key, chapter, body in sections:
            for match in PLACEMENT_RE.finditer(body):
                figure_id = match.group("id")
                if figure_id in self.numbers or not self._printable(figure_id):
                    continue
                group = (chapter if self.per_chapter else 0, self._is_table(figure_id))
                counts[group] = counts.get(group, 0) + 1
                self.numbers[figure_id] = f"{chapter}.{counts[group]}" if self.per_chapter else str(counts[group])

    def _is_table(self, figure_id: str) -> bool:
        figure = self.run.get(figure_id)
        return figure is not None and figure.is_table

    def _printable(self, figure_id: str) -> bool:
        """Known, not set aside (a user may exclude a figure after a run placed
        it: resume and export runs then drop it) and with its image at hand."""
        figure = self.run.get(figure_id)
        return figure is not None and not figure.record.excluded and figure.asset_path.is_file()

    def asset_name(self, figure_id: str) -> str:
        figure = self.run.get(figure_id)
        suffix = figure.asset_path.suffix if figure is not None else ".png"
        return f"{figure_id}{suffix}"

    def copy_assets(self, out_dir: Path) -> list[Path]:
        target = out_dir / FIGURES_DIR
        copied: list[Path] = []
        for figure_id in self.numbers:
            figure = self.run.get(figure_id)
            if figure is None or figure.is_table or not figure.asset_path.is_file():
                continue
            target.mkdir(parents=True, exist_ok=True)
            destination = target / self.asset_name(figure_id)
            shutil.copyfile(figure.asset_path, destination)
            copied.append(destination)
        return copied

    def _caption(self, figure_id: str, written: str) -> str:
        figure = self.run.get(figure_id)
        assert figure is not None
        text = clean_caption(written) or clean_caption(figure.record.caption) or figure.record.label
        return text.rstrip(".") + "." if text else ""

    def _credit(self, figure_id: str) -> str:
        figure = self.run.get(figure_id)
        if figure is None or not figure.credit or not figure.record.credit_key:
            return ""
        return f"{source_word(self.language)} [{figure.record.credit_key}]"

    def _size(self, figure_id: str) -> str:
        """LaTeX size: tall pictures by height (45% of the text height),
        the rest by width, small pictures not blown up past 60%."""
        figure = self.run.get(figure_id)
        if figure is None:
            return "{width=80%}"
        width, height = figure.record.width or 1, figure.record.height or 1
        if height / width > 0.9:
            return "{height=45%}"
        return "{width=60%}" if width < 900 else "{width=90%}"

    def render(self, body: str, node_key: str) -> str:
        """The body with its figure markers rendered. A figure is printed once
        in the document (a second placement of it is dropped); references to
        figures that are not printed are removed with their parentheses. A
        reference in parentheses of its own comes out between
        `citeproc.ADJOIN_OPEN`/`ADJOIN_CLOSE` instead: whoever prints the text
        runs the citation step and then `citeproc.close_adjoined` over it (as
        `assemble_document` does)."""

        def placement(match: re.Match[str]) -> str:
            figure_id = match.group("id")
            if figure_id not in self.numbers:
                self.missing.append((node_key, figure_id))
                return ""
            if figure_id in self.printed:
                return ""
            self.printed.add(figure_id)
            is_table = self._is_table(figure_id)
            label = f"{(table_label if is_table else figure_label)(self.language)} {self.numbers[figure_id]}"
            caption = self._caption(figure_id, match.group("caption"))
            title = f"{label}: {caption}" if caption else label
            credit = self._credit(figure_id)
            if is_table:
                figure = self.run.get(figure_id)
                assert figure is not None
                cells = table_markdown(figure.record.table)
                # A block of its own even where a hand edit put the marker inside a sentence: the
                # table's last row would otherwise run on into the sentence's rest.
                if self.mode == "latex":  # pandoc's table caption: a numbered LaTeX/DOCX table
                    return f"\n\n{cells}\n\nTable: {title}{' ' + credit if credit else ''}\n\n"
                return f"\n\n*{title}*" + (f" {credit}" if credit else "") + f"\n\n{cells}\n\n"
            path = f"{FIGURES_DIR}/{self.asset_name(figure_id)}"
            alt = strip_markers(str(self.alts.get(figure_id) or ""))
            if not alt:
                self.captioned.append((node_key, figure_id))
            if self.mode == "latex":
                # The caption is the figure's caption; `alt` its text alternative (Word: the picture's
                # description; LaTeX: `\includegraphics[alt=...]`, which only a tagged PDF passes on).
                size = self._size(figure_id)
                attrs = f'{size[:-1]} alt="{attribute_value(alt)}"}}' if alt else size
                return f"![{title}{' ' + credit if credit else ''}]({path}){attrs}"
            line = f"*{title}*" + (f" {credit}" if credit else "")
            shown = _alt_text(alt) if alt else _alt((caption or label).rstrip("."))
            return f"![{shown}]({path})\n\n{line}"

        def reference(match: re.Match[str]) -> str:
            figure_id = match.group("id")
            number = self.numbers.get(figure_id)
            if number is None:
                return ""
            short = (table_ref_label if self._is_table(figure_id) else figure_ref_label)(self.language)
            before = match.string[: match.start()]
            if _SENTENCE_START.search(before):
                short = short[:1].upper() + short[1:]
            return f"{short} {number}"

        # Hand edits and texts written before the draft tidied them: no reference stands as a
        # paragraph of its own, a bare one closing a clause goes into parentheses, repeats go.
        body = tidy_references(drop_lone_references(body))
        text = PLACEMENT_RE.sub(placement, body)
        text, _gone = remove_references(text, set(self.numbers))
        # A reference in parentheses of its own goes to the citation step without them
        # (`citeproc.ADJOIN_OPEN`): next to a parenthetical citation the two print as one parenthesis.
        text = sub_outside(_OWN_PARENS_RE, lambda m: f"{ADJOIN_OPEN}{m.group('inner')}{ADJOIN_CLOSE}", text, code_spans(text))
        text = sub_outside(REFERENCE_RE, reference, text, code_spans(text))
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def _alt(text: str) -> str:
    return text.replace("[", "(").replace("]", ")")


def _alt_text(text: str) -> str:
    """A person's (or a draft's) text alternative inside `![…]`: brackets and backslashes as
    references, so `[0, 1]` stays an interval and a closing `\\` does not escape the bracket."""
    return text.replace("\\", "&#92;").replace("[", "&#91;").replace("]", "&#93;")


def chapter_numbers(top_level: Sequence[str]) -> dict[str, int]:
    """Top-level node key -> chapter number (1-based, document order)."""
    return {key: i for i, key in enumerate(top_level, start=1)}


# More sections than this: the first ones and "and N more" (a run's warning stays one line).
MAX_NAMED_SECTIONS = 20


def captioned_warning(captioned: Sequence[tuple[str, str]]) -> str:
    """The export's warning about the pictures printed with their caption as the alternative text
    (no confirmed text alternative: `engine.figures.alt.printed_alts`), naming their sections by
    number as the outline shows them, in document order. "" when there is none."""
    if not captioned:
        return ""
    sections = list(dict.fromkeys(section_number(key) for key, _ in captioned))
    named = sections if len(sections) <= MAX_NAMED_SECTIONS else sections[: MAX_NAMED_SECTIONS - 1]
    rest = len(sections) - len(named)
    words = [*named, f"{rest} more"] if rest else named
    listed = words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"
    figures = len({figure_id for _, figure_id in captioned})
    one = figures == 1
    return (
        f"Alt text not confirmed in {'section' if len(sections) == 1 else 'sections'} {listed} "
        f"({figures} {'figure' if one else 'figures'}): exported with "
        f"{'its caption' if one else 'their captions'} as the alternative text."
    )
