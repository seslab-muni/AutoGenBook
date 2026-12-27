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

Requests: variants x repeats, one at a time (`--concurrency`). The endpoint and model are the
engine's environment (`AUTOGENBOOK_LLM_BASE_URL`, `AUTOGENBOOK_LLM_API_KEY`, `AUTOGENBOOK_LLM_MODEL`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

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
    "[kb_1] Actors integrate operant resources (knowledge, skills) with those of other actors; value is "
    "co-created and determined by the beneficiary.\n"
    "[kb_2] In the goods-dominant view, value is embedded in the output by the producer alone."
)
# An issue about the math: what it says (its description and fix), not the passage it quotes.
MATH_RE = re.compile(r"(?i)latex|math|formula|equation|notation|dollar|delimiter|\\[a-z]+")


def values(body: str) -> dict[str, str]:
    return {
        "book_title": "Service Science", "target_readers": "master's students", "glossary": "(none)",
        "neighbours": "(none)", "node_key": "2-1", "section_title": "Formalising the co-creation argument",
        "section_summary": "State the value co-creation argument formally and say what it predicts.",
        "target_words": "180", "retrieved_context": EXCERPTS, "citation_check": "all cited keys exist",
        "figures": "(none)", "section_body": body, "language_name": "English",
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--prompts", default=str(PROMPTS_DIR), help="prompt pack root (default: this checkout's)")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--concurrency", type=int, default=1)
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
    llm = LLMClient(settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=args.concurrency, transport=transport)
    gate = asyncio.Semaphore(args.concurrency)
    results: list[dict] = []

    async def one(name: str, body: str, defect: bool, n: int) -> None:
        async with gate:
            messages = render("book/reviewer", values(body), root=args.prompts)
            review = await llm.structured(messages, SectionReview, label="bench.math_review", temperature=0.1)
        about_math = [i.model_dump() for i in review.issues if MATH_RE.search(f"{i.description} {i.required_fix}")]
        results.append({"variant": name, "defect": defect, "repeat": n, "math_issues": about_math,
                        "issues": len(review.issues)})

    try:
        await asyncio.gather(*(one(name, body, defect, n) for name, (body, defect) in VARIANTS.items()
                               for n in range(args.repeats)))
    finally:
        await llm.aclose()
    flagged = Counter(r["variant"] for r in results if r["math_issues"])
    print(f"prompts: {args.prompts}\nmodel: {settings.model}\n")
    print("| variant | real defect | reviews | reviews with a math issue |\n|---|---|---:|---:|")
    for name, (_body, defect) in VARIANTS.items():
        print(f"| {name} | {'yes' if defect else 'no'} | {args.repeats} | {flagged[name]} |")
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
