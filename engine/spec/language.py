"""Output-language resolution. Prompts are English; the document language is a
rendered variable: `--language` > the spec's `Language:` label > detection on
the spec text > English."""

from __future__ import annotations

import re

LANGUAGE_NAMES = {
    "cs": "Czech",
    "sk": "Slovak",
    "en": "English",
    "de": "German",
    "pl": "Polish",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "hu": "Hungarian",
    "uk": "Ukrainian",
}
_ALIASES = {
    "czech": "cs", "čeština": "cs", "cestina": "cs", "cz": "cs", "česky": "cs",
    "slovak": "sk", "slovenčina": "sk", "slovencina": "sk",
    "english": "en", "angličtina": "en", "anglictina": "en", "british english": "en", "american english": "en",
    "german": "de", "deutsch": "de", "němčina": "de",
    "polish": "pl", "french": "fr", "spanish": "es", "italian": "it",
    "portuguese": "pt", "dutch": "nl", "hungarian": "hu", "ukrainian": "uk",
}
def normalize_language(value: str | None) -> str | None:
    if not value:
        return None
    lowered = value.strip().casefold()
    if lowered not in _ALIASES:
        lowered = re.split(r"[\s_\-(]", lowered)[0]
    if lowered in LANGUAGE_NAMES:
        return lowered
    if lowered in _ALIASES:
        return _ALIASES[lowered]
    # Any other ISO 639-1 code (optionally with a region, "pt-BR"), or a
    # common ISO 639-2 code mapped to it; language_name() keeps the code.
    code = re.fullmatch(r"([a-z]{2,3})(?:[-_][a-z0-9]{2,8})*", value.strip().casefold())
    if not code:
        return None
    tag = code.group(1)
    if tag in ISO_639_2:
        return ISO_639_2[tag]
    if len(tag) == 2:
        return tag if tag in ISO_639_1 else None
    return None if tag in _NOT_LANGUAGES else tag  # ISO 639-3 (fil, yue, haw, ...)


ISO_639_1 = frozenset("""
aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv cy da de dv dz ee el en eo es
et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig ii ik io is it iu ja jv ka kg ki kj
kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv
ny oc oj om or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv sw ta te tg th ti
tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu
""".split())
ISO_639_2 = {
    "ces": "cs", "cze": "cs", "slk": "sk", "slo": "sk", "eng": "en", "deu": "de", "ger": "de", "pol": "pl",
    "fra": "fr", "fre": "fr", "spa": "es", "ita": "it", "por": "pt", "nld": "nl", "dut": "nl", "hun": "hu",
    "ukr": "uk", "rus": "ru", "jpn": "ja", "zho": "zh", "chi": "zh", "kor": "ko", "ara": "ar", "tur": "tr",
    "swe": "sv", "nor": "no", "dan": "da", "fin": "fi", "ell": "el", "gre": "el", "ron": "ro", "rum": "ro",
    "bul": "bg", "hrv": "hr", "srp": "sr", "slv": "sl", "lit": "lt", "lav": "lv", "est": "et", "heb": "he",
    "hin": "hi", "vie": "vi", "tha": "th", "ind": "id", "cat": "ca", "eus": "eu", "baq": "eu", "glg": "gl",
    "fas": "fa", "per": "fa", "isl": "is", "ice": "is", "gle": "ga", "msa": "ms", "may": "ms", "sqi": "sq",
    "alb": "sq", "mkd": "mk", "mac": "mk", "bel": "be", "kat": "ka", "geo": "ka", "hye": "hy", "arm": "hy",
    "urd": "ur", "ben": "bn", "tam": "ta", "swa": "sw", "afr": "af", "cym": "cy", "wel": "cy", "lat": "la",
}
# Three-letter tokens seen in "Language:" lines that are not languages.
_NOT_LANGUAGES = frozenset({"any", "all", "tbd", "und", "mul", "zxx", "mis", "n/a", "the", "not", "yes", "own", "auto"})


def language_name(code: str, variant: str | None = None) -> str:
    """The language as prompts name it. English names its spelling variant
    (`english_variant`): "British English" unless the variant is `US`."""
    if code == "en":
        return "American English" if variant == "US" else "British English"
    return LANGUAGE_NAMES.get(code, code)


_US_RE = re.compile(r"^(?:en[-_ ]?us\b|american\b|us english\b|english \(us\)|english \(united states\))", re.IGNORECASE)


def english_variant(raw: str | None) -> str:
    """`US` for an American English language tag or label (`en-US`,
    `American English`), else `GB` (the default spelling)."""
    return "US" if raw and _US_RE.search(raw.strip()) else "GB"


_US_FORMS_RE = re.compile(r"\b\w{3,}(?:iz(?:ation|ed|es|ing)|yz(?:ed|es|ing))\b|\b(?:color|behavior|favor|labor|center)s?\b", re.IGNORECASE)
_GB_FORMS_RE = re.compile(r"\b\w{3,}(?:is(?:ation|ed|ing)|ys(?:ed|ing))\b|\b(?:colour|behaviour|favour|labour|centre)s?\b", re.IGNORECASE)


def english_variant_of_text(text: str) -> str:
    """The spelling variant an English text already uses: `US` when American
    forms outnumber British ones, else `GB`. (`-ised`/`-ising` also end
    unrelated words - promised, rising - so they count half.)"""
    us = len(_US_FORMS_RE.findall(text))
    gb = sum(0.5 if re.search(r"is(?:ed|ing)$", m.group().lower()) else 1.0 for m in _GB_FORMS_RE.finditer(text))
    return "US" if us > gb else "GB"


def text_variant(raw: str | None, text: str) -> str:
    """A tag with a region (`en-US`, `en_GB`) decides; otherwise the text's own spelling."""
    if raw and re.search(r"[-_ ](?:us|gb|uk)\b|american|british", raw.strip(), re.IGNORECASE):
        return english_variant(raw)
    return english_variant_of_text(text)


# Stopword profiles: detection must be instant (simplemma's langdetect loads a
# dictionary per candidate language, several seconds for eight languages).
_PROFILES: dict[str, set[str]] = {
    "cs": set("a se na je že v ve to pro s z do jako ale jsou by k o které který která nebo při jak také tak jeho není být jsme byl".split()),
    "sk": set("a sa na je že v vo to pre s z do ako ale sú by k o ktoré ktorý ktorá alebo pri aj tak jeho nie byť sme bol".split()),
    "en": set("the and of to in is that for it with as on are be this by an or from which not at was were".split()),
    "de": set("der die und in den von zu das mit sich des auf für ist im dem nicht ein eine als auch es an".split()),
    "pl": set("i w na z się do nie to że jest o jak po co ale od za dla przez są być".split()),
    "fr": set("le la les de des et en un une du est que pour dans qui par pas sur au avec ce".split()),
    "es": set("el la de que y en los del se las por un para con una es al lo como más".split()),
    "it": set("il di che la e per un in una non sono del della le si con da come al dei".split()),
}
_CS_ONLY = set("ěřů")
_SK_ONLY = set("äôľĺŕ")


def detect_language(text: str, default: str = "en") -> str:
    tokens = re.findall(r"\w+", (text or "")[:20000].casefold())
    if len(tokens) < 3:
        return default
    scores = {lang: sum(1 for t in tokens if t in words) / len(tokens) for lang, words in _PROFILES.items()}
    best = max(scores, key=lambda lang: scores[lang])
    if best in {"cs", "sk"}:
        chars = set((text or "").casefold())
        if chars & _CS_ONLY and not chars & _SK_ONLY:
            best = "cs"
        elif chars & _SK_ONLY and not chars & _CS_ONLY:
            best = "sk"
    return best if scores[best] >= 0.05 else default


# Spans that are not the document's own prose: fenced and inline code, display and
# inline math, Markdown links/images and bracketed citation markers, URLs, and quoted
# text (a source's title or term keeps its language).
_NON_PROSE_RE = re.compile(
    r"```.*?```|`[^`\n]*`|\$\$.*?\$\$|\$[^$\n]+\$|!?\[[^\]\n]*\]\([^)\n]*\)|\[[^\]\n]*\]|https?://\S+"
    r"|„[^“\n]*“|“[^”\n]*”|\"[^\"\n]*\"|«[^»\n]*»",
    re.DOTALL,
)
_LETTERS_RE = re.compile(r"[^\W\d_]+")
# Lines that are never the document's own prose: block quotes, table rows, indented code,
# and list items that cite a source (reference entries, usually titles in the source's
# language). Plain list items are the document's prose unless running text says enough.
_NEVER_PROSE_LINE_RE = re.compile(r"^\s*(?:>|\|)|^(?: {4}|\t)|^\s*(?:[-*+]|\d+[.)])\s.*\[[^\]\n]+\]")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")
PROSE_MIN_WORDS = 8  # below this a stopword profile cannot tell languages apart


def _prose(text: str) -> str:
    """The prose `text` is judged by: quotes, tables, indented code and cited list
    items left out, then non-prose spans; plain list items too when the running text
    alone has enough words (an all-bullet section is judged by its bullets)."""
    lines = [line for line in (text or "").splitlines() if not _NEVER_PROSE_LINE_RE.match(line)]
    running = _NON_PROSE_RE.sub(" ", "\n".join(line for line in lines if not _LIST_ITEM_RE.match(line)))
    if len(_LETTERS_RE.findall(running)) >= PROSE_MIN_WORDS:
        return running
    return _NON_PROSE_RE.sub(" ", "\n".join(lines))


def prose_language(text: str) -> str | None:
    """The language of the prose in `text` among the stopword profiles, or None
    when it cannot be told with confidence: fewer than `PROSE_MIN_WORDS` words
    of prose, no profile reaching 6 % of the words, or a runner-up within half
    of the winner, or fewer than 3 distinct stopwords of the winner (real prose
    uses many; a repeated token is no evidence). Czech and Slovak share most stopwords, so their letters
    decide between them (`ěřů` vs `äôľĺŕ`); without either the Czech/Slovak
    winner stands."""
    prose = _prose(text)
    tokens = _LETTERS_RE.findall(prose[:20000].casefold())
    if len(tokens) < PROSE_MIN_WORDS:
        return None
    scores = {lang: sum(1 for t in tokens if t in words) / len(tokens) for lang, words in _PROFILES.items()}
    ranked = sorted(scores, key=lambda lang: scores[lang], reverse=True)
    best = ranked[0]
    runner_up = next(lang for lang in ranked[1:] if {lang, best} != {"cs", "sk"})
    if scores[best] < 0.06 or scores[runner_up] * 2 > scores[best] or len(set(tokens) & _PROFILES[best]) < 3:
        return None
    if best in {"cs", "sk"}:
        chars = set(prose.casefold())
        if chars & _CS_ONLY and not chars & _SK_ONLY:
            return "cs"
        if chars & _SK_ONLY and not chars & _CS_ONLY:
            return "sk"
    return best


# A figure placement `![caption](fig:<id>)` (engine/figures/markers.py): its caption is
# the model's own prose, though the image syntax keeps it out of `_prose`.
_FIGURE_CAPTION_RE = re.compile(r"!\[([^\]\n]*)\]\(fig:[^)\n]*\)")


def language_mismatch(text: str, expected: str) -> str | None:
    """The language `text` is confidently written in when that is not
    `expected`, else None (it matches, or the text is too short or mixed to
    tell). Czech vs Slovak counts as a mismatch only when the letters of the
    other language are present and the expected language's are not. For a
    language without a stopword profile only English counts as a mismatch.
    Figure captions are judged together on their own as well: a caption is
    too short to tip a section's prose, so an English one would pass unseen."""
    detected = _mismatch(text, expected)
    if detected is None:
        captions = [c.strip() for c in _FIGURE_CAPTION_RE.findall(text or "") if c.strip()]
        if captions:
            detected = _mismatch(". ".join(captions), expected)
    return detected


def _mismatch(text: str, expected: str) -> str | None:
    detected = prose_language(text)
    if detected is None or detected == expected:
        return None
    if expected not in _PROFILES and detected != "en":
        # Without a profile of its own, a language reads as its nearest profiled neighbour
        # (Slovenian as Czech); only drifting into English - the real failure - is told.
        return None
    if {detected, expected} == {"cs", "sk"}:
        chars = set(_prose(text).casefold())
        own, other = (_CS_ONLY, _SK_ONLY) if expected == "cs" else (_SK_ONLY, _CS_ONLY)
        if not (chars & other) or chars & own:
            return None
    return detected
