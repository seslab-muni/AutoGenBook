"""Everyone who already worked in a project they do not own becomes its editor

Revision ID: 0045_project_collaborators
Revises: 0044_project_members
Create Date: 2026-12-25 14:00:00.000000

Issue #341: from this release on a project is visible only to its owner and
members. So that nobody loses a project they worked on, every account that
started a run in it, wrote a comment or suggestion in it, attached a source to
it or queued a source job in it - and is not its owner - gets an `editor` row,
unless it already has a membership row (live or removed: a removal made with the
admin CLI since 0044 stands). Rows count whether or not they were later deleted
(a deleted comment, a removed source): the person still worked there.

Uploads from before 0044 (no `uploaded_by`) that a project holds as a live
source become that project owner's uploads, so they can be attached again and
deleted; the editor rows are computed first, so this changes none of them. The owner decided this default on 2026-12-25; the
owner of each project prunes afterwards (`python -m api.scripts.projects members`).

Runs in the same release that starts checking access, so it covers exactly the
activity up to that moment. Idempotent. Downgrade leaves the rows (0044's
downgrade drops the table).
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0045_project_collaborators'
down_revision: Union[str, None] = '0044_project_members'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_COLLABORATORS = """
    SELECT project_id, started_by AS user_id FROM runs WHERE started_by IS NOT NULL
    UNION SELECT project_id, author_id FROM node_comments WHERE author_id IS NOT NULL
    UNION SELECT project_id, requested_by FROM source_jobs WHERE requested_by IS NOT NULL
    UNION SELECT s.project_id, f.uploaded_by FROM project_sources s JOIN files f ON f.id = s.file_id
          WHERE f.uploaded_by IS NOT NULL
"""


def upgrade() -> None:
    added = op.get_bind().execute(
        sa.text(
            "INSERT INTO project_members (id, project_id, user_id, role, created_at, updated_at) "
            "SELECT gen_random_uuid(), c.project_id, c.user_id, 'editor', now(), now() "
            f"FROM ({_COLLABORATORS}) c JOIN projects p ON p.id = c.project_id "
            "WHERE c.user_id IS DISTINCT FROM p.owner_id AND NOT EXISTS ("
            "  SELECT 1 FROM project_members m WHERE m.project_id = c.project_id AND m.user_id = c.user_id)"
        )
    ).rowcount
    logger.info("project collaborators made editors: %s", added)
    # Uploads from before 0044 record no uploader, so nobody could attach them again or
    # delete them: they become the uploads of the owner of the (earliest) project that
    # holds them as a live source. Unattached old uploads stay NULL (CLI only).
    adopted = op.get_bind().execute(
        sa.text(
            "UPDATE files f SET uploaded_by = ("
            "  SELECT p.owner_id FROM project_sources s JOIN projects p ON p.id = s.project_id"
            "  WHERE s.file_id = f.id AND s.deleted_at IS NULL AND p.owner_id IS NOT NULL"
            "  ORDER BY s.created_at, s.id LIMIT 1) "
            "WHERE f.uploaded_by IS NULL AND f.kind = 'upload' AND EXISTS ("
            "  SELECT 1 FROM project_sources s JOIN projects p ON p.id = s.project_id"
            "  WHERE s.file_id = f.id AND s.deleted_at IS NULL AND p.owner_id IS NOT NULL)"
        )
    ).rowcount
    logger.info("older uploads given to their project's owner: %s", adopted)


def downgrade() -> None:
    pass
