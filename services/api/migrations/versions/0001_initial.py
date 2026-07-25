"""Initial station-control schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-07-24
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


track_status = sa.Enum(
    "uploading",
    "queued",
    "processing",
    "ready",
    "needs_review",
    "failed",
    "archived",
    name="track_status",
    native_enum=False,
    create_constraint=True,
)
ingestion_status = sa.Enum(
    "awaiting_upload",
    "queued",
    "processing",
    "complete",
    "needs_review",
    "failed",
    "canceled",
    name="ingestion_status",
    native_enum=False,
    create_constraint=True,
)
upload_mode = sa.Enum(
    "single",
    "multipart",
    name="upload_mode",
    native_enum=False,
    create_constraint=True,
)
queue_mode = sa.Enum(
    "play_next",
    "play_now",
    name="queue_mode",
    native_enum=False,
    create_constraint=True,
)
queue_status = sa.Enum(
    "queued",
    "claimed",
    "playing",
    "played",
    "canceled",
    "failed",
    name="queue_status",
    native_enum=False,
    create_constraint=True,
)
playback_outcome = sa.Enum(
    "completed",
    "skipped",
    "interrupted",
    "failed",
    name="playback_outcome",
    native_enum=False,
    create_constraint=True,
)


def upgrade() -> None:
    op.create_table(
        "tracks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", track_status, nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("object_bucket", sa.String(length=63), nullable=False),
        sa.Column("object_key", sa.String(length=1024), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=True),
        sa.Column("artist", sa.String(length=255), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("album", sa.String(length=255), nullable=True),
        sa.Column("genre", sa.String(length=100), nullable=True),
        sa.Column("release_year", sa.Integer(), nullable=True),
        sa.Column("artwork_key", sa.String(length=1024), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("codec_name", sa.String(length=32), nullable=True),
        sa.Column("bitrate_kbps", sa.Integer(), nullable=True),
        sa.Column("sample_rate_hz", sa.Integer(), nullable=True),
        sa.Column("channels", sa.Integer(), nullable=True),
        sa.Column("integrated_lufs", sa.Float(), nullable=True),
        sa.Column("true_peak_dbfs", sa.Float(), nullable=True),
        sa.Column("loudness_range_lu", sa.Float(), nullable=True),
        sa.Column("replay_gain_db", sa.Float(), nullable=True),
        sa.Column("bpm", sa.Float(), nullable=True),
        sa.Column("recognition_provider", sa.String(length=50), nullable=True),
        sa.Column("recognition_external_id", sa.String(length=255), nullable=True),
        sa.Column("recognition_confidence", sa.Float(), nullable=True),
        sa.Column(
            "source_tags",
            sa.JSON(),
            server_default=sa.text("'{}'::json"),
            nullable=False,
        ),
        sa.Column(
            "analysis_metadata",
            sa.JSON(),
            server_default=sa.text("'{}'::json"),
            nullable=False,
        ),
        sa.Column("failure_code", sa.String(length=100), nullable=True),
        sa.Column("failure_message", sa.Text(), nullable=True),
        sa.Column("analyzed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("size_bytes > 0", name="ck_tracks_positive_size"),
        sa.CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds > 0",
            name="ck_tracks_positive_duration",
        ),
        sa.CheckConstraint(
            "recognition_confidence IS NULL OR "
            "(recognition_confidence >= 0 AND recognition_confidence <= 1)",
            name="ck_tracks_recognition_confidence_range",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tracks"),
        sa.UniqueConstraint("object_key", name="uq_tracks_object_key"),
    )
    op.create_index("ix_tracks_status", "tracks", ["status"])
    op.create_index("ix_tracks_enabled", "tracks", ["enabled"])
    op.create_index("ix_tracks_artist", "tracks", ["artist"])
    op.create_index("ix_tracks_title", "tracks", ["title"])
    op.create_index("ix_tracks_artist_title", "tracks", ["artist", "title"])
    op.create_index("ix_tracks_checksum_sha256", "tracks", ["checksum_sha256"])

    op.create_table(
        "content_fingerprints",
        sa.Column("checksum_sha256", sa.String(length=64), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            ondelete="CASCADE",
            name="fk_content_fingerprints_track_id_tracks",
        ),
        sa.PrimaryKeyConstraint(
            "checksum_sha256",
            name="pk_content_fingerprints",
        ),
        sa.UniqueConstraint(
            "track_id",
            name="uq_content_fingerprints_track_id",
        ),
    )

    op.create_table(
        "ingestion_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("status", ingestion_status, nullable=False),
        sa.Column("upload_mode", upload_mode, nullable=False),
        sa.Column("multipart_upload_id", sa.String(length=1024), nullable=True),
        sa.Column("expected_checksum_sha256", sa.String(length=64), nullable=True),
        sa.Column("progress_percent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=100), nullable=True),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_ingestion_jobs_nonnegative_attempts"),
        sa.CheckConstraint(
            "progress_percent >= 0 AND progress_percent <= 100",
            name="ck_ingestion_jobs_progress_range",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            ondelete="CASCADE",
            name="fk_ingestion_jobs_track_id_tracks",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ingestion_jobs"),
    )
    op.create_index("ix_ingestion_jobs_track_id", "ingestion_jobs", ["track_id"])
    op.create_index("ix_ingestion_jobs_claim", "ingestion_jobs", ["status", "created_at"])

    op.create_table(
        "playlist_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("added_by", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("position >= 0", name="ck_playlist_entries_nonnegative_position"),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            ondelete="CASCADE",
            name="fk_playlist_entries_track_id_tracks",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_playlist_entries"),
        sa.UniqueConstraint("position", name="uq_playlist_entries_position"),
        sa.UniqueConstraint("track_id", name="uq_playlist_entries_track_id"),
    )
    op.create_index("ix_playlist_entries_position", "playlist_entries", ["position"])

    op.create_table(
        "priority_queue_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("mode", queue_mode, nullable=False),
        sa.Column("status", queue_status, nullable=False),
        sa.Column("fade_seconds", sa.Float(), server_default="2", nullable=False),
        sa.Column("requested_by", sa.String(length=255), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_message", sa.Text(), nullable=True),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("claim_request_id", sa.Uuid(), nullable=True),
        sa.Column("claim_instance", sa.String(length=100), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "fade_seconds >= 0 AND fade_seconds <= 10",
            name="ck_priority_queue_entries_fade_seconds_range",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            ondelete="RESTRICT",
            name="fk_priority_queue_entries_track_id_tracks",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_priority_queue_entries"),
        sa.UniqueConstraint("claim_request_id", name="uq_priority_queue_entries_claim_request_id"),
        sa.UniqueConstraint("claim_token", name="uq_priority_queue_entries_claim_token"),
    )
    op.create_index(
        "ix_priority_queue_pending",
        "priority_queue_entries",
        ["status", "mode", "created_at"],
    )

    op.create_table(
        "station_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("playlist_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("playlist_cursor_entry_id", sa.Uuid(), nullable=True),
        sa.Column("playlist_claim_token", sa.Uuid(), nullable=True),
        sa.Column("playlist_claim_request_id", sa.Uuid(), nullable=True),
        sa.Column("playlist_claim_entry_id", sa.Uuid(), nullable=True),
        sa.Column("playlist_claim_previous_cursor_entry_id", sa.Uuid(), nullable=True),
        sa.Column("playlist_claim_instance", sa.String(length=100), nullable=True),
        sa.Column("playlist_claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("now_playing_event_id", sa.Uuid(), nullable=True),
        sa.Column("now_playing_track_id", sa.Uuid(), nullable=True),
        sa.Column("now_playing_queue_entry_id", sa.Uuid(), nullable=True),
        sa.Column("now_playing_playlist_entry_id", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expected_end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stream_online", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("playout_instance", sa.String(length=100), nullable=True),
        sa.Column("status_message", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name="ck_station_state_singleton"),
        sa.CheckConstraint(
            "playlist_version >= 1", name="ck_station_state_playlist_version_positive"
        ),
        sa.ForeignKeyConstraint(
            ["now_playing_playlist_entry_id"],
            ["playlist_entries.id"],
            ondelete="SET NULL",
            name="fk_station_state_now_playing_playlist_entry_id_playlist_entries",
        ),
        sa.ForeignKeyConstraint(
            ["now_playing_queue_entry_id"],
            ["priority_queue_entries.id"],
            ondelete="SET NULL",
            name="fk_station_state_now_playing_queue_entry_id_priority_queue_entries",
        ),
        sa.ForeignKeyConstraint(
            ["now_playing_track_id"],
            ["tracks.id"],
            ondelete="SET NULL",
            name="fk_station_state_now_playing_track_id_tracks",
        ),
        sa.ForeignKeyConstraint(
            ["playlist_claim_entry_id"],
            ["playlist_entries.id"],
            ondelete="SET NULL",
            name="fk_station_state_playlist_claim_entry_id_playlist_entries",
        ),
        sa.ForeignKeyConstraint(
            ["playlist_cursor_entry_id"],
            ["playlist_entries.id"],
            ondelete="SET NULL",
            name="fk_station_state_playlist_cursor_entry_id_playlist_entries",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_station_state"),
    )

    op.create_table(
        "playback_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("playback_id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("queue_entry_id", sa.Uuid(), nullable=True),
        sa.Column("playlist_entry_id", sa.Uuid(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", playback_outcome, nullable=True),
        sa.Column("detail", sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(
            ["playlist_entry_id"],
            ["playlist_entries.id"],
            ondelete="SET NULL",
            name="fk_playback_events_playlist_entry_id_playlist_entries",
        ),
        sa.ForeignKeyConstraint(
            ["queue_entry_id"],
            ["priority_queue_entries.id"],
            ondelete="SET NULL",
            name="fk_playback_events_queue_entry_id_priority_queue_entries",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            ondelete="RESTRICT",
            name="fk_playback_events_track_id_tracks",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_playback_events"),
        sa.UniqueConstraint("playback_id", name="uq_playback_events_playback_id"),
    )
    op.create_index("ix_playback_events_started_at", "playback_events", ["started_at"])
    op.create_index(
        "ix_playback_events_track_started", "playback_events", ["track_id", "started_at"]
    )

    op.create_table(
        "audit_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("actor_subject", sa.String(length=255), nullable=False),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("resource_type", sa.String(length=100), nullable=False),
        sa.Column("resource_id", sa.String(length=255), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("peer_ip", sa.String(length=64), nullable=True),
        sa.Column(
            "detail",
            sa.JSON(),
            server_default=sa.text("'{}'::json"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_records"),
    )
    op.create_index("ix_audit_records_created_at", "audit_records", ["created_at"])
    op.create_index("ix_audit_records_actor", "audit_records", ["actor_subject", "created_at"])

    station_state = sa.table(
        "station_state",
        sa.column("id", sa.Integer()),
        sa.column("playlist_version", sa.Integer()),
        sa.column("stream_online", sa.Boolean()),
    )
    op.bulk_insert(
        station_state,
        [{"id": 1, "playlist_version": 1, "stream_online": False}],
    )


def downgrade() -> None:
    op.drop_table("audit_records")
    op.drop_table("playback_events")
    op.drop_table("station_state")
    op.drop_table("priority_queue_entries")
    op.drop_table("playlist_entries")
    op.drop_table("ingestion_jobs")
    op.drop_table("content_fingerprints")
    op.drop_table("tracks")
