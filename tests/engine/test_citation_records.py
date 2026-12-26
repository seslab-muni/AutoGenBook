"""What stands behind each citation of a finished section (issue #367):
`section_citations/<key>.json` records, per marker, the sentence it belongs
to, the excerpt each key names (what the check reads, never a new search) and
the check's verdict."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from engine.pipeline.support import Excerpts, SupportCheck, citation_records, recorded_excerpts
from fake_llm import Fault, FakeLLM
from helpers import api_argv, api_run, engine_env, make_work_dir, run_cli
from responders import UNSUPPORTED_MARK
from test_citation_check import BODY, CONTEXT, K1, K2, _citing_draft, _client, _index


def _checked(body: str) -> SupportCheck:
    check = SupportCheck()

    async def go() -> None:
        llm = _client(FakeLLM())
        try:
            await check.unsupported(body, CONTEXT, _index(), None, llm=llm)
        finally:
            await llm.aclose()

    asyncio.run(go())
    return check


def test_each_marker_carries_its_sentence_excerpt_and_verdict() -> None:
    body = BODY + f"\n\n# A heading [{K1}]\n\nThe whole book [kb_babbage_ab12cd34].\n"
    records = citation_records(body, CONTEXT, _index(), None, _checked(body))
    assert [[k["key"] for k in r["keys"]] for r in records] == [[K1], [K2], [K1], ["kb_babbage_ab12cd34"]]
    first, second, heading, whole = records
    # The whole paragraph the judge read the sentence in, and where the marker starts in it: the app
    # applies the verdict only while that paragraph stands unchanged.
    assert first["span"] == BODY and first["span"][first["at"]:].startswith(f"[{K1}]")
    assert first["sentence"] == "The mill did the arithmetic." and second["span"] == BODY
    assert body[first["start"] : first["end"]] == f"[{K1}]"
    assert first["keys"][0] == {"key": K1, "excerpt": "The mill did the arithmetic.", "verdict": "supported", "reason": ""}
    assert second["keys"][0]["verdict"] == "unsupported" and second["keys"][0]["reason"]
    assert second["keys"][0]["excerpt"] == "The store held numbers."
    # A line that is not prose, and a key that names a whole source: not judged.
    assert heading["keys"][0]["verdict"] is None and heading["keys"][0]["excerpt"] == "The mill did the arithmetic."
    assert whole["keys"][0] == {"key": "kb_babbage_ab12cd34", "excerpt": "", "verdict": None, "reason": ""}


def test_a_marker_after_the_full_stop_belongs_to_the_sentence_before() -> None:
    body = f"The mill did the arithmetic. [{K1}] Nothing else."
    [record] = citation_records(body, CONTEXT, _index(), None, None)
    assert record["span"] == body and record["at"] == len("The mill did the arithmetic. ")
    assert record["sentence"] == "The mill did the arithmetic."
    assert record["keys"][0]["verdict"] is None  # no check: the excerpt still, unchecked


def test_a_run_writes_the_record_of_each_finished_section(tmp_path: Path) -> None:
    run = api_run(make_work_dir(tmp_path), FakeLLM(overrides={"SectionDraft": _citing_draft}), outline="generate")
    assert run.exit_code == 0, run.text
    folder = run.out_dir / "section_citations"
    records = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")}
    assert records and all(r["version"] == 1 and r["citations"] for r in records.values())
    for key, record in records.items():
        section = (run.out_dir / "sections" / f"{key}.md").read_text(encoding="utf-8")
        for citation in record["citations"]:
            assert citation["span"] in section  # the finished text, as the API imports it
            assert all(k["excerpt"] for k in citation["keys"])
    verdicts = {k["verdict"] for r in records.values() for c in r["citations"] for k in c["keys"]}
    assert "supported" in verdicts
    # The sentence the revision left uncited carries no marker: nothing recorded for it.
    assert not any(UNSUPPORTED_MARK in c["span"] for c in records.get("1-2-1", {}).get("citations", []))


def test_a_consistency_patch_is_checked_again_and_recorded_as_shipped(tmp_path: Path) -> None:
    """The book-level consistency pass rewrites finished sections with new model text: its citations
    are checked again against the excerpts the record says the engine read, and the record and the
    review describe the text that ships (in a real Czech run three of four sections were patched)."""
    import re

    import responders

    patched: list[str] = []

    def revise(call):  # noqa: ANN001 - FakeCall
        out = responders.respond(call)
        if "do not add new ones" in call.prompt:  # a consistency patch: edit the first cited sentence
            body = responders._BODY_RE.findall(call.prompt)[-1]
            out["body_markdown"] = re.sub(r"(\w+)( \[kb_[^\]]+\]\.)", rf"\1 and {UNSUPPORTED_MARK} it ran on steam\2", body, count=1)
            patched.append(responders.node_key_of(call.prompt) or "")
        return out

    fake = FakeLLM(overrides={"SectionRevision": revise})
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    assert patched and "Consistency fix applied" in run.text
    for key in {k for k in patched if k}:
        section = (run.out_dir / "sections" / f"{key}.md").read_text(encoding="utf-8")
        record = json.loads((run.out_dir / "section_citations" / f"{key}.json").read_text(encoding="utf-8"))
        assert all(c["span"] in section for c in record["citations"])
        [edited] = [c for c in record["citations"] if UNSUPPORTED_MARK in c["span"]]
        assert edited["keys"][0]["verdict"] == "unsupported" and edited["keys"][0]["excerpt"]
        review = json.loads((run.out_dir / "section_reviews" / f"{key}_revised.json").read_text(encoding="utf-8"))
        assert any(i["type"] == "unsupported_citation" and UNSUPPORTED_MARK in i["quote"] for i in review["issues"])
    meta = json.loads((run.out_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["stats"]["citation_support"]["flagged"] == len({k for k in patched if k})


def test_a_re_check_reads_the_window_each_sentence_was_judged_with() -> None:
    """An over-long chunk's window depends on the sentence: a re-check after the leaf finished reads
    each sentence's own window from the record, not the first one recorded for the key."""
    index = _index()
    record = {"citations": [
        {"sentence": "First.", "keys": [{"key": K1, "excerpt": "window one"}]},
        {"sentence": "Second.", "keys": [{"key": K1, "excerpt": "window two"}]},
        {"sentence": "Third.", "keys": [{"key": K2, "excerpt": "the same"}]},
        {"sentence": "Fourth.", "keys": [{"key": K2, "excerpt": "the same"}]},
    ]}
    known = recorded_excerpts(record, index)
    excerpts = Excerpts("", None, known)
    assert excerpts.get(K1, "Second.") == "window two" and excerpts.get(K1, "First.") == "window one"
    assert excerpts.get(K1, "A new sentence.") is None  # windowed: no text for a sentence it never read
    assert excerpts.get(K2, "A new sentence.") == "the same"  # one text for every sentence: the key's


def test_check_citations_judges_only_what_an_author_added(tmp_path: Path) -> None:
    """`--check-citations` (issue #386, A4): the sections as they now stand are checked as a run's
    final check is - an unchanged citation keeps the verdict its record holds, without a request; a
    citation an author added is judged; its record and the check's review issues are written; nothing
    is generated."""
    work = make_work_dir(tmp_path)
    run = api_run(work, FakeLLM(overrides={"SectionDraft": _citing_draft}), outline="generate")
    assert run.exit_code == 0, run.text
    out = run.out_dir
    key = sorted(p.stem for p in (out / "section_citations").glob("*.json"))[0]
    section = out / "sections" / f"{key}.md"
    before = json.loads((out / "section_citations" / f"{key}.json").read_text(encoding="utf-8"))
    cited = before["citations"][0]["keys"][0]["key"]
    added = f"The engine was built in UNSUPPORTED-CLAIM 1850 [{cited}]."
    section.write_text(section.read_text(encoding="utf-8").rstrip() + f"\n\n{added}\n", encoding="utf-8")
    others = {p.name: p.read_text(encoding="utf-8") for p in (out / "sections").glob("*.md") if p.stem != key}

    fake = FakeLLM()
    check = api_run(work, fake, outline="generate", resume=True, check_citations=True, check_keys=[key])
    assert check.exit_code == 0, check.text
    schemas = [c.schema_name for c in fake.calls if c.schema_name]
    assert schemas and set(schemas) == {"CitationSupport"}  # nothing written, only judged
    [prompt] = [c.prompt for c in fake.calls if c.schema_name == "CitationSupport"]
    assert prompt.count("Claim:") == 1 and "UNSUPPORTED-CLAIM" in prompt  # only the added sentence
    record = json.loads((out / "section_citations" / f"{key}.json").read_text(encoding="utf-8"))
    [new] = [c for c in record["citations"] if "UNSUPPORTED-CLAIM" in c["sentence"]]
    assert new["keys"][0]["verdict"] == "unsupported" and new["keys"][0]["excerpt"]
    kept = [c for c in record["citations"] if c is not new]
    assert [k["verdict"] for c in kept for k in c["keys"]] == [k["verdict"] for c in before["citations"] for k in c["keys"]]
    review = json.loads((out / "section_reviews" / f"{key}_revised.json").read_text(encoding="utf-8"))
    [issue] = [i for i in review["issues"] if i["type"] == "unsupported_citation" and "UNSUPPORTED-CLAIM" in i["quote"]]
    assert issue["start"] is not None
    assert {p.name: p.read_text(encoding="utf-8") for p in (out / "sections").glob("*.md") if p.stem != key} == others
    assert added in section.read_text(encoding="utf-8")
    meta = json.loads((out / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["run_kind"] == "check" and meta["stats"]["checked"] == [key]

    # Checked again unchanged: every verdict comes from the record, no request at all.
    again = FakeLLM()
    assert api_run(work, again, outline="generate", resume=True, check_citations=True).exit_code == 0
    assert not [c for c in again.calls if c.schema_name]


def test_check_citations_fails_when_it_cannot_check_and_skips_a_cleared_section(tmp_path: Path) -> None:
    """In check mode the check is the whole job: off, or its judge failing, fails the run (a run
    writes the section unchecked instead); a section its author cleared is left as it is."""
    work = make_work_dir(tmp_path)
    run = api_run(work, FakeLLM(overrides={"SectionDraft": _citing_draft}), outline="generate")
    assert run.exit_code == 0, run.text
    out = run.out_dir
    keys = sorted(p.stem for p in (out / "section_citations").glob("*.json"))
    section = out / "sections" / f"{keys[0]}.md"
    section.write_text(section.read_text(encoding="utf-8").rstrip() + "\n\nAdded later [" +
                       json.loads((out / "section_citations" / f"{keys[0]}.json").read_text(encoding="utf-8"))["citations"][0]["keys"][0]["key"] +
                       "].\n", encoding="utf-8")

    argv, env = api_argv(work, outline="generate", resume=True, check_citations=True)
    off = run_cli(argv[2:], fake=FakeLLM(), env={**env, **engine_env(work.parent), "AUTOGENBOOK_CITATION_CHECK": "0"})
    assert off.exit_code != 0 and "citation check is off" in off.text

    failing = FakeLLM(faults=[Fault(status=401, match=lambda call: call.schema_name == "CitationSupport", times=None)])
    failed = api_run(work, failing, outline="generate", resume=True, check_citations=True)
    assert failed.exit_code != 0

    cleared = out / "sections" / f"{keys[1]}.md"
    cleared.write_text("", encoding="utf-8")
    review = out / "section_reviews" / f"{keys[1]}_revised.json"
    before = review.read_text(encoding="utf-8") if review.exists() else None
    ok = api_run(work, FakeLLM(), outline="generate", resume=True, check_citations=True, check_keys=keys[:2])
    assert ok.exit_code == 0, ok.text
    meta = json.loads((out / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["stats"]["checked"] == [keys[0]]
    assert (review.read_text(encoding="utf-8") if review.exists() else None) == before
