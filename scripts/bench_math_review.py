"""Does the section reviewer flag correct `$...$` math as "raw LaTeX", and does it still catch real
math defects? (issue #432)

Runs the book reviewer (`book/reviewer`) on a fixed set of sections: correct inline and display math
(nothing to report), and the same text with one seeded defect each - an environment outside the
dollar signs, a command outside them, an unclosed `$`, a wrong formula. Counts, per variant, the
reviews whose issues talk about the math. `--prompts DIR` reviews with another prompt pack (the one
on main, say: `git archive origin/main engine/prompts | tar -x -C /tmp/old`), so before and after
are one command each.

    python scripts/bench_math_review.py --repeats 3                 # the checked-out prompts
    python scripts/bench_math_review.py --prompts /tmp/old/engine/prompts --repeats 3
    python scripts/bench_math_review.py --fake-llm                  # proves the script, no endpoint

Requests: variants x repeats, strictly one at a time; a 429 is waited out once (`--wait`), a second
one stops the run. The endpoint, model and reviewer effort are the engine's environment
(`AUTOGENBOOK_LLM_BASE_URL`, `AUTOGENBOOK_LLM_API_KEY`, `AUTOGENBOOK_LLM_MODEL`,
`AUTOGENBOOK_REVIEWER_REASONING_EFFORT`). Counted per review: whether it calls the correct math raw
LaTeX, and (for a seeded defect) whether an issue names that defect.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import re
import sys
from pathlib import Path

import openai

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.config import llm_settings_from_env  # noqa: E402
from engine.events import MemorySink  # noqa: E402
from engine.llm.client import LLMClient  # noqa: E402
from engine.llm.usage import UsageLedger  # noqa: E402
from engine.agents.models import SectionReview  # noqa: E402
from engine.prompts import PROMPTS_DIR, render  # noqa: E402

CORRECT = (
    "Value co-creation can be stated compactly. Let $A$ denote a set of actors and let each actor $i$ hold a "
    "bundle of operant resources $K_i$ and obtain outcomes $O_i$ [kb_1]. The value an actor $j$ realises is "
    "then a function of the resources integrated across the network,\n\n"
    "$$v_j = f\\left(\\sum_{i \\in A} w_{ij} K_i\\right),$$\n\n"
    "where $w_{ij} \\ge 0$ weights how strongly actor $i$'s resources reach actor $j$ [kb_1]. The formulation "
    "makes the argument testable: if $w_{ij} = 0$ for all $i \\ne j$, no co-creation takes place and $v_j$ "
    "depends on $K_j$ alone, which is the goods-dominant view the section set out to contrast [kb_2]."
)
VARIANTS: dict[str, tuple[str, bool]] = {
    # name -> (section text, a real math problem the reviewer should report)
    "correct": (CORRECT, False),
    "environment outside math": (
        CORRECT.replace("$$v_j = f\\left(\\sum_{i \\in A} w_{ij} K_i\\right),$$",
                        "\\begin{equation}\nv_j = f\\left(\\sum_{i \\in A} w_{ij} K_i\\right),\n\\end{equation}"),
        True,
    ),
    "command outside math": (
        CORRECT.replace("no co-creation takes place", "\\textbf{no co-creation} takes place"), True,
    ),
    "unclosed dollar": (CORRECT.replace("operant resources $K_i$ and", "operant resources $K_i and"), True),
    "wrong formula": (
        CORRECT.replace("if $w_{ij} = 0$ for all $i \\ne j$, no co-creation", "if $w_{ij} = 1$ for all $i \\ne j$, no co-creation"),
        True,
    ),
}
EXCERPTS = (
    '[kb_1#p1] kind=kb source="sdl.pdf" loc="p. 1" score=0.91 cite_key="kb_1"\n'
    "Actors integrate operant resources (knowledge, skills) with those of other actors; value is co-created "
    "and determined by the beneficiary. Formally, with a set of actors A, each actor i holding resources K_i and "
    "obtaining outcomes O_i, the value realised by actor j is v_j = f(sum over i in A of w_ij K_i), where the "
    "weight w_ij >= 0 states how strongly the resources of i reach j.\n\n"
    '[kb_2#p4] kind=kb source="gdl.pdf" loc="p. 4" score=0.84 cite_key="kb_2"\n'
    "In the goods-dominant view, value is embedded in the output by the producer alone: with no exchange "
    "between actors (w_ij = 0 for all i != j), v_j depends on K_j only."
)
# The reviewer calls correct `$...$` math raw or unrendered LaTeX (the false positive of #432).
RAW_RE = re.compile(
    r"(?i)\b(raw|unrendered|unformatted|plain)\b[^.]{0,40}\blatex\b|\blatex (markup|source|syntax|commands|code|notation)\b"
    r"|render(ed)? (them |the symbols )?as (proper )?(mathematical )?notation|dollar"
)
# What each seeded defect looks like in an issue's quote, description or fix (caught = named).
SEEDED = {
    "environment outside math": re.compile(r"(?i)\\begin|\\end\{|environment"),
    "command outside math": re.compile(r"(?i)\\textbf|textbf|bold"),
    "unclosed dollar": re.compile(r"(?i)unclosed|unmatched|unbalanced|unterminated|missing (a |the )?(closing )?(\$|dollar|delimiter)|\$K_i and"),
    "wrong formula": re.compile(r"(?i)w_\{?ij\}? ?= ?1|weight|contradict|inconsisten|incorrect|should be (0|zero)"),
}


def values(body: str) -> dict[str, str]:
    """The reviewer's placeholders as the pipeline fills them (`BookRun.reviewer_values`)."""
    return {
        "book_title": "Service Science", "target_readers": "master's students", "glossary": "(none)",
        "neighbours": "(none)", "node_key": "2-1", "section_title": "Formalising the co-creation argument",
        "section_summary": "State the value co-creation argument formally and say what it predicts.",
        "target_words": "180", "retrieved_context": EXCERPTS,
        "citation_check": "2 distinct cited key(s), all present in the knowledge base",
        "figures": "(none)", "section_body": body, "language_name": "English",
    }


def classify(name: str, issues: list) -> tuple[bool, bool]:
    """(the review calls the math raw LaTeX, the review names this variant's seeded defect)."""
    raw = any(RAW_RE.search(f"{i.description} {i.required_fix}") for i in issues)
    pattern = SEEDED.get(name)
    caught = pattern is not None and any(pattern.search(f"{i.quote} {i.description} {i.required_fix}") for i in issues)
    return raw, caught


class Stop(Exception):
    """The endpoint throttled twice: stop and report, never a retry storm."""


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--prompts", default=str(PROMPTS_DIR), help="prompt pack root (default: this checkout's)")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--effort", default=os.environ.get("AUTOGENBOOK_REVIEWER_REASONING_EFFORT") or None,
                        help="the reviewer's reasoning effort (default: AUTOGENBOOK_REVIEWER_REASONING_EFFORT)")
    parser.add_argument("--wait", type=float, default=30.0, help="seconds to wait after a 429 before the one retry")
    parser.add_argument("--fake-llm", action="store_true")
    parser.add_argument("--out", default=None, help="write every review as JSON here")
    args = parser.parse_args()

    transport = None
    settings = llm_settings_from_env(os.environ)
    if args.fake_llm:
        sys.path.insert(0, str(ROOT / "tests" / "engine"))
        from fake_llm import FakeLLM

        transport = FakeLLM().transport()
        settings = settings.__class__(base_url="http://fake.local/v1", api_key="k", model="fake-model", mini_model="fake-model")
    # One request at a time and no client retries: a 429 is waited out once here, a second stops the run.
    settings = dataclasses.replace(settings, max_retries=0, retry_budget_s=0.0)
    llm = LLMClient(settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=1, transport=transport)
    results: list[dict] = []
    throttled = 0
    try:
        for name, (body, defect) in VARIANTS.items():
            for n in range(args.repeats):
                messages = render("book/reviewer", values(body), root=args.prompts)
                for attempt in (1, 2):
                    try:
                        review = await llm.structured(
                            messages, SectionReview, label="bench.math_review", temperature=0.1, reasoning_effort=args.effort,
                        )
                        break
                    except openai.RateLimitError:
                        throttled += 1
                        if attempt == 2:
                            raise Stop(f"429 twice on {name} #{n}") from None
                        await asyncio.sleep(args.wait)
                raw, caught = classify(name, review.issues)
                results.append({"variant": name, "defect": defect, "repeat": n, "raw_latex": raw, "caught": caught,
                                "ok_to_keep": review.ok_to_keep, "issues": [i.model_dump() for i in review.issues]})
    except Stop as stop:
        print(f"STOPPED: {stop}")
    finally:
        await llm.aclose()
        if args.out:
            Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"prompts: {args.prompts}\nmodel: {settings.model}, reviewer effort: {args.effort}, 429s: {throttled}\n")
    print("| variant | real defect | reviews | calls the math raw LaTeX | names the seeded defect |\n|---|---|---:|---:|---:|")
    for name, (_body, defect) in VARIANTS.items():
        rows = [r for r in results if r["variant"] == name]
        named = sum(r["caught"] for r in rows) if defect else "-"
        print(f"| {name} | {'yes' if defect else 'no'} | {len(rows)} | {sum(r['raw_latex'] for r in rows)} | {named} |")


if __name__ == "__main__":
    asyncio.run(main())
