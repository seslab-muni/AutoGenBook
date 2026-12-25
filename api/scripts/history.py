"""Section history housekeeping (issue #364).

    python -m api.scripts.history prune

Applies `SECTION_HISTORY_KEEP` to every section's history at once - what a new
version does for its own section anyway - so a lowered value takes effect without
waiting for every section to change. Deletes for good; with `0` it does nothing.
Run it like `api.scripts.users` (`docker compose run --rm api ...` locally,
`kubectl exec deploy/api -- ...` on the cluster).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select

from api.application.section_history import prune_history
from api.core.db import get_sessionmaker
from api.core.settings import get_settings
from api.infrastructure.db.models import OutlineNodeRecord
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository


async def prune(keep: int) -> tuple[int, int]:
    """(sections looked at, versions deleted), one transaction per section."""
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        node_ids = await SqlAlchemyOutlineRepository(session).nodes_with_versions()
    deleted = 0
    for node_id in node_ids:
        async with sessionmaker() as session:
            text = (
                await session.execute(
                    select(OutlineNodeRecord.content_markdown).where(OutlineNodeRecord.id == node_id)
                )
            ).scalar_one_or_none()
            outline = SqlAlchemyOutlineRepository(session)
            deleted += await prune_history(outline, node_id, text or "", keep)
            await session.commit()
    return len(node_ids), deleted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m api.scripts.history")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prune", help="apply SECTION_HISTORY_KEEP to every section's history now")
    parser.parse_args(argv)
    keep = get_settings().section_history_keep
    if keep == 0:
        print("SECTION_HISTORY_KEEP is 0: every version is kept, nothing to prune")
        return 0
    sections, deleted = asyncio.run(prune(keep))
    print(f"kept at most {keep} versions (plus the current and the newest run's) of {sections} section(s); deleted {deleted}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
