"""Deterministic typography (`engine.polish.typography`), protected spans
(`engine.polish.protect`) and citation-marker repair (`engine.pipeline.text`)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from engine.assemble.citations import CitationIndex, cited_keys
from engine.pipeline.text import repair_citation_markers
from engine.polish.protect import MaskError, TokenStyle, mask, protected_spans, unmask
from engine.polish.typography import findings, normalize

FIXTURES = Path(__file__).parent / "fixtures" / "polish"
SAMPLES = sorted(FIXTURES.glob("*.md"))


def _protected(text: str) -> list[str]:
    return [text[s.start : s.end] for s in protected_spans(text)]


def _kept_in_order(spans: list[str], text: str) -> bool:
    """Every span occurs in `text`, in order (a pass may create new
    protected-looking text, e.g. a separator line, but never alter an old one)."""
    pos = 0
    for span in spans:
        found = text.find(span, pos)
        if found < 0:
            return False
        pos = found + len(span)
    return True


# ------------------------------------------------------------------ rules
@pytest.mark.parametrize(
    ("language", "text", "expected"),
    [
        ("cs", "round‑robin a pak", "round-robin a pak"),
        ("cs", "zero​width­soft", "zerowidthsoft"),
        ("cs", 'říká "výsledek" a dál', "říká „výsledek“ a dál"),
        ("cs", "říká “výsledek” a dál", "říká „výsledek“ a dál"),
        ("en", 'it says "result" and', "it says “result” and"),
        ("de", 'sagt "Ergebnis" und', "sagt „Ergebnis“ und"),
        ("fr", 'dit "résultat" et', 'dit "résultat" et'),  # no rule for French quotes
        ("en", "fast - and cheap", "fast – and cheap"),
        ("en", "in 1939-1945, pp. 10-20", "in 1939–1945, pp. 10–20"),
        ("en", "on 2024-05-01, ISO 9001-2015, 20-10", "on 2024-05-01, ISO 9001-2015, 20-10"),
        ("en", "wait... and.... no", "wait… and.... no"),
        ("en", "two  spaces", "two spaces"),
        ("cs", "k kořenům, k globálnímu, s sebou, z standardní, v Vídni, v fázi", "ke kořenům, ke globálnímu, se sebou, ze standardní, ve Vídni, ve fázi"),
        ("cs", "K Grónsku a S sebou, V VŠB", "Ke Grónsku a Se sebou, Ve VŠB"),
        ("cs", "x, y a z zůstávají; A, B a S spojuje; délka v v metrech", "x, y a z zůstávají; A, B a S spojuje; délka v v metrech"),
        ("sk", "k kameňu, s sestrou", "k kameňu, s sestrou"),  # Slovak vocalises differently
        ("en", 'Nested "outer "inner" outer".', 'Nested "outer “inner” outer".'),
        ("en", 'escaped \\"quote\\" stays', 'escaped \\"quote\\" stays'),
        ("en", "555-1234, 10-20@x, ČSN 01-6910, pp. 98-102", "555-1234, 10-20@x, ČSN 01-6910, pp. 98–102"),
        ("cs", "k domu, s chybou, z Brna, v Praze", "k domu, s chybou, z Brna, v Praze"),
        ("cs", "trvá 10 s sekundou", "trvá 10 s sekundou"),  # `s` is a unit after a number
        ("en", "k kořenům", "k kořenům"),  # vocalisation is Czech/Slovak only
    ],
)
def test_rules(language: str, text: str, expected: str) -> None:
    assert normalize(text, language) == expected


@pytest.mark.parametrize(
    "text",
    [
        "- item one\n- item two  \nnext line\n\n**Lead-in.** Text.",
        "> - first point\n> - second point",
        "- - -",
        "- - nested item",
        "1. - nested item",
    ],
)
def test_markdown_structure_stays(text: str) -> None:
    assert normalize(text, "en") == text


# --------------------------------------------------------- protected spans
PROTECTED_CASES = [
    "`a - b \"x\" k kořenům`",
    "```\nv k s z  \"q\" 1-2 ...\n```",
    "$a - b$",
    "$$\nx = 1-2 ...\n$$",
    "\\(a - b\\)",
    "[kb_report_ab12cd34_page_3_1]",
    "[web_ab12cd34]",
    "![Diagram \"a - b\"](fig:fig_1)",
    "![Schéma [kb_os_ab12cd34_page_3] \"a - b\" 1-2](fig:os_sched_2)",
    "[fig:fig_2]",
    "viz[fig:a-b]",
    "[the \"link\" - text](https://example.org/a-b)",
    "https://example.org/x--y/z",
    "<!-- \"note\" - k kořenům -->",
    "## Heading \"x\" - y",
    "| a - b | \"c\" |",
    "``a ` 1-2 \"q\"``",
    "    indented  code - \"x\" 1-2",
    "\\begin{equation}\na - b = 1-2 ...\n\\end{equation}",
    "Setext  heading - \"x\"\n=====",
    "  Right     Left - x\n-------     ------\n     12     1-2",
]


@pytest.mark.parametrize("span", PROTECTED_CASES)
@pytest.mark.parametrize("language", ["cs", "en"])
def test_protected_spans_are_untouched(span: str, language: str) -> None:
    text = f'Before "quoted" - text\n\n{span}\n\nafter k kořenům... 10-20'
    out = normalize(text, language)
    assert span in out
    assert _protected(out) == _protected(text)


def test_mask_round_trip_and_tamper_detection() -> None:
    text = "See $x$ and [kb_a_ab12cd34_page_1_0] and `code`."
    for style in TokenStyle:
        masked = mask(text, style=style)
        assert len(masked.spans) == 3
        assert unmask(masked, masked.text) == text
        with pytest.raises(MaskError):
            unmask(masked, masked.text.replace(masked.token(1), ""))
        with pytest.raises(MaskError):
            unmask(masked, masked.text.replace(masked.token(0), masked.token(0) * 2))
    with pytest.raises(MaskError):
        mask("a ⟦0⟧ b", style=TokenStyle.BRACKET)


def test_text_that_cannot_be_masked_is_returned_unchanged() -> None:
    text = 'has a private-use char  and "quotes"'
    assert normalize(text, "en") == text


# ------------------------------------------------------- property checks
FRAGMENTS = [
    "slovo", "k", "s", "z", "v", "kořenům", "sebou", "Vídni", "10", "s", "1939-1945", "-", "...", "....",
    '"citace"', "“curly”", "‑", " ", "  ", "a", "x", "$a - b$", "`k k`", "[kb_s_ab12cd34_page_2_1]",
    "![c](fig:f_1)", "[fig:f_2]", "https://e.org/a-b", "\n\n", "\n- ", "**Lead.**", "(", ")", ",", ".", "2024-05-01",
]


def _random_text(rng: random.Random) -> str:
    return "".join(rng.choice(FRAGMENTS) + rng.choice(["", " ", " ", "\n"]) for _ in range(rng.randint(5, 60)))


@pytest.mark.parametrize("seed", range(300))
@pytest.mark.parametrize("language", ["cs", "en"])
def test_normalize_is_idempotent_and_keeps_protected_spans(seed: int, language: str) -> None:
    text = _random_text(random.Random(seed))
    once = normalize(text, language)
    assert normalize(once, language) == once
    assert _kept_in_order(_protected(text), once)
    assert not findings(once, language)


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda p: p.stem)
def test_real_sections(sample: Path) -> None:
    text = sample.read_text(encoding="utf-8")
    language = sample.stem.split("_")[0]
    out = normalize(text, language)
    assert normalize(out, language) == out
    assert _protected(out) == _protected(text)
    assert cited_keys(out) == cited_keys(text)
    assert "‑" not in out and " " not in out
    assert findings(text, language)  # the writer's raw text has something to fix


def test_findings_count_per_rule() -> None:
    counts = findings('k kořenům "x" a‑b 1-2 ...', "cs")
    assert counts == {"vocalisation": 1, "quotes": 1, "char": 1, "range": 1, "ellipsis": 1}


# ------------------------------------------------ citation-marker repair
KNOWN = CitationIndex.from_kb_sources(
    {"chunks": [{"cite_key": k, "rid": f"RID:kb:x_ab12cd34:chunk:{i}"} for i, k in enumerate(["kb_a_ab12cd34_1", "kb_b_ab12cd34_2"])]}
)
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("dominantními[**kb_os_ab12cd34_page_210_0**]. Pokud", "dominantními [kb_os_ab12cd34_page_210_0]. Pokud"),
        ("text [*kb_a_ab12cd34_1*] end", "text [kb_a_ab12cd34_1] end"),
        ("text [`kb_a_ab12cd34_1`] end", "text [kb_a_ab12cd34_1] end"),
        ("text **[kb_a_ab12cd34_1]** end", "text [kb_a_ab12cd34_1] end"),
        ("word[kb_a_ab12cd34_1] end", "word [kb_a_ab12cd34_1] end"),
        ("(**[web_ab12cd34]**)", "([web_ab12cd34])"),
        ("array a[i] and **[note]** and [**Bold**]", "array a[i] and **[note]** and [**Bold**]"),
        ("`word[kb_a_ab12cd34_1]` stays code", "`word[kb_a_ab12cd34_1]` stays code"),
        ("already [kb_a_ab12cd34_1] fine", "already [kb_a_ab12cd34_1] fine"),
    ],
)
def test_repair_citation_markers(text: str, expected: str) -> None:
    assert repair_citation_markers(text, KNOWN) == expected


def test_glued_bracket_needs_a_known_key() -> None:
    # `data[ref_count]` has a key prefix but no such key: code-like prose, left alone
    # (a "marker" there would later be stripped as an unknown citation, deleting text).
    assert repair_citation_markers("data[ref_count] and x[kb_unknown_ab12cd34_9]", KNOWN) == "data[ref_count] and x[kb_unknown_ab12cd34_9]"


def test_repaired_markers_are_citations() -> None:
    lost = "as shown[**kb_a_ab12cd34_1**] and word[kb_b_ab12cd34_2]."
    assert cited_keys(lost) == []
    assert cited_keys(repair_citation_markers(lost, KNOWN)) == ["kb_a_ab12cd34_1", "kb_b_ab12cd34_2"]


def test_repair_reads_source_level_markers() -> None:
    index = CitationIndex.from_kb_sources({"sources": {"os_ab12cd34": {"source_path": "os.pdf", "pages": 300}}, "chunks": []})
    text = "dominantními[**kb_os_ab12cd34_page_210**]. a word[kb_os_ab12cd34_page_5]"
    assert cited_keys(repair_citation_markers(text, index), index) == ["kb_os_ab12cd34_page_210", "kb_os_ab12cd34_page_5"]
