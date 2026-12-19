"""Output-language benchmark: does a writer model answer in the book's language?

Replays the engine's real section-writer prompt (`book/writer`, rendered by
`WRITER.messages` as the pipeline does, sent through `engine.llm.client.LLMClient` with the
production structured-output ladder) for a Czech book whose retrieved excerpts
are English - the product's main use - and counts the sections that come back
in another language. Cheaper and more controlled than full engine runs:

    python scripts/bench_language.py --models qwen3.8-flash-next@none,gpt-oss-120b@low
    python scripts/bench_language.py --models qwen3.8-flash-next@none --variants cs_outline,en_outline --repeat 2

Variants (`--variants`, comma list):
    cs_outline    the outline (book, section titles and summaries) is Czech - a book planned in Czech
    en_outline    the outline is English - an imported or English-planned outline for a Czech book
    temp07        cs_outline at temperature 0.7 (the polish benchmark's setting)

Each request uses real English excerpts from `input/bench/*/kb` in the
engine's context format. Output: `report.md` + `report.json` under `--out`
(default `output/bench/language-<timestamp>/`): per model and variant, how many
sections came back in the wrong language, with the detected language of each.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.config import LLMSettings  # noqa: E402
from engine.events import MemorySink  # noqa: E402
from engine.llm.client import LLMClient  # noqa: E402
from engine.llm.usage import UsageLedger  # noqa: E402
from engine.pipeline.book import WRITER  # noqa: E402
from engine.retrieval.context import format_context  # noqa: E402
from engine.retrieval.types import RetrievalItem  # noqa: E402
from engine.agents.models import SectionDraft  # noqa: E402
from engine.spec.language import detect_language, language_name  # noqa: E402

SOURCES = {
    "genai": REPO_ROOT / "input/bench/cs_book/kb/genai-teaching-guide/genai_teaching_guide.md",
    "engine": REPO_ROOT / "input/bench/en_book/kb/mechanical-computing/analytical_engine.md",
}
BOOKS = {
    "genai": {
        "cs": ("Generativní AI ve výuce", "Příručka pro vyučující vysokých škol o tom, jak generativní AI funguje a jak ji odpovědně používat ve výuce."),
        "en": ("Generative AI in Teaching", "A handbook for university teachers on how generative AI works and how to use it responsibly in teaching."),
        "readers": "vyučující vysokých škol",
    },
    "engine": {
        "cs": ("Jak vznikaly počítače", "Úvodní kniha o dějinách výpočetní techniky od mechanických kalkulátorů po program uložený v paměti."),
        "en": ("How Computers Came to Be", "An introductory book on the history of computing from mechanical calculators to the stored program."),
        "readers": "studenti prvního ročníku informatiky",
    },
}
# (source, Czech title, Czech summary, English title, English summary, excerpt keywords)
SECTIONS = [
    ("genai", "Jak fungují velké jazykové modely", "Princip predikce dalšího tokenu, trénovací data a proč model zní přesvědčivě.",
     "How large language models work", "Next-token prediction, training data and why the model sounds convincing.", "token predict train"),
    ("genai", "Halucinace a další limity", "Halucinace, zkreslení v datech a datum uzávěrky znalostí; co z toho plyne pro výuku.",
     "Hallucinations and other limits", "Hallucinations, bias in the data and the knowledge cut-off; what follows for teaching.", "hallucinat bias cut-off"),
    ("genai", "Psaní zadání pro AI", "Struktura dobrého promptu, příklady a role; jak promptovat při přípravě výuky.",
     "Writing prompts for AI", "The structure of a good prompt, examples and roles; prompting when preparing teaching.", "prompt example role"),
    ("engine", "Analytický stroj Charlese Babbage", "Mlýn, sklad a děrné štítky: architektura analytického stroje.",
     "Charles Babbage's Analytical Engine", "The mill, the store and punched cards: the architecture of the Analytical Engine.", "mill store card"),
    ("engine", "Podmíněné větvení", "Jak analytický stroj mohl měnit postup výpočtu podle mezivýsledků.",
     "Conditional branching", "How the Analytical Engine could change the course of a calculation based on intermediate results.", "condition branch"),
    ("engine", "Poznámky Ady Lovelace", "Lovelaceové poznámky, Bernoulliho čísla a myšlenka obecného stroje.",
     "Ada Lovelace's notes", "Lovelace's notes, the Bernoulli numbers and the idea of a general-purpose machine.", "lovelace note bernoulli"),
]
VARIANTS = ("cs_outline", "en_outline", "temp07")
# `--reminder native`: one more closing line, stated in the target language, on top of the
# engine's own closing line (`common/output_language`) - the experiment behind issue #223.
REMINDERS = {"none": "", "native": "{native}"}
NATIVE = {"cs": "Celý text piš česky.", "sk": "Celý text píš po slovensky.", "de": "Schreibe den gesamten Text auf Deutsch.", "en": "Write the whole text in English."}
_CITE_RE = re.compile(r"\[[^\]]*\]|`[^`]*`|\$[^$]*\$")


def excerpts(source: str, keywords: str, limit: int = 4) -> str:
    """The source's paragraphs that best match the keywords, as the engine formats context."""
    text = SOURCES[source].read_text(encoding="utf-8")
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if len(p.strip()) > 200]
    keys = keywords.split()
    ranked = sorted(paras, key=lambda p: -sum(p.casefold().count(k) for k in keys))[:limit]
    items = [
        RetrievalItem(rid=f"RID:{source}:{i}", kind="kb", source=SOURCES[source].name, loc=f"p{i}", score=1.0,
                      cite_key=f"kb_{source}_chunk_{i}", text=p)
        for i, p in enumerate(ranked)
    ]
    return format_context(items)


def writer_messages(section: tuple, outline_lang: str, language: str) -> list[dict[str, str]]:
    source, cs_title, cs_summary, en_title, en_summary, keywords = section
    book = BOOKS[source]
    title, summary = (cs_title, cs_summary) if outline_lang == "cs" else (en_title, en_summary)
    book_title, book_summary = book[outline_lang]
    siblings = [s for s in SECTIONS if s[0] == source]
    outline = "\n".join(
        f"- {(s[1] if outline_lang == 'cs' else s[3])}" + ("   <== your section" if s is section else "") for s in siblings
    )
    values = {
        "language_name": language_name(language), "book_title": book_title, "book_summary": book_summary,
        "target_readers": book["readers"], "additional_requirements": "(none)", "glossary": "(none)",
        "outline": outline, "neighbours": "(none)", "node_key": "1-1", "section_title": title,
        "section_summary": summary, "target_words": 350, "heading_rule": "Do not use headings.",
        "equation_guidance": "none", "retrieved_context": excerpts(source, keywords),
        "figures": "(none)", "figure_limit": 0,
    }
    return WRITER.messages(values)


def body_language(text: str) -> str:
    return detect_language(_CITE_RE.sub(" ", text or ""), default="?")


async def run(models: list[tuple[str, str | None]], variants: list[str], repeat: int, concurrency: int, out: Path,
              language: str, reminder: str = "none", prompt: str = "after") -> list[dict[str, Any]]:
    base_url = os.environ.get("AUTOGENBOOK_LLM_BASE_URL") or "https://openrouter.ai/api/v1"
    api_key = os.environ.get("AUTOGENBOOK_LLM_API_KEY") or os.environ.get("OPENROUTER_API_KEY")
    settings = LLMSettings(base_url=base_url, api_key=api_key, model=models[0][0], mini_model=models[0][0],
                           timeout_s=600.0, max_retries=3)
    llm = LLMClient(settings, ledger=UsageLedger(out / "llm_usage.jsonl"), sink=MemorySink(), concurrency=concurrency)
    gate = asyncio.Semaphore(concurrency)
    rows: list[dict[str, Any]] = []

    async def one(model: str, effort: str | None, variant: str, idx: int, rep: int) -> None:
        section = SECTIONS[idx]
        messages = writer_messages(section, "en" if variant == "en_outline" else "cs", language)
        if prompt == "before":  # the prompt as it was before issue #223: no closing language line
            head, _, last = messages[-1]["content"].rpartition("\n\n")
            if last.startswith("Output language:"):
                messages[-1] = {**messages[-1], "content": head}
        extra = REMINDERS[reminder].format(name=language_name(language), native=NATIVE.get(language, ""))
        if extra:
            messages[-1] = {**messages[-1], "content": messages[-1]["content"] + "\n\n" + extra}
        temperature = 0.7 if variant == "temp07" else None
        async with gate:
            started = time.perf_counter()
            try:
                draft = await llm.structured(messages, SectionDraft, label="bench.writer", model=model,
                                             temperature=temperature, reasoning_effort=effort, max_tokens=6000)
                body, error = draft.body_markdown, None
            except Exception as exc:  # noqa: BLE001 - a failed request is a row, not a crash
                body, error = "", f"{type(exc).__name__}: {str(exc)[:200]}"
        rows.append({
            "model": model, "effort": effort or "default", "variant": f"{variant}/{prompt}" + ("" if reminder == "none" else f"+{reminder}"), "section": idx, "repeat": rep,
            "language": body_language(body) if body else None, "words": len(body.split()), "error": error,
            "seconds": round(time.perf_counter() - started, 1), "head": body[:160],
        })
        (out / "rows.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")

    try:
        await asyncio.gather(*(one(m, e, v, i, r) for m, e in models for v in variants
                               for i in range(len(SECTIONS)) for r in range(repeat)))
    finally:
        await llm.aclose()
    return rows


def render_report(rows: list[dict[str, Any]], language: str) -> str:
    lines = [f"# Output-language benchmark ({datetime.now(timezone.utc).isoformat(timespec='seconds')})", "",
             f"Book language: {language}; excerpts English; prompt `book/writer` as the engine renders it.", "",
             f"| model | effort | variant | n | wrong language | failed | detected |", "|---|---|---|---:|---:|---:|---|"]
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault((r["model"], r["effort"], r["variant"]), []).append(r)
    for (model, effort, variant), rs in sorted(groups.items()):
        ok = [r for r in rs if not r["error"]]
        wrong = [r for r in ok if r["language"] != language]
        detected = ", ".join(sorted({str(r["language"]) for r in ok}))
        lines.append(f"| {model} | {effort} | {variant} | {len(ok)} | {len(wrong)} | {len(rs) - len(ok)} | {detected} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", required=True, help="model@effort comma list (@default sends no effort)")
    parser.add_argument("--variants", default="cs_outline,en_outline", help=f"comma list of {', '.join(VARIANTS)}")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--language", default="cs")
    parser.add_argument("--prompt", default="after", choices=["before", "after"],
                        help="before: drop the closing output-language line (the prompt before issue #223)")
    parser.add_argument("--reminder", default="none", choices=sorted(REMINDERS), help="extra closing reminder (experiment)")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    models = []
    for item in args.models.split(","):
        model, _, effort = item.strip().partition("@")
        models.append((model, None if effort in {"", "default"} else effort))
    variants = [v.strip() for v in args.variants.split(",") if v.strip()]
    unknown = set(variants) - set(VARIANTS)
    if unknown:
        parser.error(f"unknown variant(s): {', '.join(sorted(unknown))}")
    out = Path(args.out) if args.out else REPO_ROOT / "output" / "bench" / ("language-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    out.mkdir(parents=True, exist_ok=True)
    rows = asyncio.run(run(models, variants, args.repeat, args.concurrency, out, args.language, args.reminder, args.prompt))
    report = render_report(rows, args.language)
    (out / "report.md").write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
