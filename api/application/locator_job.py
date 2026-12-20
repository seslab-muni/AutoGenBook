"""The `locators` source job: count the pages (slides) of a PDF (PPTX) source
that has no `locator_count`, i.e. one attached before migration 0035. Uploads
get the count from the `bibliography` job, which is why `applies_to` is never
true; migration 0038 queues this kind for the sources that lack it.

It only counts: no look-up, no model call, and it never touches the source's
bibliographic record or status.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.retrieval.extract import locator_extent

from api.core.errors import NotFound
from api.application.source_jobs import PermanentSourceJobError, SourceJobContext
from api.domain.models import File, Source
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository

KIND = "locators"


class LocatorsJob:
    kind = KIND

    def applies_to(self, source: Source, file: File) -> bool:
        return False

    async def run(self, ctx: SourceJobContext) -> Mapping[str, Any]:
        if ctx.source.locator_count is not None:
            return {"skipped": "counted"}
        try:
            async with ctx.download() as path:
                extent = await ctx.run_sync(locator_extent, path)
        except NotFound as exc:  # a storage outage is a StorageError and stays retryable
            raise PermanentSourceJobError("the file is missing from storage") from exc
        if extent is None:
            raise PermanentSourceJobError("the file could not be read")
        async with ctx.session() as session:
            await SqlAlchemySourceRepository(session).set_locator_count(ctx.project_id, ctx.source.id, extent[1])
        return {"unit": extent[0], "count": extent[1]}
