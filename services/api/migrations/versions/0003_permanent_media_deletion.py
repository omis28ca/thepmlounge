"""Record permanent removal of stored track media.

Revision ID: 0003_permanent_media_deletion
Revises: 0002_simplify_dj_workflow
Create Date: 2026-07-31
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_permanent_media_deletion"
down_revision = "0002_simplify_dj_workflow"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tracks",
        sa.Column("media_deleted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tracks", "media_deleted_at")
