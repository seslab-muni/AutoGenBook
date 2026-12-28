"""chapter digests on by default: for new projects and for every existing one

Revision ID: 0057_chapter_digests_on
Revises: 0056_figure_alt_text
Create Date: 2026-12-28 20:00:00.000000

Issue #484: the owner decided that chapter summaries, key terms and the glossary (#449) are on
by default and a person turns them off in the project's Settings. `projects.chapter_digests`
defaults to true, and every existing project, removed ones included, has it turned on. Every
project on both stages is a test project of the owner and his colleagues, so there is no
choice of anyone's to keep: the setting has been off by default since 0055, two days, and the
few projects that have it on keep it on.

Only the flag changes: no digest is drafted, written or deleted here. A project's digests
appear when a person starts a full run or presses Draft. The downgrade restores the old
default and leaves every project's setting as it is (the upgrade's change cannot be told
from a person's choice).
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0057_chapter_digests_on"
down_revision: Union[str, None] = "0056_figure_alt_text"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.alter_column("chapter_digests", existing_type=sa.Boolean(), existing_nullable=False,
                           server_default=sa.true())
    op.execute(sa.text("UPDATE projects SET chapter_digests = true WHERE chapter_digests = false"))


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.alter_column("chapter_digests", existing_type=sa.Boolean(), existing_nullable=False,
                           server_default=sa.false())
