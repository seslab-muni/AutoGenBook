"""Issue #372: an issue whose required fix is no change never becomes a card, and a consistency
patch is told to inflect a term it replaces."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import responders
from fake_llm import FakeLLM
from helpers import api_run, make_work_dir

from engine.pipeline.book import INFLECT_REPLACED_TERMS
from engine.pipeline.text import no_fix_needed

NO_OP = "No immediate fix required, but monitor for clarity."


@pytest.mark.parametrize("fix", [
    "None. This is correct.", NO_OP, "No action strictly required; if expanding, the paragraph could benefit from it.",
    "No critical fix required for dangling reference.", "None required.", "Not required.", "Keep as is.",
    "No revision needed.", "Nic není třeba měnit.", "Žádné úpravy nejsou potřeba.", "Bez úprav.",
    "No separate action needed; expanding will bring the length to target.", "N/A", "Nothing to fix.",
    "Žádná změna není nutná.", "Není třeba nic měnit.", "This is correct.",
])
def test_a_fix_that_asks_for_no_change_is_recognised(fix: str) -> None:
    assert no_fix_needed(fix)


@pytest.mark.parametrize("fix", [
    "Nonetheless, replace the term.", "None of the claims is cited: add citations.", "Normalize the terms.",
    "No more than two examples should remain; cut the third.", "Replace the term; no other change needed.",
    "Nothing else belongs here: move the paragraph to the next section.", "Standardize terminology across all sections.", "",
    # It opens as if nothing were needed, then asks for something (issue #372's review).
    "No structural change is needed; just replace 'a' with 'b'.", "No major change is required, but cite the source.",
    "No fix is needed for section 2; in section 3 replace 'A' with 'B'.", "The term is correct, but define it at its first use.",
    "None, but replace X.", "N/A: delete the sentence.", "No mandatory fix required; if expanding, add a sentence.",
    "No immediate fix required if 'memory' is standard, but ensure the shift is noted.", "No change needed; correct the date.",
])
def test_a_fix_that_asks_for_a_change_is_kept(fix: str) -> None:
    assert not no_fix_needed(fix)


def test_no_op_issues_are_dropped_and_a_patch_is_told_to_inflect(tmp_path: Path) -> None:
    def review(call):  # noqa: ANN001 - the fake review plus one issue that asks for nothing, and one kept
        out = responders.respond(call)
        out["issues"].append({"type": "length", "severity": "major", "description": "Slightly short.", "required_fix": NO_OP,
                              "quote": "", "replace_from": "", "replace_to": ""})
        # Never dropped: a grounding issue goes to the citation check and the reviser whatever its fix says.
        out["issues"].append({"type": "grounding", "severity": "minor", "description": "Uncited.", "required_fix": f"{NO_OP} (grounding)",
                              "quote": "", "replace_from": "", "replace_to": ""})
        # The reviewer's own verdict stands: only the dropped major issue made it reject the section.
        out["ok_to_keep"] = False
        return out

    def consistency(call):  # noqa: ANN001 - the fake report plus a finding that asks for nothing
        out = responders.respond(call)
        keys = [k for f in out["findings"] for k in f["node_keys"]]
        out["findings"].append({"type": "contradiction", "severity": "minor", "node_keys": keys[:1], "description": "Maybe.", "required_fix": NO_OP})
        return out

    fake = FakeLLM(overrides={"SectionReview": review, "ConsistencyReport": consistency})
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    fixes = [i["required_fix"] for p in (run.out_dir / "section_reviews").glob("*.json")
             for i in json.loads(p.read_text(encoding="utf-8")).get("issues") or []]
    assert fixes and NO_OP not in fixes and f"{NO_OP} (grounding)" in fixes
    report = json.loads((run.out_dir / "consistency_report.json").read_text(encoding="utf-8"))
    assert report["findings"] and all(f["required_fix"] != NO_OP for f in report["findings"])
    assert [f["required_fix"] for f in report["dropped_no_change"]] == [NO_OP]
    # The no-op major issue did not send a section to revision on its own: a section whose
    # reviewer otherwise accepted it was not revised.
    graph = run.graph()
    parents = {p for p, _c in graph["edges"]}
    leaves = [k for k in graph["nodes"] if k != "book" and k not in parents]
    accepted = [k for k in leaves if responders.stable_int("review", k) % 3 != 0]
    assert accepted
    for key in accepted:
        rounds = run.out_dir / "section_revisions" / f"{key}.json"
        assert not rounds.exists() or not json.loads(rounds.read_text(encoding="utf-8")).get("rounds")
    patches = [c for c in fake.chat_calls("SectionRevision") if "Refer back to the earlier introduction" in c.user]
    assert patches and all(INFLECT_REPLACED_TERMS in c.user for c in patches)
