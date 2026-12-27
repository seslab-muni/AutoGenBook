"""CSL-JSON items: normalisation of provider records, the fallback items
(file name, web page), and the title/name matching the resolver's
acceptance rules use.

`normalize_item` keeps the variables citeproc renders and drops provider
noise (Crossref's `reference`, `license`, `link`, `indexed`, ...): a stored
record stays small and means the same to pandoc and to citeproc-js.
"""

from __future__ import annotations

import html
import json
import re
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

from engine.bibliography.identifiers import (
    InvalidIdentifier,
    fold,
    normalize_doi,
    normalize_isbn,
)

CSL_TYPES = frozenset({
    "article", "article-journal", "article-magazine", "article-newspaper", "bill", "book", "broadcast", "chapter",
    "classic", "collection", "dataset", "document", "entry", "entry-dictionary", "entry-encyclopedia", "event",
    "figure", "graphic", "hearing", "interview", "legal_case", "legislation", "manuscript", "map", "motion_picture",
    "musical_score", "pamphlet", "paper-conference", "patent", "performance", "periodical", "personal_communication",
    "post", "post-weblog", "regulation", "report", "review", "review-book", "software", "song", "speech", "standard",
    "thesis", "treaty", "webpage",
})
# Crossref (and a few DataCite) work types -> CSL types.
_TYPE_MAP = {
    "journal-article": "article-journal", "proceedings-article": "paper-conference", "book-chapter": "chapter",
    "book-section": "chapter", "book-part": "chapter", "book-track": "chapter", "reference-entry": "entry",
    "monograph": "book", "edited-book": "book", "reference-book": "book", "book-set": "book", "proceedings": "book",
    "posted-content": "article", "report-component": "report", "report-series": "report", "dissertation": "thesis",
    "component": "document", "peer-review": "review", "journal-issue": "periodical", "journal": "periodical",
    "other": "document", "preprint": "article", "text": "document", "journalarticle": "article-journal",
    "conferencepaper": "paper-conference", "bookchapter": "chapter",
}
NAME_VARIABLES = ("author", "editor", "translator", "container-author", "collection-editor", "director", "interviewer")
DATE_VARIABLES = ("issued", "accessed", "original-date", "event-date", "available-date")
TEXT_VARIABLES = (
    "title", "title-short", "container-title", "container-title-short", "collection-title", "collection-number",
    "publisher", "publisher-place", "event-title", "event-place", "volume", "issue", "page", "number",
    "number-of-pages", "number-of-volumes", "edition", "DOI", "ISBN", "ISSN", "URL", "language", "genre", "medium",
    "section", "chapter-number", "version", "archive", "archive_location", "PMID", "PMCID", "status",
)
# Every normalised item stays within these (the API accepts no larger record
# from a user, so a resolved one always round-trips): long author lists keep
# their first names and end with `{"literal": "others"}`.
MAX_NAMES = 200
MAX_TEXT_CHARS = 2000
MAX_ITEM_BYTES = 16 * 1024
OTHERS = {"literal": "others"}
_NAME_PARTS = ("family", "given", "literal", "suffix", "dropping-particle", "non-dropping-particle")
_AFFILIATION = re.compile(r"(?i)^(?:the )?(?:university|universit[äéà]|college|school|institute|department|faculty)\b|\buniversity of\b")
_TAG_RE = re.compile(r"</?[A-Za-z][\w:.-]*(?:\s[^<>]*)?/?>")


def clean_text(value: Any) -> str:
    """Plain text: JATS/HTML tags stripped, entities decoded, whitespace
    collapsed; a list (Crossref's `title: [..]`) gives its first string."""
    if isinstance(value, (list, tuple)):
        value = next((v for v in value if isinstance(v, (str, int, float)) and str(v).strip()), "")
    if not isinstance(value, (str, int, float)):
        return ""
    text = html.unescape(_TAG_RE.sub("", str(value)))
    return re.sub(r"\s+", " ", text).strip()


def csl_type(value: Any) -> str:
    raw = str(value or "").strip()
    if raw in CSL_TYPES:
        return raw
    mapped = _TYPE_MAP.get(raw.lower().replace("_", "-")) or _TYPE_MAP.get(raw.lower().replace("-", "").replace("_", ""))
    return mapped or "document"


# DataCite's kinds of name (`nameType`), as `providers.with_datacite_name_types` puts them on a
# CSL name of a DataCite record.
PERSONAL, ORGANIZATIONAL = "Personal", "Organizational"


def _name(value: Any, *, split_literal: bool = False) -> dict[str, str] | None:
    if isinstance(value, str):
        return parse_name(value)
    if not isinstance(value, Mapping):
        return None
    name = {part: clean_text(value.get(part)) for part in _NAME_PARTS if clean_text(value.get(part))}
    kind = value.get("nameType")
    if not name.get("family") and not name.get("literal") and clean_text(value.get("name")):
        # Crossref names an organisation contributor `name` (a person has `family`).
        name["literal"] = clean_text(value.get("name"))
        kind = kind or ORGANIZATIONAL
    if split_literal and set(name) == {"literal"} and kind != ORGANIZATIONAL and re.fullmatch(r"[^,]+, [^,]+", name["literal"]):
        # Some DataCite deposits put "Family, Given" in one string. Only a provider's record is
        # read that way: a literal a person wrote (a braced BibTeX organisation, a CSL-JSON
        # export) stays one name, comma or not (issue #375). The provider's own kind of name
        # decides (issue #426); without one, the name must read like a person's.
        if kind == PERSONAL or (not _ORG_HINT.search(name["literal"]) and reads_like_person(name["literal"])):
            name = parse_name(name["literal"]) or name
    if "family" not in name and "literal" not in name:
        return None
    return name


def _date(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    out: dict[str, Any] = {}
    parts = value.get("date-parts")
    if isinstance(parts, list):
        clean_parts = []
        for part in parts[:2]:
            if not isinstance(part, list):
                continue
            numbers = []
            for item in part[:3]:
                try:
                    numbers.append(int(item))
                except (TypeError, ValueError):
                    break
            if numbers:
                clean_parts.append(numbers)
        if clean_parts:
            out["date-parts"] = clean_parts
    for key in ("literal", "raw", "season"):
        if value.get(key) not in (None, ""):
            out[key] = clean_text(value[key])
    if value.get("circa") not in (None, "", False, 0):
        # A flag in CSL; anything else a file says is reduced to it (it is stored and sent on).
        out["circa"] = True
    return out or None


def normalize_item(
    item: Mapping[str, Any], *, id: str | None = None, split_literal_names: bool = False
) -> dict[str, Any]:
    """A clean CSL-JSON item: known variables only, plain-text strings, names
    and dates in CSL shape, a CSL `type`, subtitle folded into the title,
    DOI/ISBN canonical, `id` set from the caller when given.
    `split_literal_names` (a provider's record): a literal name shaped
    "Family, Given" becomes a person."""
    out: dict[str, Any] = {"id": id if id is not None else clean_text(item.get("id")) or "item", "type": csl_type(item.get("type"))}
    for var in TEXT_VARIABLES:
        text = clean_text(item.get(var))
        if text:
            out[var] = text
    subtitle = clean_text(item.get("subtitle"))
    if subtitle and out.get("title") and fold(subtitle) not in fold(out["title"]):
        out["title"] = f"{out['title'].rstrip(' :')}: {subtitle}"
    for var in NAME_VARIABLES:
        values = item.get(var)
        names = (
            [n for n in (_name(v, split_literal=split_literal_names) for v in values if v) if n]
            if isinstance(values, list)
            else []
        )
        if any("family" in n for n in names):
            # Some deposits (AIS eLibrary) list the authors' university as a co-author.
            names = [n for n in names if not _AFFILIATION.search(n.get("literal", ""))]
        if names:
            out[var] = names
    for var in DATE_VARIABLES:
        value = _date(item.get(var))
        if value:
            out[var] = value
    # Crossref's `issued` is the earliest date (often online-first); a work
    # that has appeared in a print issue is cited with that issue's date.
    issue = item.get("journal-issue")
    printed = _date(item.get("published-print")) or (_date(issue.get("published-print")) if isinstance(issue, Mapping) else None)
    if printed and "date-parts" in printed:
        out["issued"] = printed
    if "DOI" in out:
        try:
            out["DOI"] = normalize_doi(out["DOI"])
        except InvalidIdentifier:
            del out["DOI"]
    if "ISBN" in out:
        try:
            out["ISBN"] = normalize_isbn(out["ISBN"].split(",")[0].split(" ")[0])
        except InvalidIdentifier:
            del out["ISBN"]
    if "URL" in out and not re.match(r"https?://", out["URL"]):
        del out["URL"]
    if "DOI" in out and "URL" not in out:
        out["URL"] = f"https://doi.org/{out['DOI']}"
    elif "DOI" in out and re.match(r"https?://(?:dx\.)?doi\.org/", out["URL"]):
        out["URL"] = f"https://doi.org/{out['DOI']}"
    return _bounded(out)


def item_bytes(item: Mapping[str, Any]) -> int:
    """The size of a CSL item as UTF-8 JSON, the measure of `MAX_ITEM_BYTES`."""
    return len(json.dumps(item, ensure_ascii=False).encode("utf-8"))


def _cut_names(names: list[dict[str, str]], keep: int) -> list[dict[str, str]]:
    return names[:keep] + [dict(OTHERS)]


def _bounded(item: dict[str, Any]) -> dict[str, Any]:
    """Cap name lists at `MAX_NAMES` and text at `MAX_TEXT_CHARS`, then halve
    the longest name list (and finally drop the longest text variables other
    than the title) until the item fits `MAX_ITEM_BYTES`."""
    for var in TEXT_VARIABLES:
        if var in item and len(item[var]) > MAX_TEXT_CHARS:
            item[var] = item[var][: MAX_TEXT_CHARS - 1].rstrip() + "…"
    for var in NAME_VARIABLES:
        if len(item.get(var) or ()) > MAX_NAMES:
            item[var] = _cut_names(item[var], MAX_NAMES - 1)
    while item_bytes(item) > MAX_ITEM_BYTES:
        var = max(NAME_VARIABLES, key=lambda v: len(item.get(v) or ()))
        names = item.get(var) or []
        if len(names) > 2:
            item[var] = _cut_names([n for n in names if n != OTHERS], max(1, (len(names) - 1) // 2))
            continue
        droppable = [v for v in TEXT_VARIABLES if v in item and v != "title"]
        if not droppable:
            break
        del item[max(droppable, key=lambda v: len(item[v]))]
    return item


def date_parts(year: int | str | None, month: int | None = None, day: int | None = None) -> dict[str, Any] | None:
    try:
        parts = [int(str(year).strip()[:4])]
    except (TypeError, ValueError):
        return None
    if month:
        parts.append(int(month))
        if day:
            parts.append(int(day))
    return {"date-parts": [parts]}


# ------------------------------------------------------------------ names
_ORG_HINT = re.compile(
    r"(?i)\b(university|universit[äé]|institute|institut|inc\.?|ltd\.?|llc|gmbh|corporation|corp\.?|company|"
    r"committee|association|society|council|bank|group|foundation|organi[sz]ation|ministry|agency|commission|"
    r"office|department|centre|center|school|team|consortium|forum|press|program+e|network|lab(?:oratory)?|ibm|"
    r"openai|anthropic|google|microsoft|nber|oecd|eurostat|issip|world)\b"
)


def reads_like_organisation(text: str) -> bool:
    """Whether a name reads like an institution ("... Organization", "Ministry of ...")."""
    return bool(_ORG_HINT.search(text or ""))


# Lowercase words of people's names beside `_PARTICLES` (which also decide a family name's
# particle, so they are kept apart): Dutch 't, German zu, Spanish y, Arabic al/bin, ...
_NAME_LINKS = {"'t", "zu", "zur", "zum", "y", "e", "i", "al", "el", "bin", "ibn", "bint", "des", "dei", "degli", "op", "af", "av"}
# Institution words of the languages the studio's sources come in; only the split of a provider's
# "X, Y" literal reads them (`_ORG_HINT` also decides `parse_name`, and stays as it is).
_INSTITUTION_STEM = re.compile(
    r"(?i)\b(?:univerzit|universi|instit|ústav|akadem|academ|fakult|facult|katedr|minist|úřad|"
    r"agentur|společnost|sdružení|nadace|centrum|národní|státní|česk[áéý] republik)"
)


def _name_word(word: str) -> bool:
    if word.lower() in _NAME_LINKS or _SUFFIX.match(word):
        return True
    if re.fullmatch(r"(?i)(?:d|l|al|el)['’-]\w.*", word):  # d'Alembert, al-Farabi
        word = re.split(r"['’-]", word, maxsplit=1)[1]
    first = next((ch for ch in word if ch.isalpha()), None)
    # A letter without case (CJK, Arabic, ...) cannot tell: it counts as a name word.
    return first is not None and not first.islower()


def reads_like_person(text: str) -> bool:
    """`Family, Given` whose every word is a name word: one that starts with a
    capital letter ("Novák", "J.", "Jean-Luc", "O'Neil", "al-Farabi"), a
    particle in the family name ("van der Aalst, Wil") or at the end of the
    given one ("Aalst, Wil van der"), a linking word or suffix ("van 't Hoff",
    "García y Pérez", "jr."), or a word of a script without letter case, where
    the shape cannot tell. An ordinary lowercase word ("Rada pro výzkum, vývoj
    a inovace", "Ústav ..., v. v. i."), a particle inside the given name
    ("Universidad de Chile, Facultad de Medicina") or an institution word makes
    it an organisation's name (issue #426)."""
    if "," not in text or _INSTITUTION_STEM.search(text):
        return False
    family, given = (part.split() for part in text.split(",", 1))
    if not family or not given:
        return False
    while given and given[-1].lower() in _PARTICLES:
        given = given[:-1]
    if not given or any(w.lower() in _PARTICLES for w in given):
        return False
    return all(w.lower() in _PARTICLES or _name_word(w) for w in family) and all(_name_word(w) for w in given)


_SUFFIX = re.compile(r"(?i)^(?:jr\.?|sr\.?|ii|iii|iv)$")
_PARTICLES = {"van", "von", "de", "der", "den", "da", "di", "du", "le", "la", "del", "della", "ten", "ter", "dos", "das"}


def _family_with_particle(last: str) -> dict[str, str]:
    """`van der Aalst` -> particle `van der`, family `Aalst`; capitalised
    particles (`Van Alstyne`) belong to the family, as English usage has it."""
    words = last.split(" ")
    lead = 0
    while lead < len(words) - 1 and words[lead] in _PARTICLES:
        lead += 1
    out = {"family": " ".join(words[lead:])}
    if lead:
        out["non-dropping-particle"] = " ".join(words[:lead])
    return out


def parse_name(text: str, *, organisations: bool = True) -> dict[str, str] | None:
    """One personal name in CSL form, or an organisation as `literal`.

    Forms: `Last, First`, `von Last, Jr., First`, `Last, First, Jr.`,
    `First von Last`, `First Last Jr.`. With `organisations` (free text from
    providers and the LLM) a name without a comma that reads like an
    institution, or a single word, becomes a `literal`; a `Last, First` name
    is always a person ("Press, William H.")."""
    text = re.sub(r"\s+", " ", (text or "").strip(" ,;"))
    if not text or len(text) > 200:
        return None
    suffix = ""
    if "," in text:
        parts = [p.strip() for p in text.split(",")]
        if len(parts) >= 3 and _SUFFIX.match(parts[1]):
            last, suffix, given = parts[0], parts[1], ", ".join(parts[2:])
        elif len(parts) >= 3 and _SUFFIX.match(parts[-1]):
            last, given, suffix = parts[0], ", ".join(parts[1:-1]), parts[-1]
        else:
            last, given = parts[0], ", ".join(parts[1:])
        if not last:
            return None
    else:
        if " " not in text or (organisations and _ORG_HINT.search(text)):
            return {"literal": text}
        words = text.split(" ")
        if len(words) > 2 and _SUFFIX.match(words[-1]):
            suffix, words = words[-1], words[:-1]
        split = len(words) - 1
        while split > 1 and words[split - 1].lower() in _PARTICLES:
            split -= 1
        last, given = " ".join(words[split:]), " ".join(words[:split])
    name = _family_with_particle(last)
    if given:
        name["given"] = given
    if suffix:
        name["suffix"] = suffix
    return name


def personal_families(item: Mapping[str, Any], limit: int = 3) -> list[str]:
    """Family names of the first `limit` authors (editors when there are no
    authors), skipping organisations; the organisations' names when the
    record names no person at all."""
    for var in ("author", "editor"):
        values = item.get(var)
        names = [n for n in values if isinstance(n, Mapping)] if isinstance(values, list) else []
        if not names:
            continue
        people = [clean_text(n.get("family")) for n in names if clean_text(n.get("family"))]
        if people:
            return people[:limit]
        orgs = [clean_text(n.get("literal") or n.get("name")) for n in names]
        return [o for o in orgs if o][:limit]
    return []


def first_family(item: Mapping[str, Any]) -> str:
    families = personal_families(item, 1)
    return families[0] if families else ""


def name_in_text(name: str, text: str) -> bool:
    """`name` (a surname or organisation) appears as whole words in `text`
    (case and accents ignored)."""
    needle = fold(re.sub(r"[\W_]+", " ", name)).strip()
    if len(needle) < 2:
        return False
    haystack = " " + fold(re.sub(r"[\W_]+", " ", text)) + " "
    if f" {needle} " in haystack:
        return True
    # Letter-spaced or ligature-broken author lines: compare without spaces
    # for longer names only (a short surname would match anywhere).
    compact = needle.replace(" ", "")
    return len(compact) >= 6 and compact in haystack.replace(" ", "")


# ----------------------------------------------------------------- titles
def compact_title(text: str) -> str:
    """Letters and digits only, folded: robust to the spacing and hyphen
    artefacts of PDF text (`S ERVICE I NNOVATION`, `di ffu sion`)."""
    return re.sub(r"[\W_]+", "", fold(clean_text(text)))


def title_similarity(candidate: str, item: Mapping[str, Any], *, main_title: bool = True) -> float:
    """Best SequenceMatcher ratio of `candidate` against the record's title
    (with its subtitle when separate) and, with `main_title`, its short title
    and the part before a colon. Title search acceptance passes
    `main_title=False`: a running header such as "Service-Dominant Logic" must
    not match every "Service-Dominant Logic: ..." in the index."""
    target = compact_title(candidate)
    if not target:
        return 0.0
    full = clean_text(item.get("title"))
    variants = {full}
    subtitle = clean_text(item.get("subtitle"))
    if subtitle:
        variants.add(f"{full} {subtitle}")
    if main_title:
        variants.add(clean_text(item.get("title-short")))
        if ":" in full:
            variants.add(full.split(":", 1)[0])
    best = 0.0
    for variant in variants:
        other = compact_title(variant)
        if other:
            best = max(best, SequenceMatcher(None, target, other, autojunk=False).ratio())
    return best


def title_in_text(title: str, text: str, *, min_ratio: float = 0.9, main_title: bool = True) -> bool:
    """The record title (with `main_title`, also its part before a colon)
    occurs in `text` almost verbatim: one broken spot (a hyphenation or
    ligature artefact) is tolerated."""
    haystack = compact_title(text)
    variants = [title] + ([title.split(":", 1)[0]] if main_title and ":" in title else [])
    for variant in variants:
        needle = compact_title(variant)
        if len(needle) < 12:
            continue
        if needle in haystack:
            return True
        match = SequenceMatcher(None, haystack, needle, autojunk=False).find_longest_match(0, len(haystack), 0, len(needle))
        start = max(0, match.a - match.b - 5)
        window = haystack[start : match.a - match.b + len(needle) + 5]
        if window and SequenceMatcher(None, window, needle, autojunk=False).ratio() >= min_ratio:
            return True
    return False


def years_in_text(text: str) -> set[int]:
    return {int(y) for y in re.findall(r"(?<!\d)(1[6-9]\d\d|20\d\d)(?!\d)", text or "")}


def item_year(item: Mapping[str, Any]) -> int | None:
    for var in ("issued", "published-print", "published-online", "created"):
        parts = (item.get(var) or {}).get("date-parts") if isinstance(item.get(var), Mapping) else None
        try:
            return int(parts[0][0])  # type: ignore[index]
        except (TypeError, ValueError, IndexError):
            continue
    return None


# ------------------------------------------------------------- fallbacks
def readable_stem(file_name: str) -> str:
    stem = Path(file_name).stem
    text = re.sub(r"[_]+", " ", stem)
    if " " not in text.strip() and "-" in text:
        text = text.replace("-", " ")
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    return re.sub(r"\s+", " ", text).strip() or stem


def record_from_filename(file_name: str, *, id: str) -> dict[str, Any]:
    """The fallback item when nothing better is known: a `document` titled
    after the file."""
    return {"id": id, "type": "document", "title": readable_stem(file_name)}


def webpage_record(*, id: str, title: str, url: str, accessed: date | None = None, doi: str | None = None) -> dict[str, Any]:
    """A web search hit (Tavily) as a CSL `webpage` item with the access
    date (today unless given) and the site as container."""
    accessed = accessed or date.today()
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    item: dict[str, Any] = {
        "id": id, "type": "webpage", "title": clean_text(title) or url, "URL": url,
        "accessed": {"date-parts": [[accessed.year, accessed.month, accessed.day]]},
    }
    if host:
        item["container-title"] = host
    if doi:
        try:
            item["DOI"] = normalize_doi(doi)
        except InvalidIdentifier:
            pass
    return item


def is_substantive(item: Mapping[str, Any]) -> bool:
    """A title plus at least one of author/editor or a date: worth showing
    the user as a suggestion rather than asking from scratch."""
    has_names = any(item.get(var) for var in ("author", "editor"))
    return bool(clean_text(item.get("title"))) and (has_names or bool(item.get("issued")))


def merge_names(names: Iterable[str]) -> list[dict[str, str]]:
    return [n for n in (parse_name(name) for name in names) if n]
