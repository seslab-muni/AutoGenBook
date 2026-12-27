"""Chapter digests (summary and key terms) and the glossary: drafted from the
chapter's own text, every item resting on a passage of it, and rendered in
every export."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from engine.assemble.ai_statement import AiUse, statement_markdown
from engine.assemble.glossary import build_glossary, chapter_digest_markdown, glossary_markdown
from engine.assemble.markdown import AssembledDocument, heading_slug, markdown_for_humans
from engine.assemble.citations import Numbering, CitationIndex
from engine.config import LLMSettings
from engine.digest import Chapter, Section, basis_hash, defined_terms, draft_digest, load_digests, occurs_in, plain_text
from engine.events import MemorySink
from engine.llm.client import LLMClient
from engine.llm.usage import UsageLedger
from fake_llm import FakeLLM
from helpers import api_run, make_work_dir, requires_pandoc
from responders import DIGEST_INVENTED_TERM, UNSUPPORTED_MARK

BODY_1 = (
    "Service-dominant logic treats service as the basis of all exchange [kb_vargo_ab12_page_3_1]. "
    "Operant resources act on other resources.\n\n"
    "Value co-creation means that value emerges when a beneficiary integrates resources."
)
BODY_2 = "A service system is a configuration of people, technology and shared information. It creates value with others."


def _client(fake: FakeLLM) -> LLMClient:
    settings = LLMSettings(base_url="http://fake.local/v1", api_key="k", model="main", mini_model="mini")
    return LLMClient(settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=2, transport=fake.transport())


def _chapter() -> Chapter:
    return Chapter("1", "Foundations", (Section("1-1", "Logic", BODY_1), Section("1-2", "Systems", BODY_2)))


def _draft(fake: FakeLLM, **kwargs):
    async def go():
        llm = _client(fake)
        try:
            return await draft_digest(llm, _chapter(), language_name="English", book_title="Service Science", **kwargs)
        finally:
            await llm.aclose()

    return asyncio.run(go())


def test_every_item_rests_on_a_quote_from_its_section_and_the_judge() -> None:
    def answer(call):
        return {
            "summary": [
                {"text": "Service is the basis of exchange.", "section": "1-1",
                 "quote": "Service-dominant logic treats service as the basis of all exchange."},
                {"text": "Value appears through integration.", "section": "1-2",  # the quote is in 1-1, not 1-2
                 "quote": "value emerges when a beneficiary integrates resources"},
                {"text": f"Firms {UNSUPPORTED_MARK} create value alone.", "section": "1-1",
                 "quote": "Operant resources act on other resources."},
            ],
            "terms": [
                {"term": "value co-creation", "definition": "Value emerges when a beneficiary integrates resources.",
                 "section": "1-1", "quote": "Value co-creation means that value emerges when a beneficiary integrates resources."},
                {"term": "Value co-creation", "definition": "The same again.", "section": "1-1", "quote": "Value co-creation means"},
                {"term": "service system", "definition": "A configuration of people, technology and information.",
                 "section": "1-2", "quote": "A service system is a configuration of people, technology and shared information."},
                {"term": "resource liquefaction", "definition": "Separating information from its carrier.",
                 "section": "1-2", "quote": "It creates value with others."},
                {"term": "goods logic", "definition": "Invented.", "section": "9-9", "quote": "anything"},
            ],
        }

    fake = FakeLLM(overrides={"ChapterDigest": answer})
    outcome = _draft(fake, candidates=["value co-creation"], defined={"operant resource": "A resource that acts."})
    assert [s["text"] for s in outcome.summary] == ["Service is the basis of exchange."]
    assert [(t["term"], t["section"], t["support"]) for t in outcome.terms] == [
        ("value co-creation", "1-1", "supported"), ("service system", "1-2", "supported"),
    ]
    reasons = {(d["kind"], d.get("term") or d.get("text")): d["reason"] for d in outcome.dropped}
    assert reasons[("summary", "Value appears through integration.")] == "quote_not_found"
    assert reasons[("summary", f"Firms {UNSUPPORTED_MARK} create value alone.")] == "unsupported"
    assert reasons[("terms", "Value co-creation")] == "duplicate"
    assert reasons[("terms", "resource liquefaction")] == "term_not_in_section"
    assert reasons[("terms", "goods logic")] == "unknown_section"
    assert outcome.stats["summary"] == {"drafted": 3, "kept": 1, "quote_not_found": 1, "unsupported": 1}
    assert outcome.stats["terms"]["kept"] == 2 and outcome.stats["terms"]["drafted"] == 5
    [call] = fake.chat_calls("ChapterDigest")
    assert "kb_vargo" not in call.user  # the chapter is shown without citation markers
    assert "- value co-creation" in call.user and "- operant resource: A resource that acts." in call.user
    [judge] = fake.chat_calls("CitationSupport")
    assert "service system: A configuration of people" in judge.prompt  # a term is judged with its definition
    assert "Service-dominant logic treats service" in judge.prompt  # against the paragraph around its quote


def test_a_pair_the_judge_skips_is_dropped_and_the_check_can_be_off() -> None:
    fake = FakeLLM(overrides={"CitationSupport": lambda call: {"verdicts": []}})
    outcome = _draft(fake)
    assert not outcome.summary and not outcome.terms
    assert {d["reason"] for d in outcome.dropped} >= {"no_verdict"}
    unchecked = _draft(FakeLLM(), judge=False)
    assert unchecked.summary and all(s["support"] == "unchecked" for s in unchecked.summary)
    assert all(t["term"] != DIGEST_INVENTED_TERM for t in unchecked.terms)  # its quote is in no section


def test_helpers() -> None:
    assert occurs_in("služba", "Každá služba je ...") and occurs_in("služba", "se službou")
    for term, text in (("cena", "Ceny rostou a ceně se"), ("síť", "sítě"), ("daň", "daně"), ("dům", "domu"),
                       ("účet", "účtu"), ("role", "rolí"), ("otec", "otce")):
        assert occurs_in(term, text), (term, text)
    assert occurs_in("service system", "Service systems combine people") and not occurs_in("market", "Service systems")
    assert plain_text("A claim [kb_a_b12_page_3_1]. More.\n\n![Fig](fig:abc)\n") == "A claim. More."
    assert basis_hash(["a\r\n", "b"]) == basis_hash(["a", " b "]) != basis_hash(["b", "a"])
    chapters = {
        "1": {"terms": [{"term": "Service", "definition": "Applied competences."}]},
        "2": {"terms": [{"term": "service", "definition": "Applied competences"}, {"term": "value", "definition": "x"}]},
        "3": {"terms": [{"term": "SERVICE ", "definition": "Something else."}]},
    }
    assert defined_terms(chapters, besides="2") == {"Service": "Applied competences."}
    assert defined_terms(chapters, besides="2", order=["3", "1"]) == {"SERVICE": "Something else."}


def test_the_glossary_sorts_czech_and_shows_conflicts() -> None:
    chapters = [
        ("1", [{"term": "chování", "definition": "Jak se systém projevuje.", "section": "1-1"},
               {"term": "hodnota", "definition": "Užitek pro příjemce.", "section": "1-2"}]),
        ("2", [{"term": "Hodnota", "definition": "Cena na trhu.", "section": "2-1"},
               {"term": "cena", "definition": "Částka.", "section": "2-1"},
               {"term": "čas", "definition": "Doba.", "section": "2-2"},
               {"term": "hodnota", "definition": "užitek pro příjemce", "section": "2-2"}]),
    ]
    entries = build_glossary(chapters, language="cs")
    assert [e.term for e in entries] == ["cena", "čas", "hodnota", "chování"]  # ch after h, č after c
    hodnota = entries[2]
    assert hodnota.conflict and [s.sections for s in hodnota.senses] == [["1-2", "2-2"], ["2-1"]]
    assert [e.term for e in build_glossary(chapters, language="en")] == ["čas", "cena", "chování", "hodnota"]
    parts = glossary_markdown(entries, language="cs", level=2, link=lambda key: f"[S{key}](#sec-{key})")
    assert parts[0] == "## Slovník pojmů {.unnumbered}"
    assert parts[3] == ("**hodnota**: 1. Užitek pro příjemce. (viz [S1-2](#sec-1-2), [S2-2](#sec-2-2)) "
                        "2. Cena na trhu. (viz [S2-1](#sec-2-1))")
    closing = chapter_digest_markdown(
        {"summary": [{"text": "Jedna věta"}], "terms": [{"term": "čas", "definition": "Doba", "section": "2-2"}]},
        language="cs", level=3, link=lambda key: None,
    )
    assert closing == ["### Shrnutí {.unnumbered .unlisted}", "Jedna věta.", "### Klíčové pojmy {.unnumbered .unlisted}", "- **čas**: Doba."]


def test_markdown_for_humans_links_to_the_viewer_anchor() -> None:
    body = (
        "## The Mill {#sec_1_1}\n\nText.\n\n### Summary {.unnumbered .unlisted}\n\nShort.\n\n"
        "- **mill**: The arithmetic unit. (see [The Mill](#sec_1_1))\n\n"
        "## Author's own {#mine}\n\n```\n# not a heading {.unnumbered}\n```\n"
    )
    doc = AssembledDocument("Book", "", "en", body, Numbering(CitationIndex()))
    text = markdown_for_humans(doc)
    assert "## The Mill\n" in text and "### Summary\n" in text and "](#the-mill)" in text
    assert "## Author's own {#mine}" in text and "# not a heading {.unnumbered}" in text  # only the assembly's own attributes go
    assert heading_slug("Value: co-creation!", {}) == "value-co-creation"


@pytest.mark.parametrize("language", ["en", "cs"])
def test_the_statement_counts_digests(language: str) -> None:
    def text(**facts) -> str:
        return " ".join(statement_markdown(AiUse.from_json({"sections": 4, "drafted": 4, **facts}), language=language))

    assert "key terms" not in text() and "klíčové" not in text()
    some = text(digests=3, digests_edited=1)
    one = text(digests=1, digests_edited=1)
    if language == "en":
        assert "The system drafted the summary and key terms of 3 chapters; people edited 1 of them." in some
        assert "The glossary is compiled from these key terms." in some
        assert "of 1 chapter; people then edited them." in one
    else:
        assert "Systém navrhl shrnutí a klíčové pojmy 3 kapitol; lidé je u 1 z nich upravili." in some
        assert "Slovník pojmů je sestaven z těchto klíčových pojmů." in some
        assert "1 kapitoly; lidé je poté upravili." in one
    assert AiUse.from_json({"digests": 2}).ai_used


def test_a_run_with_digests_closes_chapters_and_the_book(tmp_path: Path) -> None:
    fake = FakeLLM()
    run = api_run(make_work_dir(tmp_path), fake, outline="generate", extra=["--digests"])
    assert run.exit_code == 0, run.text
    digests = load_digests(run.out_dir)
    graph = run.graph()
    chapters = [child for parent, child in graph["edges"] if parent == "book"]
    assert sorted(digests) == sorted(chapters) and len(chapters) >= 2
    for key, entry in digests.items():
        assert entry["summary"] and entry["terms"] and entry["basis"]
        assert all(t["term"] != DIGEST_INVENTED_TERM for t in entry["terms"])
        assert any(d["reason"] == "quote_not_found" for d in entry["dropped"])
        assert all(t["section"] == key or t["section"].startswith(f"{key}-") for t in entry["terms"])
    # One chapter after the other: a later chapter is told the earlier ones' definitions.
    calls = fake.chat_calls("ChapterDigest")
    assert len(calls) == len(chapters) and "(none)" in calls[0].user.split("Terms other chapters already define:")[1][:20]
    first_term = digests[chapters[0]]["terms"][0]["term"]
    assert f"- {first_term}: " in calls[1].user
    meta = run.run_meta()
    assert set(meta["stats"]["digests"]) == set(chapters)
    assert meta["usage"]["by_label"]["book.digest"]["requests"] == len(chapters)
    md = next(run.out_dir.glob("*.md")).read_text(encoding="utf-8")
    assert md.count("### Summary") == len(chapters) and md.count("### Key terms") == len(chapters)
    glossary_at, references_at = md.index("## Glossary"), md.find("## References")
    assert references_at == -1 or glossary_at < references_at
    assert "{#sec-" not in md and "(see [" in md
    # An export without --digests leaves them out; with it, the authors' digests.json is what prints.
    entry = digests[chapters[0]]
    entry["summary"] = [{"text": "The author's own summary."}]
    (run.out_dir / "digests.json").write_text(json.dumps({"chapters": {chapters[0]: entry}}), encoding="utf-8")
    plain = api_run(run.out_dir.parent, FakeLLM(), outline="generate", resume=True)
    assert plain.exit_code == 0 and "## Glossary" not in next(run.out_dir.glob("*.md")).read_text(encoding="utf-8")
    again = FakeLLM()
    export = api_run(run.out_dir.parent, again, outline="generate", resume=True, extra=["--digests"])
    assert export.exit_code == 0, export.text
    md = next(run.out_dir.glob("*.md")).read_text(encoding="utf-8")
    assert "The author's own summary." in md and md.count("### Summary") == 1
    assert not again.chat_calls("ChapterDigest")  # an export drafts nothing


def test_draft_digests_summarises_chapters_as_they_stand(tmp_path: Path) -> None:
    run = api_run(make_work_dir(tmp_path), FakeLLM(), outline="generate")
    assert run.exit_code == 0 and not (run.out_dir / "digests.json").exists()
    chapters = [child for parent, child in run.graph()["edges"] if parent == "book"]
    fake = FakeLLM()
    drafted = api_run(run.out_dir.parent, fake, outline="generate", resume=True,
                      extra=["--draft-digests", "--digest-keys", chapters[1]])
    assert drafted.exit_code == 0, drafted.text
    assert sorted(load_digests(run.out_dir)) == [chapters[1]]
    assert len(fake.chat_calls("ChapterDigest")) == 1 and not fake.chat_calls("SectionDraft")
    assert drafted.run_meta()["run_kind"] == "digest"


@requires_pandoc
def test_latex_and_word_keep_the_pointers_as_links(tmp_path: Path) -> None:
    import zipfile

    run = api_run(make_work_dir(tmp_path), FakeLLM(), outline="generate", extra=["--digests"])
    assert run.exit_code == 0, run.text
    export = api_run(run.out_dir.parent, FakeLLM(), outline="generate", resume=True, output_format="latex", extra=["--digests", "--export-docx"])
    assert export.exit_code == 0, export.text
    tex = next(run.out_dir.glob("*.tex")).read_text(encoding="utf-8")
    assert "\\section*{Summary}" in tex and "\\section*{Key terms}" in tex and "\\chapter*{Glossary}" in tex
    assert "\\addcontentsline{toc}{section}{Summary}" not in tex  # digests stay out of the contents
    assert "\\hyperref[sec_" in tex and "\\label{sec_" in tex
    docx = next(run.out_dir.glob("*.docx"))
    xml = zipfile.ZipFile(docx).read("word/document.xml").decode("utf-8")
    import re

    anchors = set(re.findall(r'w:hyperlink w:anchor="([^"]+)"', xml))
    bookmarks = set(re.findall(r'w:bookmarkStart w:id="\d+" w:name="([^"]+)"', xml))
    assert anchors and anchors <= bookmarks and "Glossary" in xml  # every pointer lands on a heading


def test_partial_is_dropped_with_the_judges_reason_and_terms_are_escaped() -> None:
    def judge(call):
        return {"verdicts": [{"claim": 1, "excerpt": "E1", "verdict": "partial", "reason": "The year is not in the excerpt."}]}

    def answer(call):
        return {"summary": [{"text": "Service is the basis of exchange since 2004.", "section": "[1-1]",
                             "quote": "Service-dominant logic treats service as the basis of all exchange."}], "terms": []}

    outcome = _draft(FakeLLM(overrides={"ChapterDigest": answer, "CitationSupport": judge}))
    assert not outcome.summary
    [dropped] = outcome.dropped
    assert (dropped["reason"], dropped["judge"], dropped["section"]) == ("partial", "The year is not in the excerpt.", "1-1")
    assert dropped["quote"].startswith("Service-dominant logic")
    parts = chapter_digest_markdown(
        {"summary": [{"text": "1. <b>Bold</b> claim"}], "terms": [{"term": "C*-algebra", "definition": "# An algebra"}]},
        language="en", level=3, link=lambda key: None,
    )
    assert parts[1] == "1\\. \\<b\\>Bold\\</b\\> claim." and parts[3] == "- **C\\*-algebra**: \\# An algebra."
    assert ['- **Return on investment (ROI) &#91;i&#93;**: Profit.'] == chapter_digest_markdown(
        {"terms": [{"term": "Return on investment (ROI) [i]", "definition": "Profit"}]}, language="en", level=3, link=lambda k: None,
    )[1:]
    if shutil.which("pandoc"):
        from engine.assemble.docx import READER

        native = subprocess.run(["pandoc", f"--from={READER}", "--to=native"], input="**Return on investment (ROI) &#91;i&#93;**",
                                capture_output=True, text=True, check=True).stdout
        assert "Math" not in native and '"(ROI)"' in native and '"[i]"' in native


def test_the_statement_counts_only_printed_digests() -> None:
    from engine.assemble.ai_statement import AiUse

    text = " ".join(statement_markdown(AiUse.from_json({"sections": 2, "drafted": 2, "digests": 2, "glossary": False}), language="en"))
    assert "of 2 chapters." in text and "glossary" not in text


def test_draft_digests_refuses_without_the_judge_and_handles_leaf_and_cleared_chapters(tmp_path: Path) -> None:
    from helpers import api_argv, engine_env, run_cli

    run = api_run(make_work_dir(tmp_path), FakeLLM(), outline="generate", extra=["--digests"])
    assert run.exit_code == 0, run.text
    chapters = [child for parent, child in run.graph()["edges"] if parent == "book"]
    argv, env = api_argv(run.out_dir.parent, outline="generate", resume=True)
    off = run_cli(argv[2:] + ["--draft-digests"], fake=FakeLLM(), env={**env, **engine_env(tmp_path), "AUTOGENBOOK_CITATION_CHECK": "0"})
    assert off.exit_code != 0 and "citation check is off" in off.text
    # A chapter whose text was cleared loses its digest, with a warning.
    for path in (run.out_dir / "sections").glob(f"{chapters[0]}-*.md"):
        path.write_text("", encoding="utf-8")
    cleared = api_run(run.out_dir.parent, FakeLLM(), outline="generate", resume=True,
                      extra=["--draft-digests", "--digest-keys", chapters[0]])
    assert cleared.exit_code == 0, cleared.text
    assert chapters[0] not in load_digests(run.out_dir) and "has no text: no summary" in cleared.text


def test_an_export_leaves_out_a_digest_of_an_earlier_text(tmp_path: Path) -> None:
    run = api_run(make_work_dir(tmp_path), FakeLLM(), outline="generate", extra=["--digests"])
    chapters = [child for parent, child in run.graph()["edges"] if parent == "book"]
    section = sorted((run.out_dir / "sections").glob(f"{chapters[0]}-*.md"))[0]
    section.write_text(section.read_text(encoding="utf-8") + "\n\nA paragraph the author added.\n", encoding="utf-8")
    export = api_run(run.out_dir.parent, FakeLLM(), outline="generate", resume=True, extra=["--digests"])
    assert export.exit_code == 0, export.text
    md = next(run.out_dir.glob("*.md")).read_text(encoding="utf-8")
    assert md.count("### Summary") == len(chapters) - 1 and "drafted from an earlier text" in export.text


def test_a_czech_book_with_a_single_leaf_chapter(tmp_path: Path) -> None:
    from helpers import project_structure, write_project

    structure = project_structure()
    structure["childs"].append({"title": "Závěr", "summary": "Shrnutí knihy.", "n_pages": 1.0, "needsSubdivision": False})
    work = make_work_dir(tmp_path, bench="cs_book")
    write_project(work, structure)
    fake = FakeLLM()
    run = api_run(work, fake, outline="project", extra=["--digests", "--language", "cs"])
    assert run.exit_code == 0, run.text
    digests = load_digests(run.out_dir)
    assert "3" in digests and all(t["section"] == "3" for t in digests["3"]["terms"])  # the chapter is its own section
    md = next(run.out_dir.glob("*.md")).read_text(encoding="utf-8")
    assert "### Shrnutí" in md and "### Klíčové pojmy" in md and "## Slovník pojmů" in md and "(viz [" in md
    assert run.run_meta()["usage"]["by_label"]["book.digest_support"]["requests"] == len(digests)


def test_without_the_flag_nothing_changes(tmp_path: Path) -> None:
    run = api_run(make_work_dir(tmp_path), FakeLLM(), outline="generate")
    md = next(run.out_dir.glob("*.md")).read_text(encoding="utf-8")
    assert "Summary" not in md and "Glossary" not in md and "{#" not in md and not (run.out_dir / "digests.json").exists()


def test_an_export_names_chapters_without_a_digest(tmp_path: Path) -> None:
    run = api_run(make_work_dir(tmp_path), FakeLLM(), outline="generate", extra=["--digests"])
    chapters = [child for parent, child in run.graph()["edges"] if parent == "book"]
    digests = load_digests(run.out_dir)
    digests.pop(chapters[0])  # as if its digest step failed
    (run.out_dir / "digests.json").write_text(json.dumps({"chapters": digests}), encoding="utf-8")
    fake = FakeLLM()
    export = api_run(run.out_dir.parent, fake, outline="generate", resume=True, extra=["--digests"])
    assert export.exit_code == 0 and not fake.chat_calls("ChapterDigest")
    assert "1 chapter(s) have no summary" in export.text and "--draft-digests" in export.text

    # The web app's file names no chapter, even with no digest in it yet (issue #484: a project that
    # just got the setting); its outline shows the chapters without one.
    (run.out_dir / "digests.json").write_text(json.dumps({"source": "authors", "chapters": {}}), encoding="utf-8")
    export = api_run(run.out_dir.parent, FakeLLM(), outline="generate", resume=True, extra=["--digests"])
    assert export.exit_code == 0 and "have no summary" not in export.text
    assert "### Summary" not in next(run.out_dir.glob("*.md")).read_text(encoding="utf-8")


def test_a_full_run_keeps_and_prints_the_authors_digests_and_never_redrafts_an_edited_one(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    (work / "out").mkdir()
    staged = {
        "1": {"source": "authors", "edited": True, "summary": [{"text": "The person's summary."}], "terms": []},
        "9": {"title": "an engine draft of an earlier run", "summary": [{"text": "Old."}], "terms": [], "basis": "x"},
    }
    (work / "out" / "digests.json").write_text(json.dumps({"chapters": staged}), encoding="utf-8")
    fake = FakeLLM()
    run = api_run(work, fake, outline="generate", extra=["--digests"])
    assert run.exit_code == 0, run.text
    digests = load_digests(run.out_dir)
    chapters = [child for parent, child in run.graph()["edges"] if parent == "book"]
    assert digests["1"]["summary"] == [{"text": "The person's summary."}] and "9" not in digests
    assert len(fake.chat_calls("ChapterDigest")) == len(chapters) - 1
    assert "The person's summary." in next(run.out_dir.glob("*.md")).read_text(encoding="utf-8")


def test_a_summary_sentence_is_judged_against_its_whole_section() -> None:
    from engine.digest import SECTION_EXCERPT_MAX, _section_excerpt

    short = "First paragraph.\n\nSecond paragraph with the quote.\n\nThird."
    assert _section_excerpt(short, 20, 30) == short
    paragraphs = [f"Paragraph {i} " + "x" * 300 for i in range(40)]
    long = "\n\n".join(paragraphs)
    for i in (0, 1, 20, 38, 39):  # the start, the middle, the second-to-last and the last paragraph
        start = long.index(f"Paragraph {i} ")
        excerpt = _section_excerpt(long, start, start + 12)
        assert f"Paragraph {i} " in excerpt and len(excerpt) <= SECTION_EXCERPT_MAX
        assert excerpt.startswith("Paragraph") and excerpt.endswith("x")  # whole paragraphs
        if i >= 38:
            assert paragraphs[-1] in excerpt  # a quote near the end keeps the section's close
    flat = "word " * 3000  # no paragraph breaks
    for start in range(0, len(flat) - 20, 997):
        excerpt = _section_excerpt(flat, start, start + 20)
        assert flat[start : start + 20].strip() in excerpt and len(excerpt) <= SECTION_EXCERPT_MAX


def test_the_judge_reads_the_section_for_a_summary_and_the_paragraph_for_a_term() -> None:
    filler = " ".join(["more words of the paragraph"] * 12)
    long_section = "\n\n".join(
        ["The opening point of the section is stated here."] + [f"Filler paragraph {i}: {filler}." for i in range(6)]
    )

    def answer(call):
        return {
            "summary": [{"text": "The opening point is stated.", "section": "1-1",
                         "quote": "The opening point of the section is stated here."}],
            "terms": [{"term": "filler", "definition": "A paragraph of more words.", "section": "1-1",
                       "quote": "Filler paragraph 5"}],
        }

    fake = FakeLLM(overrides={"ChapterDigest": answer})

    async def go():
        llm = _client(fake)
        try:
            return await draft_digest(llm, Chapter("1", "C", (Section("1-1", "S", long_section),)), language_name="English")
        finally:
            await llm.aclose()

    asyncio.run(go())
    [judge] = fake.chat_calls("CitationSupport")
    listing = judge.prompt.split("Claims, each with")[0]
    blocks = listing.split("[E")[1:]
    assert len(blocks) == 2
    section, paragraph = blocks
    assert "The opening point" in section and "Filler paragraph 5" in section  # the whole section
    assert "The opening point" not in paragraph and "Filler paragraph 5" in paragraph  # the term's paragraphs


def test_a_regeneration_with_digest_keys_drafts_only_its_own_chapter(tmp_path: Path) -> None:
    """Issue #484: the web app's regenerate run names its chapter; the chapters still without a
    digest (one a person drafted by hand, the others never) are not drafted on the side."""
    work = make_work_dir(tmp_path)
    first = api_run(work, FakeLLM(), outline="generate")
    assert first.exit_code == 0, first.text
    out = first.out_dir
    chapters = [child for parent, child in first.graph()["edges"] if parent == "book"]
    graph = first.graph()
    target = next(k for k in graph["nodes"] if k.startswith(f"{chapters[0]}-") and (out / "sections" / f"{k}.md").is_file())
    (out / "sections" / f"{target}.md").unlink()
    graph["nodes"][target]["content_file_path"] = ""
    (out / "structure_graph.json").write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "digests.json").write_text(json.dumps({"source": "authors", "chapters": {}}), encoding="utf-8")
    fake = FakeLLM()
    regen = api_run(work, fake, outline="generate", resume=True, extra=["--digests", "--digest-keys", chapters[0]])
    assert regen.exit_code == 0, regen.text
    assert len(fake.chat_calls("ChapterDigest")) == 1
    assert sorted(load_digests(out)) == [chapters[0]]
    # Without the keys the resumed run also drafts every chapter still without one (the CLI's recovery).
    (out / "sections" / f"{target}.md").unlink()
    graph["nodes"][target]["content_file_path"] = ""
    (out / "structure_graph.json").write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "digests.json").write_text(json.dumps({"chapters": {}}), encoding="utf-8")
    fake = FakeLLM()
    regen = api_run(work, fake, outline="generate", resume=True, extra=["--digests"])
    assert regen.exit_code == 0, regen.text
    assert len(fake.chat_calls("ChapterDigest")) == len(chapters)
