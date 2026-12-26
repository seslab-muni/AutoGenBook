"""A5: write from quotes, a prototype behind `write_from_quotes` (off by default). The engine keeps a
selected quote only where it stands verbatim in what its key names, and the writer is then shown
only the kept quotes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from fake_llm import FakeLLM
from helpers import api_argv, api_run, engine_env, make_work_dir, run_cli

from engine.agents.models import SelectedQuote
from engine.pipeline.quotes import check_quotes, format_quotes, normalize
from engine.pipeline.support import Excerpts
from engine.retrieval.types import Chunk

P1 = "Mauchly and Eckert designed the machine for the army. Work began under the code name Project PX."
P2 = "Assembly of the computer began in June 1944. It filled a large room."
PAGE_KEY = "kb_s_eniac_ab12cd34_page_2"


def _chunk(text: str, page: int, breaks=()) -> Chunk:
    return Chunk(source_path="/kb/s/eniac.pdf", rel_path="s/eniac.pdf", source_id="s_eniac_ab12cd34", loc=f"page {page}, chunk 1",
                 rid="r", cite_key=f"kb_s_eniac_ab12cd34_page_{page}_1", text=text, heading_path=[], page=page, slide=None,
                 section=0, position=0, doc=0, page_breaks=tuple(breaks))


def _excerpts(chunks: list[Chunk], context: str = "") -> Excerpts:
    return Excerpts(context, SimpleNamespace(chunks=chunks))


def test_only_a_verbatim_quote_of_what_its_key_names_is_kept() -> None:
    glued = _chunk(f"{P1} {P2}", 1, breaks=[(len(P1) + 1, 2)])
    excerpts = _excerpts([glued])
    quotes = [
        SelectedQuote(key=glued.cite_key, quote="Mauchly and Eckert designed\nthe machine for the army.", point="who"),
        SelectedQuote(key=PAGE_KEY, quote="Assembly of the computer began in June 1944.", point="when"),
        # The first page's sentence cited by the second page: not on that page.
        SelectedQuote(key=PAGE_KEY, quote="Mauchly and Eckert designed the machine for the army."),
        SelectedQuote(key=glued.cite_key, quote="Mauchly and Eckert designed the machine for the navy."),
        SelectedQuote(key="kb_nowhere_00000000_page_1_1", quote="Mauchly and Eckert designed the machine for the army."),
        SelectedQuote(key=glued.cite_key, quote="the army."),
        SelectedQuote(key=f"[{glued.cite_key}]", quote="“Mauchly and Eckert designed the machine for the army.”"),
    ]
    checked = check_quotes(quotes, excerpts)
    assert [(q.key, q.point) for q in checked.kept] == [(glued.cite_key, "who"), (PAGE_KEY, "when")]
    assert [why for _q, why in checked.dropped] == ["not verbatim", "not verbatim", "unknown key", "too short", "duplicate"]
    rendered = format_quotes(checked.kept)
    assert rendered.startswith(f"Q1 [{glued.cite_key}] (for: who)\n<<<\n") and f"Q2 [{PAGE_KEY}]" in rendered
    assert format_quotes([]) == "(none)"
    assert normalize("ﬁrst – “x”­") == normalize('first - "x"')
    assert normalize("a\u2010b\u2011c\u2012d\u2014e\u2015f\u2212g") == "a-b-c-d-e-f-g"


def test_dashes_are_folded_and_a_fragment_of_a_word_is_no_quote() -> None:
    chunk = _chunk("The state\u2011of\u2011the\u2011art model was trained in 2025 on many tokens of text.", 1)
    excerpts = _excerpts([chunk])
    quotes = [
        SelectedQuote(key=chunk.cite_key, quote="The state-of-the-art model was trained in 2025"),
        SelectedQuote(key=chunk.cite_key, quote="odel was trained in 2025 on many tok"),
        *[SelectedQuote(key=chunk.cite_key, quote=f"The state-of-the-art model {n}") for n in range(30)],
    ]
    checked = check_quotes(quotes, excerpts)
    assert [q.quote for q in checked.kept] == ["The state-of-the-art model was trained in 2025"]
    whys = [why for _q, why in checked.dropped]
    assert whys[0] == "not verbatim" and whys.count("over limit") == len(quotes) - 24
    # A fragment first, the whole words later: the later occurrence counts.
    later = _chunk("The remodel was trained in May, and the model was trained in 2025 at last.", 1)
    assert check_quotes([SelectedQuote(key=later.cite_key, quote="model was trained in 2025")], _excerpts([later])).kept


def test_a_quote_from_the_excerpt_the_selector_was_shown_is_kept() -> None:
    context = (
        '[r1] kind=web source="Report" loc="p. 4" score=0.90 cite_key="web_report_1"\n'
        "The survey covered 1,200 teachers in 2025. Most used it weekly."
    )
    checked = check_quotes([SelectedQuote(key="web_report_1", quote="The survey covered 1,200 teachers in 2025.")], _excerpts([], context))
    assert len(checked.kept) == 1 and not checked.dropped


def test_a_run_writes_from_the_kept_quotes_only_when_the_setting_is_on(tmp_path: Path) -> None:
    # Off by default: no quote selection, the writer is shown the excerpts.
    plain = FakeLLM()
    assert api_run(make_work_dir(tmp_path, name="plain"), plain, outline="generate").exit_code == 0
    assert not plain.chat_calls("QuoteSelection")
    assert all("Retrieved excerpts" in c.user for c in plain.chat_calls("SectionDraft"))

    fake = FakeLLM()
    work = make_work_dir(tmp_path)
    argv, env = api_argv(work, outline="generate")
    run = run_cli(argv[2:], fake=fake, env={**env, **engine_env(work.parent), "AUTOGENBOOK_WRITE_FROM_QUOTES": "1"})
    assert run.exit_code == 0, run.text
    drafts = fake.chat_calls("SectionDraft")
    assert fake.chat_calls("QuoteSelection") and drafts
    # The writer sees the quotes, not the excerpts; the quote no excerpt has never reaches it.
    assert all("Quotes (your evidence" in c.user and "cite_key=" not in c.user for c in drafts)
    assert not any("no excerpt of this section contains" in c.user for c in drafts)
    saved = sorted((run.out_dir / ".kb_cache" / "engine" / "quotes").glob("*.json"))
    assert saved
    data = json.loads(saved[0].read_text(encoding="utf-8"))
    assert data["kept"] and [d["why"] for d in data["dropped"]] == ["not verbatim"]
    # Its citations point at the quotes' keys, and the run's citation check judges them as any draft.
    section = (run.out_dir / "sections" / f"{saved[0].stem}.md").read_text(encoding="utf-8")
    assert any(f"[{q['key']}]" in section for q in data["kept"])


def test_a_paper_is_never_written_from_quotes(tmp_path: Path) -> None:
    from test_contract_paper import paper_run

    fake = FakeLLM()
    run = paper_run(make_work_dir(tmp_path, bench="en_paper"), fake, "--no-tex", "--no-pdf", AUTOGENBOOK_WRITE_FROM_QUOTES="1")
    assert run.exit_code == 0, run.text
    assert not fake.chat_calls("QuoteSelection")
