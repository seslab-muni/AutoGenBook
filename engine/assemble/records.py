"""The bibliographic item behind each citation marker.

A KB marker cites its source document: one CSL-JSON item per source, keyed
by the KB `source_id`, with the passage's page (slide) as the locator. The
item is the source's bibliographic record when one is known
(`kb_sources.json` `sources[<source_id>].csl`, from the sidecar the API writes
or the engine's own resolver), else a minimal item named after the file, so
citeproc never drops a citation. Web references become `webpage` items.
"""

from __future__ import annotations

import html
from datetime import date
from typing import Any, Mapping

from engine.assemble.citations import CitationIndex, Reference, locator_of
from engine.assemble.citeproc import CiteItem
from engine.bibliography.csl import normalize_item


def fallback_item(source_id: str, file_name: str) -> dict[str, Any]:
    """A source without a record: its file name, verbatim (`nocase` keeps
    title-casing styles from rewriting it)."""
    title = html.escape(file_name or source_id, quote=False)
    return {"id": source_id, "type": "document", "title": f'<span class="nocase">{title}</span>'}


def web_item(ref: Reference, accessed: date) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": ref.key, "type": "webpage", "title": ref.title or ref.url, "URL": ref.url,
        "accessed": {"date-parts": [[accessed.year, accessed.month, accessed.day]]},
    }
    if ref.doi:
        item["DOI"] = ref.doi
    if ref.authors:
        item["author"] = [{"literal": name} for name in ref.authors]
    if ref.year.isdigit():
        item["issued"] = {"date-parts": [[int(ref.year)]]}
    if ref.venue:
        item["container-title"] = ref.venue
    return item


class SourceItems:
    """`item_for` for `render_document`: marker key -> (CiteItem, CSL item).
    `without_record` collects the KB sources cited without a record."""

    def __init__(self, index: CitationIndex, records: Mapping[str, Mapping[str, Any]], accessed: date) -> None:
        self.index = index
        self.records = records
        self.accessed = accessed
        self.without_record: dict[str, str] = {}  # source_id -> file name
        self.invalid: dict[str, str] = {}  # source_id -> file name, for a record that is not CSL

    @classmethod
    def from_kb_sources(
        cls, index: CitationIndex, data: Mapping[str, Any] | None, accessed: date,
        fallback: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> "SourceItems":
        """Records staged in `kb_sources.json`, else from `fallback` (the engine's own resolver)."""
        records = dict(fallback or {})
        records.update({
            sid: entry["csl"]
            for sid, entry in ((data or {}).get("sources") or {}).items()
            if isinstance(entry, Mapping) and isinstance(entry.get("csl"), Mapping)
        })
        return cls(index, records, accessed)

    def __call__(self, key: str) -> tuple[CiteItem, dict[str, Any]] | None:
        ref = self.index.lookup(key)
        if ref is None:
            return None
        if ref.kind == "web":
            return CiteItem(ref.key), web_item(ref, self.accessed)
        source_id = ref.source_id
        if not source_id:
            return None
        loc = locator_of(ref)
        cite = CiteItem(source_id, str(loc[1]) if loc else "")
        record = self.records.get(source_id)
        if record is not None:
            try:  # records from kb_sources.json / bib_records.json are files, not validated input
                return cite, normalize_item(record, id=source_id)
            except (TypeError, ValueError, AttributeError):
                self.invalid.setdefault(source_id, ref.file_name)
        self.without_record.setdefault(source_id, ref.file_name)
        return cite, fallback_item(source_id, ref.file_name)
