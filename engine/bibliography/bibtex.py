"""BibTeX -> CSL-JSON, small and dependency-free, for a user's pasted entry.

Handles `{...}`/`"..."`/bare values, nested braces, `#` concatenation,
`@string` macros and month abbreviations, the common LaTeX accent commands,
`and`-separated names (`Last, First`, `First Last`, `{Braced Org}`), and the
usual entry types. Anything unknown is dropped rather than guessed.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from engine.bibliography.csl import parse_name

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_TYPES = {
    "article": "article-journal", "book": "book", "booklet": "pamphlet", "inbook": "chapter", "incollection": "chapter",
    "inproceedings": "paper-conference", "conference": "paper-conference", "proceedings": "book", "manual": "report",
    "techreport": "report", "report": "report", "phdthesis": "thesis", "mastersthesis": "thesis", "thesis": "thesis",
    "unpublished": "manuscript", "online": "webpage", "electronic": "webpage", "www": "webpage", "misc": "document",
    "dataset": "dataset", "software": "software",
}
_ACCENTS = {"'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308", "~": "\u0303", "=": "\u0304", ".": "\u0307",
            "u": "\u0306", "v": "\u030c", "H": "\u030b", "c": "\u0327", "k": "\u0328", "r": "\u030a"}
_SYMBOLS = {"ss": "ß", "ae": "æ", "AE": "Æ", "oe": "œ", "OE": "Œ", "o": "ø", "O": "Ø", "l": "ł", "L": "Ł", "aa": "å",
            "AA": "Å", "i": "ı", "&": "&", "%": "%", "$": "$", "#": "#", "_": "_", "textendash": "–", "textemdash": "—"}


_GREEK = {name: chr(code) for name, code in (
    ("alpha", 0x3B1), ("beta", 0x3B2), ("gamma", 0x3B3), ("delta", 0x3B4), ("epsilon", 0x3B5), ("zeta", 0x3B6),
    ("eta", 0x3B7), ("theta", 0x3B8), ("iota", 0x3B9), ("kappa", 0x3BA), ("lambda", 0x3BB), ("mu", 0x3BC),
    ("nu", 0x3BD), ("xi", 0x3BE), ("pi", 0x3C0), ("rho", 0x3C1), ("sigma", 0x3C3), ("tau", 0x3C4),
    ("phi", 0x3C6), ("chi", 0x3C7), ("psi", 0x3C8), ("omega", 0x3C9), ("Gamma", 0x393), ("Delta", 0x394),
    ("Theta", 0x398), ("Lambda", 0x39B), ("Pi", 0x3A0), ("Sigma", 0x3A3), ("Phi", 0x3A6), ("Psi", 0x3A8),
    ("Omega", 0x3A9), ("infty", 0x221E), ("times", 0xD7), ("pm", 0xB1), ("leq", 0x2264), ("geq", 0x2265),
)}
_MATH = re.compile(r"(?<!\\)\$([^$]{1,200})\$")


def _math_to_text(match: re.Match[str]) -> str:
    """Inline math as readable text: Greek letters and a few symbols to
    Unicode, other commands by name, braces dropped (`$O(n^{2})$` -> `O(n^2)`)."""
    body = re.sub(r"\\([A-Za-z]+)\s*", lambda m: _GREEK.get(m.group(1), m.group(1)), match.group(1))
    return body.replace("{", "").replace("}", "")


def latex_to_text(value: str) -> str:
    """LaTeX accents and a few symbols to Unicode, inline math to readable
    text; braces and remaining commands removed (their arguments kept)."""
    text = _MATH.sub(_math_to_text, value)
    text = re.sub(r"\\([" + re.escape("'`^\"~=.") + r"])\s*\{?\\?([A-Za-z])\}?", lambda m: _accent(m.group(1), m.group(2)), text)
    text = re.sub(r"\\([uvHckr])\s*\{\\?([A-Za-z])\}", lambda m: _accent(m.group(1), m.group(2)), text)
    text = re.sub(r"\\([uvHckr]) ([A-Za-z])", lambda m: _accent(m.group(1), m.group(2)), text)
    text = re.sub(r"\\(ss|ae|AE|oe|OE|aa|AA|o|O|l|L|i|textendash|textemdash)(?![A-Za-z])\s?", lambda m: _SYMBOLS[m.group(1)], text)
    text = re.sub(r"\\([&%$#_])", lambda m: m.group(1), text)
    text = text.replace("---", "—").replace("--", "–").replace("~", "\u00a0")
    text = re.sub(r"\\[A-Za-z]+\*?\s*", "", text)  # \emph{x} -> {x}, \textit{x} -> {x}
    text = text.replace("{", "").replace("}", "")
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", text)).strip()


def _accent(command: str, letter: str) -> str:
    return unicodedata.normalize("NFC", letter + _ACCENTS[command])


_ENTRY = re.compile(r"@[ \t\r\n]*([A-Za-z]+)[ \t\r\n]*([{(])")
_BARE = re.compile(r"[^\s,#})]+")
MAX_BIBTEX_CHARS = 64 * 1024


# The longest a field may grow by `@string` macros and `#` concatenation (a few nested macros
# would otherwise expand to gigabytes), and how many `#`-joined parts it may have.
MAX_FIELD_CHARS = 64 * 1024
MAX_FIELD_PARTS = 256
_NEXT_ENTRY = re.compile(r"\n[ \t]*@")


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.macros: dict[str, str] = {m: str(i) for m, i in _MONTHS.items()}
        self.unreadable = 0
        """Entries skipped because they could not be read (the reading goes on at the next one)."""

    def entries(self, limit: int | None = None) -> list[tuple[str, str, dict[str, str]]]:
        """Every entry, at most `limit` (the reading stops after one more, so a caller can tell
        that there were more; so does it after `limit` unreadable ones).

        An entry is read only up to the next line that starts with `@` (the next entry): a
        brace left open cannot make one entry read the rest of the file, and the reading goes
        on there."""
        full = self.text
        out: list[tuple[str, str, dict[str, str]]] = []
        position = 0
        while limit is None or (len(out) <= limit and self.unreadable <= limit):
            match = _ENTRY.search(full, position)
            if match is None:
                break
            kind = match.group(1).lower()
            following = _NEXT_ENTRY.search(full, match.end())
            end = following.start() + 1 if following is not None else len(full)
            close = "}" if match.group(2) == "{" else ")"
            self.text, self.pos = full[match.start() : end], match.end() - match.start()
            try:
                if kind == "string":
                    name, value = self._field()
                    self.macros[name] = value
                    self._skip_to(close)
                elif kind in {"comment", "preamble"}:
                    self._skip_balanced(close)
                else:
                    key = self._until(",").strip()
                    self.pos += 1
                    fields = self._fields(close)
                    out.append((kind, key, fields))
            except (IndexError, ValueError):
                if kind not in {"string", "comment", "preamble"}:
                    self.unreadable += 1
            position = end
        self.text = full
        return out

    def _ws(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def _until(self, chars: str) -> str:
        start = self.pos
        while self.text[self.pos] not in chars:
            self.pos += 1
        return self.text[start : self.pos]

    def _skip_to(self, close: str) -> None:
        self._ws()
        if self.text[self.pos] == close:
            self.pos += 1

    def _skip_balanced(self, close: str) -> None:
        depth = 1
        while depth:
            ch = self.text[self.pos]
            depth += 1 if ch in "{(" else -1 if ch in "})" else 0
            self.pos += 1

    def _fields(self, close: str) -> dict[str, str]:
        fields: dict[str, str] = {}
        while True:
            self._ws()
            if self.text[self.pos] == close:
                self.pos += 1
                return fields
            if self.text[self.pos] == ",":
                self.pos += 1
                continue
            name, value = self._field()
            fields[name] = value

    def _field(self) -> tuple[str, str]:
        self._ws()
        name = self._until("=").strip().lower()
        if not re.fullmatch(r"[a-z][\w:.+-]*", name):
            raise ValueError(f"bad field name {name!r}")
        self.pos += 1
        parts: list[str] = []
        length = 0
        while True:
            self._ws()
            ch = self.text[self.pos]
            if ch == "{":
                parts.append(self._braced())
            elif ch == '"':
                parts.append(self._quoted())
            else:
                token = _BARE.match(self.text, self.pos)
                if not token:
                    raise ValueError("missing value")
                self.pos = token.end()
                word = token.group(0)
                parts.append(self.macros.get(word.lower(), word))
            length += len(parts[-1])
            if length > MAX_FIELD_CHARS or len(parts) > MAX_FIELD_PARTS:
                raise ValueError(f"field {name!r} too long")
            self._ws()
            if self.text[self.pos] == "#":
                self.pos += 1
                continue
            return name, "".join(parts)

    def _braced(self) -> str:
        depth, start = 0, self.pos
        while True:
            ch = self.text[self.pos]
            if ch == "\\":
                self.pos += 2
                continue
            depth += 1 if ch == "{" else -1 if ch == "}" else 0
            self.pos += 1
            if depth == 0:
                return self.text[start + 1 : self.pos - 1]

    def _quoted(self) -> str:
        self.pos += 1
        start, depth = self.pos, 0
        while True:
            ch = self.text[self.pos]
            if ch == "\\":
                self.pos += 2
                continue
            if ch == '"' and depth == 0:
                self.pos += 1
                return self.text[start : self.pos - 1]
            depth += 1 if ch == "{" else -1 if ch == "}" else 0
            self.pos += 1


def _names(value: str) -> list[dict[str, str]]:
    names: list[dict[str, str]] = []
    for raw in _split_and(value):
        raw = raw.strip()
        if raw.startswith("{") and raw.endswith("}") and _balanced(raw[1:-1]):
            names.append({"literal": latex_to_text(raw[1:-1])})
            continue
        if raw.lower() == "others":
            continue
        name = parse_name(latex_to_text(raw), organisations=False)  # BibTeX marks organisations with braces
        if name:
            names.append(name)
    return names


def _balanced(text: str) -> bool:
    depth = 0
    for ch in text:
        depth += 1 if ch == "{" else -1 if ch == "}" else 0
        if depth < 0:
            return False
    return depth == 0


_AND = re.compile(r"\s+and\s+", re.IGNORECASE)


def _split_and(value: str) -> list[str]:
    """Split on `and` between whitespace (line breaks included) at brace
    depth 0, so `{Barnes and Noble}` stays one name."""
    depths, depth = [], 0
    for ch in value:
        depths.append(depth)
        depth += 1 if ch == "{" else -1 if ch == "}" else 0
    parts, start = [], 0
    for match in _AND.finditer(value):
        if depths[match.start()] == 0:
            parts.append(value[start : match.start()])
            start = match.end()
    parts.append(value[start:])
    return [p for p in (p.strip() for p in parts) if p]


def _date(fields: dict[str, str], key_date: str, key_year: str | None = None) -> dict[str, Any] | None:
    raw = fields.get(key_date, "")
    match = re.match(r"\s*(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", raw)
    if match:
        return {"date-parts": [[int(g) for g in match.groups() if g]]}
    if key_year and re.search(r"\d{4}", fields.get(key_year, "")):
        parts = [int(re.search(r"\d{4}", fields[key_year]).group(0))]  # type: ignore[union-attr]
        month = fields.get("month", "").strip().lower()[:3]
        if month.isdigit() and 1 <= int(month) <= 12:
            parts.append(int(month))
        elif month in _MONTHS:
            parts.append(_MONTHS[month])
        return {"date-parts": [parts]}
    return None


def entry_to_csl(kind: str, key: str, fields: dict[str, str]) -> dict[str, Any]:
    ctype = _TYPES.get(kind, "document")
    # Identifiers and URLs are taken verbatim (LaTeX's `~` or `\_` mean
    # something else there); everything else is LaTeX text.
    verbatim = {"url", "doi", "isbn", "issn"}
    text = {
        name: re.sub(r"\\([_%&#~])", r"\1", value).replace("{", "").replace("}", "").strip() if name in verbatim else latex_to_text(value)
        for name, value in fields.items()
    }
    item: dict[str, Any] = {"id": key, "type": ctype}
    if ctype == "thesis" and kind in {"phdthesis", "mastersthesis"}:
        item["genre"] = "PhD thesis" if kind == "phdthesis" else "Master's thesis"
    if text.get("title"):
        item["title"] = text["title"] + (f": {text['subtitle']}" if text.get("subtitle") else "")
    for var in ("author", "editor", "translator"):
        if fields.get(var):
            names = _names(fields[var])
            if names:
                item[var] = names
    issued = _date(fields, "date", "year")
    if issued:
        item["issued"] = issued
    accessed = _date(fields, "urldate")
    if accessed:
        item["accessed"] = accessed
    container = text.get("journaltitle") or text.get("journal") or text.get("booktitle")
    if container:
        item["container-title"] = container
    publisher = text.get("publisher") or text.get("institution") or text.get("school") or text.get("organization")
    if publisher:
        item["publisher"] = publisher
    simple = {"address": "publisher-place", "location": "publisher-place", "volume": "volume", "edition": "edition",
              "series": "collection-title", "doi": "DOI", "isbn": "ISBN", "issn": "ISSN", "url": "URL",
              "chapter": "chapter-number", "language": "language", "type": "genre"}
    for name, var in simple.items():
        if text.get(name) and var not in item:
            item[var] = text[name]
    if text.get("number"):
        item["issue" if ctype == "article-journal" else "number"] = text["number"]
    if text.get("issue"):
        item["issue"] = text["issue"]
    if text.get("pages"):
        item["page"] = re.sub(r"\s*[–—-]+\s*", "-", text["pages"])
    if text.get("howpublished") and "URL" not in item:
        url = re.search(r"https?://\S+", fields["howpublished"])
        if url:
            item["URL"] = url.group(0).rstrip("}")
    return item


def parse_bibtex(text: str, *, max_chars: int = MAX_BIBTEX_CHARS) -> list[dict[str, Any]]:
    """Every entry with a title, as CSL-JSON-shaped dicts (`id` = BibTeX key).
    Raises `ValueError` for input over `max_chars` (a pasted entry is a few
    hundred characters; a whole library is read with a larger limit)."""
    if len(text or "") > max_chars:
        raise ValueError(f"BibTeX input over {max_chars // 1024} KB")
    return [item for item in (entry_to_csl(*entry) for entry in _Parser(text or "").entries()) if item.get("title")]


def read_bibtex(text: str, *, limit: int) -> tuple[list[dict[str, Any]], int, int]:
    """A whole library: the entries as CSL-JSON-shaped dicts (titled or not, at most `limit`
    plus one), how many could not be read, how many were read."""
    parser = _Parser(text or "")
    entries = parser.entries(limit)
    return [entry_to_csl(*entry) for entry in entries], parser.unreadable, len(entries)
