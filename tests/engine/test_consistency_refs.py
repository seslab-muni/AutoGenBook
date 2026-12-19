"""Consistency findings name sections by title, never by node key (pre-prod check, #234)."""

from __future__ import annotations

import pytest

from engine.pipeline.book import BookRun

TITLES = {"1": "Chapter", "1-1": "Basics", "1-2": "Value", "2-3": "Methods", "3-2-1": "Origami", "3-2-2": "Iterace"}


class _Graph:
    nodes = {key: {} for key in TITLES}

    def title(self, key: str) -> str:
        return TITLES[key]


class _Run:
    graph = _Graph()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Sections 1-1 and 1-2 both introduce it.", 'Sections "Basics" and "Value" both introduce it.'),
        ("see [3-2-1] and [3-2-2]", 'see "Origami" and "Iterace"'),
        ("In 3-2-1 the term differs.", 'In "Origami" the term differs.'),
        ("Section 2–3 uses another term.", 'Section "Methods" uses another term.'),
        ("viz sekce 3.2.1 a 3–2–2", 'viz sekce "Origami" a "Iterace"'),
        # Ranges and decimals that only look like keys stay as they are.
        ("Add 1-2 sentences of context.", "Add 1-2 sentences of context."),
        ("Use 2-3 examples.", "Use 2-3 examples."),
        ("It costs 1.5 pages.", "It costs 1.5 pages."),
        ("Python 3.2.1 is old.", "Python 3.2.1 is old."),
        ("Section 9-9 does not exist.", "Section 9-9 does not exist."),
    ],
)
def test_keys_become_titles_only_where_they_are_references(text: str, expected: str) -> None:
    assert BookRun._section_titles_for_keys(_Run())(text) == expected  # type: ignore[arg-type]
