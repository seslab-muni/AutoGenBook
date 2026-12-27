"""Per-schema responders for the fake LLM (`fake_llm.py`).

`respond(call)` returns a Python object that validates against the schema the
engine requested. Schemas with a registered responder get plausible,
prompt-aware content (the section writer cites the `cite_key`s it finds in the
retrieved context and writes to the requested length, the reviewer rejects a
deterministic subset of sections so the revise path is exercised, ...). Any
other schema is answered by `from_schema`, a deterministic generator that
walks the JSON schema.

Responders only read the prompt text the engine sends; they never import
engine code, so a prompt change that drops information a responder relies on
shows up as a failing test instead of being silently papered over.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable

RESPONDERS: dict[str, Callable[[Any], Any]] = {}

_CITE_KEY_RE = re.compile(r'cite_key="([^"]+)"')
_NODE_KEY_RE = re.compile(r"(?im)^\s*(?:-\s*)?node[_ ]key:\s*`?([0-9]+(?:-[0-9]+)*)`?\s*$")
_TARGET_WORDS_RE = re.compile(r"(?i)target length:\s*about\s*(\d+)\s*words")
_TITLE_RE = re.compile(r"(?im)^\s*(?:-\s*)?(?:section )?title:\s*(.+?)\s*$")


def register(name: str) -> Callable[[Callable[[Any], Any]], Callable[[Any], Any]]:
    def deco(fn: Callable[[Any], Any]) -> Callable[[Any], Any]:
        RESPONDERS[name] = fn
        return fn

    return deco


def respond(call: Any) -> Any:
    fn = RESPONDERS.get(call.schema_name or "")
    if fn is not None:
        return fn(call)
    schema = call.schema or {"type": "object", "properties": {}}
    return from_schema(schema, seed=call.schema_name or "obj", root=schema)


def plain_text(call: Any) -> str:
    """Free-text completion (no schema): a short deterministic paragraph."""
    title = first_match(_TITLE_RE, call.prompt) or "the topic"
    return f"Fake generated content about {title}. " * 3


# --------------------------------------------------------------------- helpers
def stable_int(*parts: Any) -> int:
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return int(digest[:12], 16)


def first_match(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text or "")
    return match.group(1).strip() if match else None


def node_key_of(prompt: str) -> str | None:
    return first_match(_NODE_KEY_RE, prompt)


def cite_keys_in(prompt: str) -> list[str]:
    seen: list[str] = []
    for key in _CITE_KEY_RE.findall(prompt or ""):
        if key not in seen:
            seen.append(key)
    return seen


def target_words(prompt: str, default: int = 300) -> int:
    value = first_match(_TARGET_WORDS_RE, prompt)
    return int(value) if value else default


_OUTPUT_LANGUAGE_RE = re.compile(r"Output language: ([^.\n]+)\.")
_VOCABULARY = {
    "en": (
        "the approach relies on careful reasoning about each concept and shows how it connects "
        "to practice while explaining assumptions limitations and consequences for readers who "
        "want a precise yet accessible account of the material presented in this part"
    ),
    "cs": (
        "tento přístup stojí na pečlivém promýšlení každého pojmu a ukazuje jak souvisí s praxí "
        "a zároveň vysvětluje předpoklady omezení i důsledky pro čtenáře kteří chtějí přesný a "
        "přitom srozumitelný výklad látky v této části"
    ),
}
_LEAD = {"en": "Fake generated content for {topic}, part {n}:", "cs": "Ukázkový text pro {topic}, část {n}:"}


# Outline-level strings of the fake, per output language.
_TEXT = {
    "en": {
        "chapter": "Chapter {c} of {book}", "chapter_summary": "Chapter {c} explains topic {c} step by step.",
        "section": "Topic {c}.{s}", "section_summary": "Section {s} of chapter {c}: aspect {s} of topic {c}.",
        "book_summary": "A fake book about {book}.",
        "metadata_summary": "A fake summary of the whole book written by the metadata agent.",
        "part": "{title}, part {i}", "part_summary": "Part {i} of {title}.",
        "terms": ["a term used consistently in the fake book", "the method discussed in the book"],
    },
    "cs": {
        "chapter": "Kapitola {c} knihy {book}", "chapter_summary": "Kapitola {c} vysvětluje téma {c} krok za krokem a ukazuje, jak se na ně dívat v praxi.",
        "section": "Téma {c}.{s}", "section_summary": "Oddíl {s} kapitoly {c} se věnuje tomu, jak se aspekt {s} tématu {c} projevuje v praxi.",
        "book_summary": "Ukázková kniha o tom, jak je téma {book} pro čtenáře důležité a co z něj plyne pro praxi.",
        "metadata_summary": "Ukázkové shrnutí celé knihy, které napsal agent pro metadata, aby bylo jasné, o čem kniha je.",
        "part": "{title}, část {i}", "part_summary": "Část {i} oddílu {title} se věnuje tomu, co je v této části podstatné a jak to souvisí s praxí.",
        "terms": ["pojem, který se v ukázkové knize používá stále stejně a který je pro výklad klíčový",
                  "metoda, o které se v knize mluví a na které stojí její výklad"],
    },
}


def output_language(prompt: str) -> str:
    """`cs` when the prompt's closing line asks for Czech, else `en` (the fake writes those two)."""
    match = _OUTPUT_LANGUAGE_RE.search(prompt)
    return "cs" if match and match.group(1).strip() == "Czech" else "en"


def filler_paragraphs(topic: str, words: int, *, cite: list[str], seed: str, language: str = "en") -> str:
    """Deterministic prose of about `words` words in `language` (`en` or `cs`),
    split into paragraphs of ~90 words, citing `cite` keys with the
    `[cite_key]` marker."""
    vocabulary = _VOCABULARY[language].split()
    paragraphs: list[str] = []
    produced = 0
    index = 0
    while produced < words:
        n = min(90, words - produced)
        rng = stable_int(seed, index)
        body = [vocabulary[(rng + j * 7) % len(vocabulary)] for j in range(max(n - 12, 4))]
        sentence = " ".join(body)
        lead = _LEAD[language].format(topic=topic, n=index + 1)
        text = f"{lead} {sentence}."
        if cite and index < len(cite):
            text = text[:-1] + f" [{cite[index]}]."
        paragraphs.append(text)
        produced += len(text.split())
        index += 1
    return "\n\n".join(paragraphs)


# ------------------------------------------------------ schema-driven fallback
def _resolve(schema: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        node: Any = root
        for part in ref[2:].split("/"):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        return _resolve(node, root) if isinstance(node, dict) else {}
    return schema


def from_schema(schema: dict[str, Any], *, seed: str, root: dict[str, Any], depth: int = 0) -> Any:
    schema = _resolve(schema, root)
    for key in ("anyOf", "oneOf"):
        options = schema.get(key)
        if isinstance(options, list) and options:
            non_null = [o for o in options if _resolve(o, root).get("type") != "null"]
            return from_schema((non_null or options)[0], seed=seed, root=root, depth=depth)
    if "allOf" in schema and schema["allOf"]:
        merged: dict[str, Any] = {}
        for part in schema["allOf"]:
            merged.update(_resolve(part, root))
        return from_schema(merged, seed=seed, root=root, depth=depth)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema and schema["enum"]:
        options = schema["enum"]
        return options[stable_int(seed) % len(options)]
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "null")
    if kind == "object" or (kind is None and "properties" in schema):
        out: dict[str, Any] = {}
        props = schema.get("properties") or {}
        for name, sub in props.items():
            out[name] = from_schema(sub, seed=f"{seed}.{name}", root=root, depth=depth + 1)
        return out
    if kind == "array":
        items = schema.get("items") or {"type": "string"}
        count = max(int(schema.get("minItems", 2 if depth < 3 else 1)), 1)
        if "maxItems" in schema:
            count = min(count, int(schema["maxItems"]))
        return [from_schema(items, seed=f"{seed}[{i}]", root=root, depth=depth + 1) for i in range(count)]
    if kind == "integer":
        lo = int(schema.get("minimum", 1))
        hi = int(schema.get("maximum", max(lo, 5)))
        return lo + stable_int(seed) % (hi - lo + 1)
    if kind == "number":
        lo = float(schema.get("minimum", schema.get("exclusiveMinimum", 0.0) + 0.5))
        hi = float(schema.get("maximum", lo + 2.0))
        return round(lo + (stable_int(seed) % 100) / 100.0 * (hi - lo), 1)
    if kind == "boolean":
        return stable_int(seed) % 2 == 0
    if kind == "null":
        return None
    text = f"fake {seed.split('.')[-1]} value"
    min_len = int(schema.get("minLength", 0))
    if len(text) < min_len:
        text = (text + " ") * (min_len // len(text) + 1)
    if "maxLength" in schema:
        text = text[: int(schema["maxLength"])]
    return text.strip() or "x"


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


# ------------------------------------------------------------ book responders
_SPEC_TITLE_RE = re.compile(r"(?im)^\s*(?:title|název|nazev)\s*:\s*(.+?)\s*$")
_TOTAL_PAGES_RE = re.compile(r"(?im)^Total pages:\s*([\d.]+)")
_CHAPTER_HINT_RE = re.compile(r"(?im)^Suggested number of chapters:\s*(\d+)")
_PART_PAGES_RE = re.compile(r"(?im)^-\s*(?:Pages|Slides):\s*([\d.]+)")
_PART_TITLE_RE = re.compile(r"(?im)^-\s*Title:\s*(.+?)\s*$")
_SUGGESTED_RE = re.compile(r"(?i)use about (\d+) (?:of them|slides)")
_BODY_RE = re.compile(r"<<<[\w-]*\n(.*?)\n[\w-]*>>>", re.DOTALL)
_OVERVIEW_KEY_RE = re.compile(r"(?m)^\[(\d+(?:-\d+)*)\]")
_PATCHABLE_RE = re.compile(r"Only these sections may be patched:\s*([^.\n]+)\.")
_MAX_PATCHES_RE = re.compile(r"choose at most (\d+) sections")


def _spec_title(prompt: str) -> str:
    return first_match(_SPEC_TITLE_RE, prompt) or "Fake Book"


@register("BookOutline")
def book_outline(call: Any) -> dict:
    prompt = call.prompt
    total = float(first_match(_TOTAL_PAGES_RE, prompt) or 12)
    chapters = max(3, min(4, int(first_match(_CHAPTER_HINT_RE, prompt) or 3)))
    per_chapter = round(total / chapters, 1)
    text, book = _TEXT[output_language(prompt)], _spec_title(prompt)
    out = []
    for c in range(1, chapters + 1):
        out.append({
            "title": text["chapter"].format(c=c, book=book),
            "summary": text["chapter_summary"].format(c=c),
            "n_pages": per_chapter,
            "sections": [
                {"title": text["section"].format(c=c, s=s), "summary": text["section_summary"].format(c=c, s=s),
                 "n_pages": round(per_chapter / 2, 1)}
                for s in (1, 2)
            ],
        })
    return {
        "title": book, "summary": text["book_summary"].format(book=book),
        "target_readers": "students", "additional_requirements": "", "equation_frequency_level": 2,
        "chapters": out, "redundancy_notes": ["Merged two overlapping introductory sections."],
    }


@register("ChapterPlan")
def chapter_plan(call: Any) -> dict:
    prompt = call.prompt
    total = float(first_match(_TOTAL_PAGES_RE, prompt) or 12)
    chapters = max(3, min(4, int(first_match(_CHAPTER_HINT_RE, prompt) or 3)))
    return {
        "chapters": [
            {"title": f"Planned chapter {c}", "summary": f"Chapter {c} covers topic {c}.", "n_pages": round(total / chapters, 1)}
            for c in range(1, chapters + 1)
        ],
        "redundancy_notes": [],
    }


@register("BookMetadata")
def book_metadata(call: Any) -> dict:
    return {
        "title": _spec_title(call.prompt), "summary": _TEXT[output_language(call.prompt)]["metadata_summary"],
        "target_readers": "teachers", "additional_requirements": "", "equation_frequency_level": 1,
    }


@register("SubdivisionPlan")
def subdivision_plan(call: Any) -> dict:
    prompt = call.prompt
    pages = float(first_match(_PART_PAGES_RE, prompt) or 2)
    count = int(first_match(_SUGGESTED_RE, prompt) or 2)
    title = first_match(_PART_TITLE_RE, prompt) or "Part"
    text = _TEXT[output_language(prompt)]
    return {"sections": [
        {"title": text["part"].format(title=title, i=i), "summary": text["part_summary"].format(title=title, i=i),
         "n_pages": round(pages / count, 1)}
        for i in range(1, count + 1)
    ]}


@register("Glossary")
def glossary(call: Any) -> dict:
    first, second = _TEXT[output_language(call.prompt)]["terms"]
    return {
        "terms": [{"term": "fake term", "definition": first, "note": ""},
                  {"term": "approach", "definition": second, "note": ""}],
        "notation": [{"symbol": "x", "meaning": "a variable"}],
        "audience": "Readers new to the topic.", "tone": "Clear and precise.", "conventions": ["Use SI units."],
    }


def _section_title(prompt: str) -> str:
    return first_match(re.compile(r"(?im)^-\s*Title:\s*(.+?)\s*$"), prompt) or "the section"


_EXCERPT_RE = re.compile(r'^\[[^\]\n]+\] kind=\S+ .*?cite_key="(?P<key>[^"]+)".*\n(?P<text>[^\n]+)', re.MULTILINE)


@register("QuoteSelection")
def quote_selection(call: Any) -> dict:
    """A5: the first sentence of each kb excerpt, copied verbatim, and one quote no excerpt has."""
    quotes = []
    for match in _EXCERPT_RE.finditer(call.user):
        if match.group("key").startswith("kb_"):
            sentence = re.split(r"(?<=[.!?])\s", match.group("text").strip(), maxsplit=1)[0]
            quotes.append({"key": match.group("key"), "quote": sentence, "point": "a fact"})
    if quotes:
        quotes.append({"key": quotes[0]["key"], "quote": "A sentence that no excerpt of this section contains.", "point": "x"})
    return {"quotes": quotes}


@register("SectionDraft")
def section_draft(call: Any) -> dict:
    prompt = call.prompt
    key = node_key_of(prompt) or "0"
    # A5's writer is shown quotes under their keys (`Q1 [kb_...]`), not excerpts.
    found = cite_keys_in(call.user) or re.findall(r"(?m)^Q\d+ \[([^\]]+)\]", call.user)
    cites = [k for k in found if not k.startswith("web_")][:2] + [k for k in found if k.startswith("web_")][:1]
    words = target_words(prompt)
    body = filler_paragraphs(f"{_section_title(prompt)} ({key})", words, cite=cites, seed=f"draft:{key}", language=output_language(prompt))
    figures = _offered_figures(call.user)[:1]
    for figure_id in figures:
        # Like a model: refer to the figure in the prose, place it after that paragraph.
        first, _, rest = body.partition("\n\n")
        body = f"{first} The trend is visible in [fig:{figure_id}].\n\n![The figure for this section](fig:{figure_id})\n\n{rest}".strip()
    return {
        "body_markdown": body, "summary": f"Section {key} explains {_section_title(prompt)}.", "key_terms": ["fake term"],
        "citations_used": cites, "figures_used": figures,
    }


def _offered_figures(user: str) -> list[str]:
    """Figure ids listed in the writer prompt's figure block."""
    block = user.split("Figures you may place", 1)[1] if "Figures you may place" in user else ""
    return re.findall(r"^\[fig:([A-Za-z0-9_]+)\]", block, re.MULTILINE)


def _tail_quote_of(body: str, paragraph: int) -> str:
    """A span from the body of a paragraph, after the lead-in that all the
    fake paragraphs of a section share (so no sibling resembles it)."""
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    line = paragraphs[paragraph].splitlines()[0].split(": ", 1)[-1]
    return line[:80].rsplit(" ", 1)[0] if len(line) > 80 else line


def _quote_of(body: str, paragraph: int) -> str:
    """A verbatim span (one line of at most ~100 characters, cut at a word
    boundary) of the given paragraph of `body`, as a model would copy it."""
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    if not paragraphs:
        return ""
    line = paragraphs[paragraph].splitlines()[0]
    if len(line) > 100:
        line = line[:100].rsplit(" ", 1)[0]
    return line


def quote_variant(quote: str, key: str) -> str:
    """The quote as a model might hand it back: verbatim, with a doubled space
    (whitespace level), wrapped in curly quotes or with a trailing ellipsis
    (typographic level). Deterministic per section."""
    variant = stable_int("quote-variant", key) % 4
    if variant == 1 and " " in quote:
        i = quote.index(" ", len(quote) // 2)
        return quote[:i] + "  " + quote[i + 1:]
    if variant == 2:
        return chr(0x201C) + quote + chr(0x201D)
    if variant == 3:
        return quote + chr(0x2026)
    return quote


@register("SectionReview")
def section_review(call: Any) -> dict:
    """Every issue quotes the draft. Rejected sections get a literal-replacement
    issue on their last paragraph and, for some keys, a `redundancy` issue on
    paragraph 2 that `section_revision` fixes by rewriting the quoted span (so
    its quote no longer exists in the revised text)."""
    prompt = call.prompt
    key = node_key_of(prompt) or "0"
    body = first_match(_BODY_RE, prompt) or ""
    reject = stable_int("review", key) % 3 == 0 and "(revised)" not in body
    issues = [{"type": "coverage", "severity": "major" if reject else "minor",
               "description": f"Section {key} should give one more example.", "required_fix": "Add a concrete example.",
               "quote": quote_variant(_quote_of(body, 0), key), "replace_from": "", "replace_to": ""}]
    if reject:
        quote = _quote_of(body, -1)
        issues.append({"type": "terminology", "severity": "minor", "description": f"Section {key} says 'generated' where the glossary has another term.",
                       "required_fix": "Use the glossary term.", "quote": quote, "replace_from": "generated" if "generated" in quote else "",
                       "replace_to": "produced" if "generated" in quote else ""})
        if stable_int("redundant", key) % 4 == 0 and len([p for p in body.split("\n\n") if p.strip()]) >= 3:
            issues.append({"type": "redundancy", "severity": "minor", "description": f"Section {key} repeats itself in its second paragraph.",
                           "required_fix": "Delete the repeated paragraph.", "quote": _tail_quote_of(body, 1), "replace_from": "", "replace_to": ""})
    return {"ok_to_keep": not reject, "issues": issues, "suggested_edits": [],
            "retrieval_queries": [f"example for {_section_title(prompt)}"] if reject else []}


_REVIEW_JSON_RE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)


@register("SectionVerification")
def section_verification(call: Any) -> dict:
    """Every previous issue is fixed, except that for every second rejected
    key the first serious issue survives the first revision (one more round)."""
    prompt = call.prompt
    key = node_key_of(prompt) or "0"
    bodies = _BODY_RE.findall(prompt)
    body = bodies[-1] if bodies else ""  # the revised text is the last block
    match = _REVIEW_JSON_RE.search(prompt)
    previous = json.loads(match.group(1)) if match else []
    keep = stable_int("verify", key) % 2 == 0 and body.count("(revised)") == 1
    checks = []
    for issue in previous:
        unfixed = keep and issue.get("severity") in {"major", "critical"}
        keep = keep and not unfixed
        checks.append({"id": issue.get("id"), "fixed": not unfixed, "quote": _quote_of(body, 0) if unfixed else "",
                       "note": "The example is still missing." if unfixed else ""})
    return {"checks": checks, "new_issues": [], "retrieval_queries": []}


_SUPPORT_CLAIM_RE = re.compile(r"^(\d+)\. Claim: (.*)\n   Cites: (.*)$", re.MULTILINE)
UNSUPPORTED_MARK = "UNSUPPORTED-CLAIM"  # a claim with this word is judged unsupported by every excerpt


@register("CitationSupport")
def citation_support(call: Any) -> dict:
    """Per claim and cited excerpt: unsupported when the claim carries
    `UNSUPPORTED_MARK`, else supported (the fake writer's filler cites keys
    for prose that shares nothing with their excerpts)."""
    verdicts = []
    for number, claim, cites in _SUPPORT_CLAIM_RE.findall(call.prompt):
        for label in (c.strip() for c in cites.split(",")):
            unsupported = UNSUPPORTED_MARK in claim
            verdicts.append({
                "claim": int(number), "excerpt": label, "verdict": "unsupported" if unsupported else "supported",
                "reason": "The excerpt is about something else." if unsupported else "",
            })
    return {"verdicts": verdicts}


@register("SectionRevision")
def section_revision(call: Any) -> dict:
    """Appends an example; rewrites the span a `redundancy` issue quotes;
    drops the citation from the sentence an `unsupported_citation` issue quotes."""
    prompt = call.prompt
    bodies = _BODY_RE.findall(prompt)
    body = bodies[-1] if bodies else ""
    match = _REVIEW_JSON_RE.search(prompt)
    if match:
        try:
            review = json.loads(match.group(1))
        except ValueError:
            review = {}
        for issue in review.get("issues", []):
            quote = issue.get("quote") or ""
            if issue.get("type") == "redundancy" and quote:
                body = body.replace(quote, "This sentence was rewritten to remove the repetition.")
            elif issue.get("type") == "unsupported_citation" and quote:  # the fix: drop the citation
                body = body.replace(quote, re.sub(r" ?\[kb_[^\]]+\]", "", quote))
    return {"body_markdown": body.rstrip() + "\n\nFake generated content (revised) with the example the review asked for.",
            "summary": "Revised section.", "changes_made": ["added an example"]}


_NUMBERED_RE = re.compile(r"^\[(\d+)\] ", re.MULTILINE)


@register("TargetedRevision")
def targeted_revision(call: Any) -> dict:
    """The targeted twin of `section_revision`: inserts the example paragraph
    after the last one and rewrites the span a `redundancy` issue quotes."""
    prompt = call.prompt
    bodies = _BODY_RE.findall(prompt)
    body = bodies[-1] if bodies else ""
    numbers = [int(n) for n in _NUMBERED_RE.findall(body)]
    paragraphs = re.split(r"\n\n(?=\[\d+\] )", body)
    operations = [{"op": "insert_after", "p": numbers[-1] if numbers else 0,
                   "text": "Fake generated content (revised) with the example the review asked for."}]
    match = _REVIEW_JSON_RE.search(prompt)
    review = json.loads(match.group(1)) if match else {}
    for issue in review.get("issues", []):
        quote = issue.get("quote") or ""
        if issue.get("type") != "redundancy" or not quote:
            continue
        # The paragraphs are masked: a citation in the quote is a token there.
        find = quote.split("[", 1)[0].strip()
        for number, paragraph in zip(numbers, paragraphs):
            if find and find in paragraph:  # every occurrence, as the whole-text fake reviser does
                text = paragraph.split("] ", 1)[1].replace(find, "This sentence was rewritten to remove the repetition.")
                operations.append({"op": "rewrite", "p": number, "text": text})
    return {"operations": operations, "summary": "Revised section.", "changes_made": ["added an example"]}


@register("RangeRevision")
def range_revision(call: Any) -> dict:
    """The selected passage (the last `<<<...>>>` block) with one sentence added."""
    bodies = _BODY_RE.findall(call.prompt)
    passage = bodies[-1] if bodies else ""
    return {"replacement_markdown": passage.rstrip() + " An added proof sentence (revised).",
            "summary": "Extended the passage.", "changes_made": ["added a proof sentence"]}


_PARAGRAPH_RE = re.compile(r"(?m)^\[(\d+)\] (.*)$")


@register("CopyEdits")
def copy_edits(call: Any) -> dict:
    """Fixes the fake typo `teh` (the generated text has none, so runs stay
    unchanged unless a test plants one)."""
    edits = []
    for number, paragraph in _PARAGRAPH_RE.findall(call.user):
        for match in re.finditer(r"\b\w+ teh \w+\b", paragraph):
            edits.append({"p": int(number), "find": match.group(), "replace": match.group().replace(" teh ", " the "), "type": "spelling"})
    return {"edits": edits}


@register("LengthAdjustment")
def length_adjustment(call: Any) -> dict:
    prompt = call.prompt
    key = node_key_of(prompt) or first_match(re.compile(r"(?m)^Section ([0-9-]+):"), prompt) or "0"
    words = int(first_match(re.compile(r"to about (\d+) words"), prompt) or 300)
    bodies = _BODY_RE.findall(prompt)
    cites = cite_keys_in(call.user) or re.findall(r"\[(kb_[^\]\s;]+)\]", bodies[-1] if bodies else "")[:2]
    return {"body_markdown": filler_paragraphs(f"section {key} (length adjusted)", words, cite=cites[:2], seed=f"len:{key}",
                                               language=output_language(prompt))}


@register("ConsistencyReport")
def consistency_report(call: Any) -> dict:
    prompt = call.prompt
    keys = _OVERVIEW_KEY_RE.findall(prompt)
    patchable_text = first_match(_PATCHABLE_RE, prompt) or ""
    patchable = [k.strip() for k in patchable_text.split(",") if k.strip() and k.strip() != "(none)"]
    max_patches = int(first_match(_MAX_PATCHES_RE, prompt) or 0)
    findings = []
    if len(keys) >= 2:
        findings.append({"type": "duplicated_coverage", "severity": "minor", "node_keys": keys[:2],
                         "description": f"Sections {keys[0]} and {keys[1]} both introduce the approach.",
                         "required_fix": f"Keep the introduction in {keys[0]} and refer back to it in {keys[1]}."})
        findings.append({"type": "terminology", "severity": "minor", "node_keys": [keys[-1]],
                         "description": f"Section {keys[-1]} uses a synonym instead of the glossary term.", "required_fix": "Use 'fake term'."})
    patches = [{"node_key": k, "instructions": "Refer back to the earlier introduction instead of repeating it."} for k in patchable[:max_patches] if k in keys[:2]]
    return {"findings": findings, "patches": patches}


_DIGEST_SECTION_RE = re.compile(r"^\[(?P<key>[0-9]+(?:-[0-9]+)*)\] [^\n]*\n<<<\n(?P<text>.*?)\n>>>", re.MULTILINE | re.DOTALL)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
DIGEST_INVENTED_TERM = "invented term"  # its quote stands in no section: the engine drops it


@register("ChapterDigest")
def chapter_digest(call: Any) -> dict:
    """A summary sentence and a key term per section, each quoting the section's
    first sentence verbatim; one more term whose quote no section has. The term
    is a long word of that sentence; a term other chapters define keeps their
    definition, as the prompt asks."""
    defined_block = call.user.split("Terms other chapters already define:", 1)[-1].split("Sections of the chapter", 1)[0]
    defined = dict(
        line[2:].split(": ", 1) for line in defined_block.strip().splitlines() if line.startswith("- ") and ": " in line
    )
    summary, terms = [], []
    for match in _DIGEST_SECTION_RE.finditer(call.user):
        first = _SENTENCE_END_RE.split(match.group("text").strip(), maxsplit=1)[0]
        summary.append({"text": f"In short: {first}", "section": match.group("key"), "quote": first})
        words = [w.strip(".,;:()") for w in first.split() if len(w.strip(".,;:()")) >= 7 and w.isalpha()]
        if words:
            term = words[stable_int(match.group("key")) % len(words)].lower()
            definition = defined.get(term) or f"What the section calls {term}: {first}"
            terms.append({"term": term, "definition": definition, "section": match.group("key"), "quote": first})
    if summary:
        terms.append({"term": DIGEST_INVENTED_TERM, "definition": "Something the chapter never says.",
                      "section": summary[0]["section"], "quote": "A sentence no section of this chapter contains at all."})
    return {"summary": summary, "terms": terms}


# ----------------------------------------------------------- paper responders
@register("PaperOutline")
def paper_outline(call: Any) -> dict:
    prompt = call.prompt
    total = float(first_match(_TOTAL_PAGES_RE, prompt) or 6)
    roles = ["introduction", "method", "results", "discussion", "conclusion"]
    per = round(total / len(roles), 1)
    return {
        "title": _spec_title(prompt),
        "abstract_draft": "A fake provisional abstract.",
        "keywords": ["history of computing", "stored program"],
        "contributions": ["a fake contribution", "another fake contribution"],
        "sections": [{"title": f"{role.replace('_', ' ').title()}", "role": role,
                      "summary": f"The {role} section of the fake paper.", "n_pages": per} for role in roles],
    }


@register("RelatedWorkPlan")
def related_work_plan(call: Any) -> dict:
    found = cite_keys_in(call.user)
    keys = [k for k in found if not k.startswith("web_")][:2] + [k for k in found if k.startswith("web_")][:2]
    return {
        "entries": [{"cite_key": k, "relation": "background", "summary": f"Source {i + 1} gives background."} for i, k in enumerate(keys)],
        "positioning_statement": "This fake paper builds on the listed sources.",
        "gaps": ["a gap the fake paper fills"],
    }


@register("PaperAbstract")
def paper_abstract(call: Any) -> dict:
    return {"abstract": "Fake generated content: this paper summarises its sections without new claims.", "keywords": ["fake", "paper"]}


@register("BibEntry")
def bib_entry(call: Any) -> dict:
    name = first_match(re.compile(r"(?m)^File name:\s*(.+?)\s*$"), call.prompt) or "source"
    stem = name.rsplit(".", 1)[0].replace("_", " ").title()
    return {"entry_type": "report", "title": stem, "authors": ["Benchmark, Corpus"], "year": "2026", "venue": "", "publisher": "AutoGenBook", "url": "", "doi": ""}


# ------------------------------------------------------------- presentation
_TARGET_SLIDES_RE = re.compile(r"About (\d+) slides in total")
_SLIDE_INDEX_RE = re.compile(r"(?m)^Slide (\d+): (.+)$")


@register("PresentationOutline")
def presentation_outline(call: Any) -> dict:
    prompt = call.prompt
    target = int(first_match(_TARGET_SLIDES_RE, prompt) or 5)
    titles = ["Motivation", "Mechanical engines", "Programs on cards", "Stored programs", "Take-aways"][: max(3, min(5, target))]
    slides = [{"title": t, "summary": f"The fake slide about {t.lower()}.", "n_slides": 1} for t in titles]
    slides[2]["n_slides"] = 2  # one block of two slides: exercises subdivision
    return {"title": _spec_title(prompt), "summary": "A fake talk in a few slides.", "audience": "students",
            "duration_minutes": 10, "style_guidance": "Plain and visual.", "slides": slides}


@register("SlideDraft")
def slide_draft(call: Any) -> dict:
    prompt = call.prompt
    key = node_key_of(prompt) or "0"
    title = _section_title(prompt)
    found = cite_keys_in(call.user)
    cites = [k for k in found if not k.startswith("web_")][:2]
    bullets = [f"- Fake point {i} about {title} ({key})" for i in range(1, 4)]
    for i, cite in enumerate(cites):
        bullets[i] += f" [{cite}]"
    bullets.append(f"- **Key idea:** fake summary line for {key}")
    return {"body_markdown": "\n".join(bullets), "summary": f"Slide {key} presents {title}.", "citations_used": cites}


@register("SlideNarration")
def slide_narration(call: Any) -> dict:
    match = _SLIDE_INDEX_RE.search(call.user)
    index, title = (match.group(1), match.group(2).strip()) if match else ("0", "the slide")
    return {"narration": f"Fake narration for slide {index}, {title}. It explains the points in plain spoken words for the audience."}


@register("AltText")
def alt_text(call: Any) -> dict:
    """A text alternative opening the way the prompt forbids ("Image of"), with a quote mark: the
    engine cleans both away."""
    caption = first_match(re.compile(r"Caption printed under the picture: (.+)"), call.user) or "it"
    return {"alt": f'"Image of three boxes joined by arrows, left to right, beside {caption.strip().rstrip(".")}."'}


@register("FigureDescription")
def figure_description(call: Any) -> dict:
    caption = first_match(re.compile(r"Caption: (.+)"), call.user) or "a picture"
    return {
        "kind": "diagram",
        "description": f"A diagram showing {caption.strip().rstrip('.')}. Boxes are connected by arrows.",
        "useful": True,
    }
