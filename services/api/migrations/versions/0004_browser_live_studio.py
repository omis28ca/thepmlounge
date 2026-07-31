"""Add browser live studio state.

Revision ID: 0004_browser_live_studio
Revises: 0003_permanent_media_deletion
Create Date: 2026-07-31
"""

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0004_browser_live_studio"
down_revision = "0003_permanent_media_deletion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "studio_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("preferred_mic_device_id", sa.Text(), nullable=True),
        sa.Column("preferred_mic_label", sa.String(length=255), nullable=True),
        sa.Column(
            "mic_hotkey",
            sa.String(length=100),
            server_default="Control+Shift+KeyM",
            nullable=False,
        ),
        sa.Column("mic_live", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("session_subject", sa.String(length=255), nullable=True),
        sa.Column("session_last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_studio_state_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_state")),
        sa.UniqueConstraint("session_id", name=op.f("uq_studio_state_session_id")),
    )

    # Seed the singleton during the migration so the first browser request and
    # the playout poller cannot race to create it on a newly deployed system.
    now = datetime.now(UTC)
    studio_state = sa.table(
        "studio_state",
        sa.column("id", sa.Integer()),
        sa.column("mic_hotkey", sa.String(length=100)),
        sa.column("mic_live", sa.Boolean()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        studio_state,
        [
            {
                "id": 1,
                "mic_hotkey": "Control+Shift+KeyM",
                "mic_live": False,
                "created_at": now,
                "updated_at": now,
            }
        ],
    )


def downgrade() -> None:
    op.drop_table("studio_state")
