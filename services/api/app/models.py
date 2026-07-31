from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, TimestampMixin, utcnow


def enum_column(enum_class: type[enum.Enum], name: str) -> Enum:
    return Enum(
        enum_class,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda members: [member.value for member in members],
    )


class TrackStatus(str, enum.Enum):
    UPLOADING = "uploading"
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    ARCHIVED = "archived"


class IngestionStatus(str, enum.Enum):
    AWAITING_UPLOAD = "awaiting_upload"
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETE = "complete"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    CANCELED = "canceled"


class UploadMode(str, enum.Enum):
    SINGLE = "single"
    MULTIPART = "multipart"


class QueueMode(str, enum.Enum):
    PLAY_NEXT = "play_next"
    PLAY_NOW = "play_now"


class QueueStatus(str, enum.Enum):
    QUEUED = "queued"
    CLAIMED = "claimed"
    PLAYING = "playing"
    PLAYED = "played"
    CANCELED = "canceled"
    FAILED = "failed"


class PlaybackOutcome(str, enum.Enum):
    COMPLETED = "completed"
    SKIPPED = "skipped"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


class Track(TimestampMixin, Base):
    __tablename__ = "tracks"
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="positive_size"),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds > 0", name="positive_duration"
        ),
        CheckConstraint(
            "recognition_confidence IS NULL OR "
            "(recognition_confidence >= 0 AND recognition_confidence <= 1)",
            name="recognition_confidence_range",
        ),
        Index("ix_tracks_artist_title", "artist", "title"),
        Index("ix_tracks_checksum_sha256", "checksum_sha256"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    status: Mapped[TrackStatus] = mapped_column(
        enum_column(TrackStatus, "track_status"),
        default=TrackStatus.UPLOADING,
        nullable=False,
        index=True,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)

    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    object_bucket: Mapped[str] = mapped_column(String(63), nullable=False)
    object_key: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    content_type: Mapped[str] = mapped_column(String(100), default="audio/mpeg", nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64))

    artist: Mapped[str | None] = mapped_column(String(255), index=True)
    title: Mapped[str | None] = mapped_column(String(255), index=True)
    album: Mapped[str | None] = mapped_column(String(255))
    genre: Mapped[str | None] = mapped_column(String(100))
    release_year: Mapped[int | None] = mapped_column(Integer)
    artwork_key: Mapped[str | None] = mapped_column(String(1024))

    duration_seconds: Mapped[float | None] = mapped_column(Float)
    codec_name: Mapped[str | None] = mapped_column(String(32))
    bitrate_kbps: Mapped[int | None] = mapped_column(Integer)
    sample_rate_hz: Mapped[int | None] = mapped_column(Integer)
    channels: Mapped[int | None] = mapped_column(Integer)
    integrated_lufs: Mapped[float | None] = mapped_column(Float)
    true_peak_dbfs: Mapped[float | None] = mapped_column(Float)
    loudness_range_lu: Mapped[float | None] = mapped_column(Float)
    replay_gain_db: Mapped[float | None] = mapped_column(Float)
    bpm: Mapped[float | None] = mapped_column(Float)

    recognition_provider: Mapped[str | None] = mapped_column(String(50))
    recognition_external_id: Mapped[str | None] = mapped_column(String(255))
    recognition_confidence: Mapped[float | None] = mapped_column(Float)
    source_tags: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    analysis_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(100))
    failure_message: Mapped[str | None] = mapped_column(Text)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    media_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    ingestion_jobs: Mapped[list[IngestionJob]] = relationship(
        back_populates="track", cascade="all, delete-orphan"
    )
    playlist_entry: Mapped[PlaylistEntry | None] = relationship(back_populates="track")

    @property
    def display_title(self) -> str:
        if self.title:
            return self.title
        name = self.original_filename.rsplit(".", 1)[0].strip()
        return name or "Unknown Track"

    @property
    def display_artist(self) -> str:
        return self.artist or "Unknown Artist"

    @property
    def duplicate_of(self) -> uuid.UUID | None:
        """Return the canonical matching track recorded by ingestion, if any."""
        raw_value = self.analysis_metadata.get("duplicate_of")
        if not raw_value:
            return None
        try:
            return uuid.UUID(str(raw_value))
        except (TypeError, ValueError):
            return None


class ContentFingerprint(Base):
    """Race-safe ownership record for an analyzed audio checksum."""

    __tablename__ = "content_fingerprints"

    checksum_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    track_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("tracks.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class IngestionJob(TimestampMixin, Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="nonnegative_attempts"),
        CheckConstraint("progress_percent >= 0 AND progress_percent <= 100", name="progress_range"),
        Index("ix_ingestion_jobs_claim", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    track_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[IngestionStatus] = mapped_column(
        enum_column(IngestionStatus, "ingestion_status"),
        default=IngestionStatus.AWAITING_UPLOAD,
        nullable=False,
    )
    upload_mode: Mapped[UploadMode] = mapped_column(
        enum_column(UploadMode, "upload_mode"), nullable=False
    )
    multipart_upload_id: Mapped[str | None] = mapped_column(String(1024))
    expected_checksum_sha256: Mapped[str | None] = mapped_column(String(64))
    progress_percent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[str | None] = mapped_column(String(100))
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    track: Mapped[Track] = relationship(back_populates="ingestion_jobs")


class PlaylistEntry(TimestampMixin, Base):
    __tablename__ = "playlist_entries"
    __table_args__ = (
        UniqueConstraint("track_id", name="uq_playlist_entries_track_id"),
        UniqueConstraint("position", name="uq_playlist_entries_position"),
        CheckConstraint("position >= 0", name="nonnegative_position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    track_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    added_by: Mapped[str] = mapped_column(String(255), nullable=False)

    track: Mapped[Track] = relationship(back_populates="playlist_entry")


class PriorityQueueEntry(TimestampMixin, Base):
    __tablename__ = "priority_queue_entries"
    __table_args__ = (
        CheckConstraint("fade_seconds >= 0 AND fade_seconds <= 10", name="fade_seconds_range"),
        Index("ix_priority_queue_pending", "status", "mode", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    track_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tracks.id", ondelete="RESTRICT"), nullable=False
    )
    mode: Mapped[QueueMode] = mapped_column(enum_column(QueueMode, "queue_mode"), nullable=False)
    status: Mapped[QueueStatus] = mapped_column(
        enum_column(QueueStatus, "queue_status"), default=QueueStatus.QUEUED, nullable=False
    )
    fade_seconds: Mapped[float] = mapped_column(Float, default=2.0, nullable=False)
    requested_by: Mapped[str] = mapped_column(String(255), nullable=False)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_message: Mapped[str | None] = mapped_column(Text)
    claim_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, unique=True)
    claim_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, unique=True)
    claim_instance: Mapped[str | None] = mapped_column(String(100))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    track: Mapped[Track] = relationship()


class StationState(TimestampMixin, Base):
    __tablename__ = "station_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("playlist_version >= 1", name="playlist_version_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    playlist_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    playlist_cursor_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("playlist_entries.id", ondelete="SET NULL")
    )
    playlist_claim_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    playlist_claim_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    playlist_claim_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("playlist_entries.id", ondelete="SET NULL")
    )
    playlist_claim_previous_cursor_entry_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    playlist_claim_instance: Mapped[str | None] = mapped_column(String(100))
    playlist_claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    now_playing_event_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    now_playing_track_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("tracks.id", ondelete="SET NULL")
    )
    now_playing_queue_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("priority_queue_entries.id", ondelete="SET NULL")
    )
    now_playing_playlist_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("playlist_entries.id", ondelete="SET NULL")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expected_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stream_online: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    playout_instance: Mapped[str | None] = mapped_column(String(100))
    status_message: Mapped[str | None] = mapped_column(String(255))

    now_playing_track: Mapped[Track | None] = relationship(foreign_keys=[now_playing_track_id])


class StudioState(TimestampMixin, Base):
    """Singleton browser-studio configuration and short-lived live session."""

    __tablename__ = "studio_state"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    preferred_mic_device_id: Mapped[str | None] = mapped_column(Text)
    preferred_mic_label: Mapped[str | None] = mapped_column(String(255))
    mic_hotkey: Mapped[str] = mapped_column(
        String(100), default="Control+Shift+KeyM", nullable=False
    )
    mic_live: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, unique=True)
    session_subject: Mapped[str | None] = mapped_column(String(255))
    session_last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlaybackEvent(Base):
    __tablename__ = "playback_events"
    __table_args__ = (
        Index("ix_playback_events_started_at", "started_at"),
        Index("ix_playback_events_track_started", "track_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    playback_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, unique=True)
    track_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tracks.id", ondelete="RESTRICT"), nullable=False
    )
    queue_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("priority_queue_entries.id", ondelete="SET NULL")
    )
    playlist_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("playlist_entries.id", ondelete="SET NULL")
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[PlaybackOutcome | None] = mapped_column(
        enum_column(PlaybackOutcome, "playback_outcome")
    )
    detail: Mapped[str | None] = mapped_column(String(500))

    track: Mapped[Track] = relationship()


class AuditRecord(Base):
    __tablename__ = "audit_records"
    __table_args__ = (
        Index("ix_audit_records_created_at", "created_at"),
        Index("ix_audit_records_actor", "actor_subject", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    actor_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(255))
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    peer_ip: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
