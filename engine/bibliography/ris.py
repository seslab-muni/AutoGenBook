"""RIS -> CSL-JSON, small and dependency-free, for a reference library a person exported (Zotero,
Citavi, EndNote, Mendeley all write it).

One record runs from `TY  - ` to `ER  - `; a line that is not a tag continues the previous value.
Anything unknown is dropped rather than guessed.

RIS has no marker for an organisation as author. The programs that write it put a person as
"Last, First", so a name without a comma is an organisation ("Technologická agentura České
republiky"); so is a "Last, First" whose part after the comma starts with a small letter ("Rada
pro výzkum, vývoj a inovace"): a given name does not.
"""

from __future__ import annotations

import re
from typing import Any

from engine.bibliography.csl import parse_name, reads_like_organisation
from engine.bibliography.identifiers import InvalidIdentifier, normalize_isbn

_TAG = re.compile(r"^([A-Z][A-Z0-9])  -(?: (.*))?$")
_TYPES = {
    "JOUR": "article-journal", "JFULL": "periodical", "EJOUR": "article-journal", "MGZN": "article-magazine",
    "NEWS": "article-newspaper", "BOOK": "book", "EBOOK": "book", "EDBOOK": "book", "CHAP": "chapter",
    "ECHAP": "chapter", "CONF": "paper-conference", "CPAPER": "paper-conference", "RPRT": "report",
    "THES": "thesis", "ELEC": "webpage", "WEB": "webpage", "BLOG": "post-weblog", "DATA": "dataset",
    "COMP": "software", "MAP": "map", "PAT": "patent", "STAT": "legislation", "BILL": "bill", "CASE": "legal_case",
    "LEGAL": "legislation", "UNPB": "manuscript", "MANSCPT": "manuscript", "PAMP": "pamphlet", "GEN": "document",
    "STD": "standard", "SLIDE": "speech", "VIDEO": "motion_picture", "SOUND": "song", "ENCYC": "entry-encyclopedia",
    "DICT": "entry-dictionary", "GOVDOC": "report", "SER": "book",
}
_TITLE = ("TI", "T1", "CT")
_CONTAINER = ("T2", "JF", "JO", "BT", "JA", "J2")
_AUTHORS = ("AU", "A1")
_EDITORS = ("ED", "A2")
_DATES = ("PY", "Y1", "DA")
MAX_RIS_RECORDS = 10_000


def _records(text: str, limit: int) -> list[list[tuple[str, str]]]:
    """At most `limit` records plus one (so a caller can tell there were more)."""
    records: list[list[tuple[str, str]]] = []
    current: list[tuple[str, list[str]]] | None = None
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.lstrip("\ufeff").rstrip()
        match = _TAG.match(line)
        if match is None:
            if current and line.strip():
                current[-1][1].append(line.strip())  # a continuation line
            continue
        tag, value = match.group(1), (match.group(2) or "").strip()
        if tag == "TY":
            current = [("TY", [value])]
        elif tag == "ER":
            if current:
                records.append([(t, " ".join(parts)) for t, parts in current])
                if len(records) > limit:
                    break
            current = None
        elif current is not None:
            current.append((tag, [value]))
    return records


def _first(fields: dict[str, list[str]], tags: tuple[str, ...]) -> str:
    for tag in tags:
        for value in fields.get(tag, []):
            if value:
                return value
    return ""


def _name(value: str) -> dict[str, str] | None:
    value = value.strip()
    if "," not in value:
        return {"literal": value} if value else None
    family, _, given = value.partition(",")
    given = given.strip()
    if given and given[0].isalpha() and given[0].islower() and given.split(" ")[0] not in {"van", "von", "de"}:
        return {"literal": value}
    # "World Health Organization, Regional Office for Europe" - but "Press, William H." is a person.
    if len(family.split()) > 1 and reads_like_organisation(family):
        return {"literal": value}
    return parse_name(value)


def _date(value: str) -> dict[str, Any] | None:
    """`2020`, `2020/05/17/`, `2020/05//`, `2020-05-17`, `2020///Spring`."""
    match = re.match(r"\s*(\d{4})(?:[/-](\d{1,2})?(?:[/-](\d{1,2})?)?)?", value)
    if not match:
        return None
    parts = [int(match.group(1))]
    if match.group(2) and 1 <= int(match.group(2)) <= 12:
        parts.append(int(match.group(2)))
        if match.group(3) and 1 <= int(match.group(3)) <= 31:
            parts.append(int(match.group(3)))
    return {"date-parts": [parts]}


def record_to_csl(record: list[tuple[str, str]], index: int) -> dict[str, Any]:
    fields: dict[str, list[str]] = {}
    for tag, value in record:
        fields.setdefault(tag, []).append(value)
    kind = _TYPES.get(_first(fields, ("TY",)).upper(), "document")
    item: dict[str, Any] = {"id": _first(fields, ("ID",)) or f"ris-{index + 1}", "type": kind}
    title = _first(fields, _TITLE)
    if title:
        item["title"] = title
    for var, tags in (("author", _AUTHORS), ("editor", _EDITORS)):
        names = [n for n in (_name(v) for tag in tags for v in fields.get(tag, []) if v) if n]
        if names:
            item[var] = names
    for tag in _DATES:
        issued = next((d for d in (_date(v) for v in fields.get(tag, [])) if d), None)
        if issued:
            item["issued"] = issued
            break
    accessed = next((d for d in (_date(v) for v in fields.get("Y2", [])) if d), None)
    if accessed:
        item["accessed"] = accessed
    container = _first(fields, _CONTAINER)
    if container and kind != "book":
        item["container-title"] = container
    elif container:
        item["collection-title"] = container
    simple = {"VL": "volume", "IS": "issue", "PB": "publisher", "CY": "publisher-place", "ET": "edition",
              "LA": "language", "T3": "collection-title", "M3": "genre"}
    for tag, var in simple.items():
        value = _first(fields, (tag,))
        if value and var not in item:
            item[var] = value
    start, end = _first(fields, ("SP",)), _first(fields, ("EP",))
    if start:
        item["page"] = f"{start}-{end}" if end and end != start else start
    doi = _first(fields, ("DO",))
    if doi:
        item["DOI"] = doi
    url = next((u for u in fields.get("UR", []) + fields.get("L2", []) if u.startswith(("http://", "https://"))), "")
    if url:
        item["URL"] = url.split(" ")[0]
    for number in fields.get("SN", []):
        for candidate in re.split(r"[;,\s]+", number):
            try:
                item.setdefault("ISBN", normalize_isbn(candidate))
            except InvalidIdentifier:
                if re.fullmatch(r"\d{4}-?\d{3}[\dXx]", candidate):
                    item.setdefault("ISSN", candidate)
    return item


def parse_ris(text: str, *, limit: int = MAX_RIS_RECORDS) -> list[dict[str, Any]]:
    """Every record (titled or not, at most `limit` plus one), as CSL-JSON-shaped dicts (`id`
    its `ID` tag or `ris-<n>`)."""
    return [record_to_csl(r, i) for i, r in enumerate(_records(text or "", limit))]
