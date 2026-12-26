"""Repairing an unsupported citation (A2b): re-cited to an excerpt of the project's sources the check
finds states the sentence, else the sentence rewritten to what its cited excerpt states, else left to
the reviser - and the round says which happened."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import responders
from fake_llm import FakeLLM
from helpers import api_argv, api_run, engine_env, make_work_dir, run_cli
from responders import UNSUPPORTED_MARK
from test_citation_check import BODY, CONTEXT, K1, K2, _citing_draft, _client, _index

from engine.pipeline.repair import Candidate, repair_findings
from engine.pipeline.support import SupportCheck

STATES = "STATES-IT"  # an excerpt holding this word supports any claim, even a flagged one


def _judge(call):  # noqa: ANN001 - FakeCall
    """The fake judge, except that an excerpt holding STATES supports every claim citing it."""
    out = responders.respond(call)
    labels = {label for label, text in re.findall(r"\[(E\d+)\]\n<<<\n(.*?)\n>>>", call.prompt, re.S) if STATES in text}
    for verdict in out["verdicts"]:
        if verdict["excerpt"] in labels:
            verdict["verdict"], verdict["reason"] = "supported", ""
    return out


def _repair(search_result, rewritten: str | None):
    fake = FakeLLM(overrides={"CitationSupport": _judge})
    check = SupportCheck()
    seen: list[tuple[str, str]] = []

    async def go():
        llm = _client(fake)
        try:
            checked = await check.unsupported(BODY, CONTEXT, _index(), None, llm=llm)

            async def search(sentence):
                return search_result

            async def rewrite(span, excerpt):
                seen.append((span, excerpt))
                return rewritten if rewritten is not None else ""

            return await repair_findings(BODY, checked.findings, context=CONTEXT, index=_index(), kb=None, llm=llm,
                                         search=search, rewrite=rewrite)
        finally:
            await llm.aclose()

    body, repairs = asyncio.run(go())
    return body, repairs, seen


OTHER = "kb_babbage_ab12cd34_page_7_1"  # a chunk the section's excerpts do not have: its text is the search's


def test_an_excerpt_that_states_the_sentence_is_cited_instead_and_the_words_stay() -> None:
    body, [repair], seen = _repair([Candidate(OTHER, f"The store held numbers. {STATES}", "babbage.md")], None)
    assert repair.outcome == "recited" and repair.new_key == OTHER and repair.keys == (K2,)
    assert body == BODY.replace(f"[{K2}]", f"[{OTHER}]")  # only the marker changed
    assert repair.before == f"The store held {UNSUPPORTED_MARK} numbers [{K2}]." and repair.after == f"The store held {UNSUPPORTED_MARK} numbers [{OTHER}]."
    assert seen == []  # re-cited: no rewrite asked
    # A candidate is judged against the excerpt later checks read for its key (here the section's own
    # for K1), never the search's text: a re-citation the final check would not pass is not made.
    _body, [repair], _seen = _repair([Candidate(K1, f"The store held numbers. {STATES}")], None)
    assert repair.outcome == "left"


def test_else_the_sentence_is_rewritten_to_its_excerpt_and_kept_only_when_the_check_passes_it() -> None:
    new = f"The store held numbers [{K2}]."
    body, [repair], seen = _repair([], new)
    assert repair.outcome == "rewritten" and body == BODY.replace(f"The store held {UNSUPPORTED_MARK} numbers [{K2}].", new)
    [(span, excerpt)] = seen
    assert span == f"The store held {UNSUPPORTED_MARK} numbers [{K2}]." and excerpt == "The store held numbers."
    # A rewrite the check still finds unsupported is not kept: left to the reviser.
    body, [repair], _seen = _repair([], f"The store held {UNSUPPORTED_MARK} many numbers [{K2}].")
    assert repair.outcome == "left" and body == BODY


def test_a_rewrite_that_replaces_the_claim_is_not_taken() -> None:
    fake = FakeLLM(overrides={"CitationSupport": _judge})
    check = SupportCheck()

    async def go(kind):
        llm = _client(fake)
        try:
            checked = await check.unsupported(BODY, CONTEXT, _index(), None, llm=llm)

            async def search(sentence):
                return []

            async def rewrite(span, excerpt):
                return f"The store held numbers [{K2}]."

            async def faithful(original, rewritten):
                return kind != "replaced"

            return await repair_findings(BODY, checked.findings, context=CONTEXT, index=_index(), kb=None, llm=llm,
                                         search=search, rewrite=rewrite, faithful=faithful)
        finally:
            await llm.aclose()

    assert asyncio.run(go("replaced"))[1][0].outcome == "left"
    assert asyncio.run(go("narrowed"))[1][0].outcome == "rewritten"


def test_a_rewrite_that_drops_or_changes_a_citation_is_never_taken() -> None:
    for bad in ("The store held numbers.", f"The store held numbers [{K1}].", f"The store held numbers [{K2}] [{K1}]."):
        body, [repair], _seen = _repair([], bad)
        assert repair.outcome == "left" and body == BODY, bad
    # A candidate the sentence already cites, or one the check does not pass, is not a re-citation.
    body, [repair], _seen = _repair([Candidate(K2, f"x {STATES}"), Candidate(K1, "Something else entirely.")], None)
    assert repair.outcome == "left" and body == BODY


def test_a_run_repairs_before_the_reviser_and_the_round_says_so(tmp_path: Path) -> None:
    def rewrite(call):  # noqa: ANN001 - FakeCall: the sentence without the claim no excerpt states
        sentence = re.search(r"Sentence \(with its citation markers\):\n(.*?)\n\nThe excerpt it cites", call.prompt, re.S).group(1)
        return {"sentence": sentence.replace(f" and {UNSUPPORTED_MARK} it ran on steam", "")}

    fake = FakeLLM(overrides={"SectionDraft": _citing_draft, "CitationRewrite": rewrite, "RewriteKind": lambda call: {"kind": "narrowed"}})
    work = make_work_dir(tmp_path)
    # Off by default: without the settings the sentence goes to the reviser as before (#366).
    plain = FakeLLM(overrides={"SectionDraft": _citing_draft, "CitationRewrite": rewrite})
    assert api_run(make_work_dir(tmp_path, name="plain"), plain, outline="generate").exit_code == 0
    assert not plain.chat_calls("CitationRewrite")
    argv, env = api_argv(work, outline="generate")
    run = run_cli(argv[2:], fake=fake, env={**env, **engine_env(work.parent), "AUTOGENBOOK_CITATION_REPAIR": "1", "AUTOGENBOOK_CITATION_REWRITE": "1"})
    assert run.exit_code == 0, run.text
    section = (run.out_dir / "sections" / "1-2-1.md").read_text(encoding="utf-8")
    assert UNSUPPORTED_MARK not in section
    rounds = json.loads((run.out_dir / "section_revisions" / "1-2-1.json").read_text(encoding="utf-8"))["rounds"]
    [entry] = [i for r in rounds for i in r["issues"] if i["outcome"] == "rewritten"]
    assert UNSUPPORTED_MARK in entry["repair"]["before"] and UNSUPPORTED_MARK not in entry["repair"]["after"]
    assert entry["type"] == "unsupported_citation" and entry["note"]
    assert not [i for r in rounds for i in r["issues"] if i["outcome"] == "citation_removed"]
    # The section's content summary is the writer's, not the repair's.
    sections = json.loads((run.out_dir / ".kb_cache" / "engine" / "sections.json").read_text(encoding="utf-8"))
    assert "repaired" not in json.dumps(sections)
    meta = json.loads((run.out_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["stats"]["citation_support"]["rewritten"] == 1 and meta["stats"]["citation_support"]["flagged"] == 0
    # The reviser was not asked to fix the repaired citation (another issue may still quote the old text).
    assert not any('"unsupported_citation"' in c.prompt for c in fake.chat_calls("SectionRevision"))


def test_a_marker_after_the_full_stop_is_re_cited_in_place() -> None:
    """A marker written after its sentence's full stop belongs to that sentence: the repair edits it
    where it stands, nothing is duplicated."""
    body = f"The store held {UNSUPPORTED_MARK} numbers. [{K2}] Nothing else."
    fake = FakeLLM(overrides={"CitationSupport": _judge})

    async def go():
        llm = _client(fake)
        try:
            checked = await SupportCheck().unsupported(body, CONTEXT, _index(), None, llm=llm)

            async def search(sentence):
                return [Candidate(OTHER, f"The store held numbers. {STATES}")]

            return await repair_findings(body, checked.findings, context=CONTEXT, index=_index(), kb=None, llm=llm,
                                         search=search, rewrite=None)
        finally:
            await llm.aclose()

    new, [repair] = asyncio.run(go())
    assert repair.outcome == "recited" and new == body.replace(f"[{K2}]", f"[{OTHER}]")


def test_a_repair_the_reviser_undid_is_recorded_as_open() -> None:
    from engine.pipeline.repair import Repair
    from engine.pipeline.rounds import repair_entries

    r = Repair(finding=None, outcome="recited", before="A [k1].", after="A [k2].", keys=("k1",), new_key="k2", note="Cited.")
    [stood] = repair_entries([r], "x A [k2]. y", "x A [k2]. y z", first=3)
    assert stood["outcome"] == "recited" and stood["number"] == 3 and stood["quote"] == "A [k2]."
    [lost] = repair_entries([r], "x A [k2]. y", "x B [k1]. y", first=1)
    assert lost["outcome"] == "open" and "anew" in lost["note"]
    # A realistic sentence whose re-citation the reviser reverted: only the key differs.
    sentence = "Pokud AI slouží jako tutor pro vysvětlení konceptů nebo generování cvičných problémů, slouží tato podpora jako doplněk, nikoliv náhrada konzultací s vyučujícím"
    long = Repair(finding=None, outcome="recited", before=f"{sentence} [kb_g_chunk_20].", after=f"{sentence} [kb_g_chunk_19].",
                  keys=("kb_g_chunk_20",), new_key="kb_g_chunk_19", note="Cited.")
    [reverted] = repair_entries([long], f"x {long.after} y", f"x {long.before} y", first=1)
    assert reverted["outcome"] == "open"
    [kept] = repair_entries([long], f"x {long.after} y", f"x {long.after} y", first=1)
    assert kept["outcome"] == "recited"


def test_only_a_sentence_with_one_citation_of_one_key_is_rewritten() -> None:
    body = f"The store held {UNSUPPORTED_MARK} numbers [{K2}] [{K1}]. Nothing else."
    fake = FakeLLM(overrides={"CitationSupport": _judge})

    async def go():
        llm = _client(fake)
        try:
            checked = await SupportCheck().unsupported(body, CONTEXT, _index(), None, llm=llm)

            async def search(sentence):
                return []

            async def rewrite(span, excerpt):
                return f"The store held numbers [{K2}] [{K1}]."

            return await repair_findings(body, checked.findings, context=CONTEXT, index=_index(), kb=None, llm=llm,
                                         search=search, rewrite=rewrite)
        finally:
            await llm.aclose()

    new, [repair] = asyncio.run(go())
    assert repair.outcome == "left" and new == body


def test_a_marker_after_the_stop_repaired_in_a_run_leaves_the_reviser_s_brief(tmp_path: Path) -> None:
    def draft(call):  # noqa: ANN001 - FakeCall: the flagged sentence's marker after its full stop
        out = _citing_draft(call)
        out["body_markdown"] = re.sub(r" it ran on steam \[(kb_[^\]]+)\]\.", r" it ran on steam. [\1]", out["body_markdown"])
        return out

    def rewrite(call):  # noqa: ANN001
        sentence = re.search(r"Sentence \(with its citation markers\):\n(.*?)\n\nThe excerpt it cites", call.prompt, re.S).group(1)
        return {"sentence": sentence.replace(f" and {UNSUPPORTED_MARK} it ran on steam", "")}

    fake = FakeLLM(overrides={"SectionDraft": draft, "CitationRewrite": rewrite, "RewriteKind": lambda call: {"kind": "narrowed"}})
    work = make_work_dir(tmp_path)
    argv, env = api_argv(work, outline="generate")
    run = run_cli(argv[2:], fake=fake, env={**env, **engine_env(work.parent), "AUTOGENBOOK_CITATION_REPAIR": "1", "AUTOGENBOOK_CITATION_REWRITE": "1"})
    assert run.exit_code == 0, run.text
    rounds = json.loads((run.out_dir / "section_revisions" / "1-2-1.json").read_text(encoding="utf-8"))["rounds"]
    entries = [i for r in rounds for i in r["issues"] if i["type"] == "unsupported_citation"]
    assert [i["outcome"] for i in entries] == ["rewritten"]  # recorded once, not also as a verified issue
    assert entries[0]["description"] != "The cited excerpt does not state this sentence."  # the raised issue's own
    assert not any('"unsupported_citation"' in c.prompt for c in fake.chat_calls("SectionRevision"))
