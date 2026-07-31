"""Make valid analyzed tracks immediately playable.

Revision ID: 0002_simplify_dj_workflow
Revises: 0001_initial
Create Date: 2026-07-29
"""

from alembic import op

revision = "0002_simplify_dj_workflow"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE tracks
        SET status = 'ready',
            enabled = TRUE,
            failure_code = NULL,
            failure_message = NULL
        WHERE status = 'needs_review'
          AND analyzed_at IS NOT NULL
          AND duration_seconds IS NOT NULL
          AND duration_seconds > 0
        """
    )
    op.execute(
        """
        UPDATE ingestion_jobs
        SET status = 'complete',
            error_code = NULL,
            error_message = NULL
        WHERE status = 'needs_review'
          AND track_id IN (
              SELECT id
              FROM tracks
              WHERE status = 'ready'
                AND analyzed_at IS NOT NULL
                AND duration_seconds IS NOT NULL
                AND duration_seconds > 0
          )
        """
    )


def downgrade() -> None:
    # Promotion is intentionally irreversible: there is no reliable way to
    # reconstruct which playable tracks were previously waiting on metadata.
    pass
