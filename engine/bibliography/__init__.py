"""Bibliographic records for sources: one CSL-JSON item per source with a
status (`verified` from an identifier lookup or a title search that agrees on
title, first author and year, `suggested` from another title-search hit or the
LLM - cited by file name until the user confirms it - `missing`), resolved from
the file itself and free services.

Entry points (all async ones on a `Resolver`, which owns the HTTP client)::

    from engine.bibliography import Resolver, from_bibtex, record_from_filename, webpage_record
    from engine.config import bib_settings_from_env

    async with Resolver(bib_settings_from_env(os.environ), llm=llm_or_none) as resolver:
        result = await resolver.resolve_file(path, id=source_id)    # -> ResolveResult
        result = await resolver.from_doi("10.1007/...", id=source_id)
        result = await resolver.from_isbn("978-...", id=source_id)
        result = await resolver.from_arxiv("2210.03629", id=source_id)
    result = from_bibtex(pasted_text, id=source_id)                 # no network, status `manual`
    item = record_from_filename(file_name, id=source_id)            # fallback item
    item = webpage_record(id=..., title=..., url=..., accessed=...)  # web search hits

`from_doi`/`from_isbn`/`from_arxiv` raise `InvalidIdentifier` (a ValueError)
for malformed input, before anything leaves the process; `resolve_file`
raises `UnreadableDocument` (a ValueError) for a file it cannot read. Outbound hosts and
the politeness rules live in `engine.bibliography.http`.
"""

from engine.bibliography.csl import normalize_item, record_from_filename, webpage_record
from engine.bibliography.document import UnreadableDocument
from engine.bibliography.http import ALLOWED_HOSTS, LookupDisabled, LookupFailed
from engine.bibliography.identifiers import (
    InvalidIdentifier,
    normalize_arxiv,
    normalize_doi,
    normalize_isbn,
)
from engine.bibliography.resolve import (
    Resolver,
    ResolveResult,
    bib_entry_to_csl,
    from_bibtex,
)

__all__ = [
    "ALLOWED_HOSTS", "InvalidIdentifier", "LookupDisabled", "LookupFailed", "ResolveResult", "Resolver", "UnreadableDocument",
    "bib_entry_to_csl", "from_bibtex", "normalize_arxiv", "normalize_doi", "normalize_isbn", "normalize_item",
    "record_from_filename", "webpage_record",
]
