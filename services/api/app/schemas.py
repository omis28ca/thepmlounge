from __future__ import annotations

import math
import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.models import (
    IngestionStatus,
    PlaybackOutcome,
    QueueMode,
    QueueStatus,
    TrackStatus,
    UploadMode,
)

SafeText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$",
    ),
]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-fA-F0-9]{64}$")]


def _reject_controls(value: str) -> str:
    if any(ord(character) < 32 for character in value):
        raise ValueError("control characters are not allowed")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TrackSummary(StrictModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    status: TrackStatus
    enabled: bool
    original_filename: str
    artist: str | None
    title: str | None
    album: str | None
    genre: str | None
    duration_seconds: float | None
    integrated_lufs: float | None
    replay_gain_db: float | None
    recognition_confidence: float | None
    failure_code: str | None
    failure_message: str | None
    duplicate_of: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class TrackDetail(TrackSummary):
    object_bucket: str
    object_key: str
    content_type: str
    size_bytes: int
    checksum_sha256: str | None
    release_year: int | None
    artwork_key: str | None
    codec_name: str | None
    bitrate_kbps: int | None
    sample_rate_hz: int | None
    channels: int | None
    true_peak_dbfs: float | None
    loudness_range_lu: float | None
    bpm: float | None
    recognition_provider: str | None
    recognition_external_id: str | None
    source_tags: dict[str, Any]
    analysis_metadata: dict[str, Any]
    analyzed_at: datetime | None
    archived_at: datetime | None
    media_deleted_at: datetime | None


class TrackPage(StrictModel):
    items: list[TrackSummary]
    total: int
    limit: int
    offset: int


class TrackPatch(StrictModel):
    artist: str | None = Field(default=None, max_length=255)
    title: str | None = Field(default=None, max_length=255)
    album: str | None = Field(default=None, max_length=255)
    genre: str | None = Field(default=None, max_length=100)
    release_year: int | None = Field(default=None, ge=1850, le=2200)
    bpm: float | None = Field(default=None, ge=20, le=400)
    enabled: bool | None = None

    @field_validator("artist", "title", "album", "genre")
    @classmethod
    def validate_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = _reject_controls(value.strip())
        return value or None

    @model_validator(mode="after")
    def require_change(self) -> TrackPatch:
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        return self


class TrackApprovalRequest(StrictModel):
    acknowledge_duplicate: bool = False


class UploadInitiateRequest(StrictModel):
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(ge=1024)
    content_type: Literal["audio/mpeg", "audio/mp3", "application/octet-stream"] = "audio/mpeg"
    checksum_sha256: Sha256 | None = None

    @field_validator("filename")
    @classmethod
    def validate_filename(cls, value: str) -> str:
        value = _reject_controls(value.strip())
        if "/" in value or "\\" in value or value in {".", ".."}:
            raise ValueError("filename must not contain a path")
        if not value.casefold().endswith(".mp3"):
            raise ValueError("only .mp3 files are accepted")
        return value


class UploadPart(StrictModel):
    part_number: int = Field(ge=1, le=10_000)
    url: str


class UploadInitiateResponse(StrictModel):
    job_id: uuid.UUID
    track_id: uuid.UUID
    mode: UploadMode
    object_key: str
    expires_in_seconds: int
    required_headers: dict[str, str]
    upload_url: str | None = None
    upload_id: str | None = None
    part_size_bytes: int | None = None
    parts: list[UploadPart] = Field(default_factory=list)


class CompletedPart(StrictModel):
    part_number: int = Field(ge=1, le=10_000)
    etag: str = Field(min_length=1, max_length=200)

    @field_validator("etag")
    @classmethod
    def validate_etag(cls, value: str) -> str:
        value = value.strip().strip('"')
        if not re.fullmatch(r"[A-Za-z0-9+/=_:.-]+", value):
            raise ValueError("invalid ETag")
        return value


class UploadCompleteRequest(StrictModel):
    parts: list[CompletedPart] = Field(default_factory=list, max_length=10_000)

    @field_validator("parts")
    @classmethod
    def validate_parts(cls, parts: list[CompletedPart]) -> list[CompletedPart]:
        numbers = [part.part_number for part in parts]
        if len(set(numbers)) != len(numbers):
            raise ValueError("part numbers must be unique")
        if numbers and sorted(numbers) != list(range(1, max(numbers) + 1)):
            raise ValueError("part numbers must be contiguous and start at 1")
        return sorted(parts, key=lambda part: part.part_number)


class IngestionJobView(StrictModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    track_id: uuid.UUID
    status: IngestionStatus
    upload_mode: UploadMode
    progress_percent: int
    attempts: int
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class PlaylistTrack(StrictModel):
    id: uuid.UUID
    artist: str
    title: str
    duration_seconds: float | None
    status: TrackStatus
    enabled: bool


class PlaylistEntryView(StrictModel):
    id: uuid.UUID
    position: int
    track: PlaylistTrack
    created_at: datetime


class PlaylistView(StrictModel):
    version: int
    entries: list[PlaylistEntryView]


class PlaylistAddRequest(StrictModel):
    track_id: uuid.UUID
    position: int | None = Field(default=None, ge=0)


class PlaylistBulkAddRequest(StrictModel):
    track_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)

    @field_validator("track_ids")
    @classmethod
    def unique_tracks(cls, track_ids: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(track_ids)) != len(track_ids):
            raise ValueError("track_ids must be unique")
        return track_ids


class PlaylistBulkAddResponse(StrictModel):
    added_count: int = Field(ge=0)
    already_present_count: int = Field(ge=0)
    playlist: PlaylistView


class PlaylistReorderRequest(StrictModel):
    version: int = Field(ge=1)
    entry_ids: list[uuid.UUID] = Field(min_length=1, max_length=100_000)

    @field_validator("entry_ids")
    @classmethod
    def unique_entries(cls, entries: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(entries)) != len(entries):
            raise ValueError("entry_ids must be unique")
        return entries


class QueueCreateRequest(StrictModel):
    track_id: uuid.UUID


class QueueEntryView(StrictModel):
    id: uuid.UUID
    mode: QueueMode
    status: QueueStatus
    fade_seconds: float
    requested_by: str
    track: PlaylistTrack
    created_at: datetime
    claimed_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None


class PublicTrack(StrictModel):
    id: uuid.UUID
    artist: str
    title: str
    album: str | None
    artwork_url: str | None = None


class NowPlayingResponse(StrictModel):
    stream_url: str
    stream_online: bool
    track: PublicTrack | None
    started_at: datetime | None
    expected_end_at: datetime | None
    progress_seconds: float | None
    heartbeat_at: datetime | None


class PublicStatusResponse(StrictModel):
    online: bool
    heartbeat_at: datetime | None
    message: str | None


class StudioConfigView(StrictModel):
    preferred_mic_device_id: str | None = None
    preferred_mic_label: str | None = None
    mic_hotkey: str
    mic_live: bool
    session_active: bool


class StudioConfigUpdate(StrictModel):
    preferred_mic_device_id: str | None = Field(default=None, max_length=1024)
    preferred_mic_label: str | None = Field(default=None, max_length=255)
    mic_hotkey: str = Field(min_length=1, max_length=100)


class TurnCredentialsView(StrictModel):
    urls: list[str]
    username: str
    credential: str
    expires_at: datetime


class StudioSessionView(StrictModel):
    session_id: uuid.UUID
    publish_token: str
    whip_url: str
    expires_at: datetime
    turn: TurnCredentialsView


class StudioMonitorTokenView(StrictModel):
    token: str
    whep_url: str
    expires_at: datetime
    turn: TurnCredentialsView


class StudioSessionHeartbeat(StrictModel):
    session_id: uuid.UUID


class StudioMicLiveRequest(StrictModel):
    session_id: uuid.UUID
    live: bool


class StudioMicLiveView(StrictModel):
    live: bool


class StudioPlayoutState(StrictModel):
    live: bool
    session_active: bool
    heartbeat_at: datetime | None


class MediaMTXAuthRequest(StrictModel):
    user: str = ""
    password: str = ""
    token: str = ""
    ip: str = ""
    action: str
    path: str
    protocol: str
    id: str = ""
    query: str = ""
    userAgent: str = ""


class PlayoutHeartbeatRequest(StrictModel):
    instance_id: SafeText
    stream_online: bool
    status_message: str | None = Field(default=None, max_length=255)


class PlayoutClaimRequest(StrictModel):
    request_id: uuid.UUID
    instance_id: SafeText


class PlayoutClaimResponse(StrictModel):
    claim_type: Literal["queue", "playlist", "none"]
    track_id: uuid.UUID | None = None
    object_bucket: str | None = None
    object_key: str | None = None
    queue_entry_id: uuid.UUID | None = None
    playlist_entry_id: uuid.UUID | None = None
    artist: str | None = None
    title: str | None = None
    duration_seconds: float | None = None
    replay_gain_db: float | None = None
    claim_token: uuid.UUID | None = None
    lease_expires_at: datetime | None = None


class PlayoutClaimReleaseRequest(StrictModel):
    claim_token: uuid.UUID
    instance_id: SafeText
    reason: str = Field(min_length=1, max_length=500)


class PlayoutClaimRenewRequest(StrictModel):
    claim_token: uuid.UUID
    instance_id: SafeText


class PlayoutClaimLeaseResponse(StrictModel):
    lease_expires_at: datetime


class PlaybackStartRequest(StrictModel):
    playback_id: uuid.UUID
    track_id: uuid.UUID
    claim_token: uuid.UUID | None = None
    queue_entry_id: uuid.UUID | None = None
    playlist_entry_id: uuid.UUID | None = None
    started_at: datetime
    expected_end_at: datetime | None = None
    instance_id: SafeText

    @model_validator(mode="after")
    def only_one_source(self) -> PlaybackStartRequest:
        if self.queue_entry_id and self.playlist_entry_id:
            raise ValueError("only one source entry may be supplied")
        if (self.queue_entry_id or self.playlist_entry_id) and not self.claim_token:
            raise ValueError("a source claim requires claim_token")
        if self.claim_token and not (self.queue_entry_id or self.playlist_entry_id):
            raise ValueError("claim_token requires a source entry")
        if self.started_at.tzinfo is None:
            raise ValueError("started_at must include a timezone")
        if self.expected_end_at:
            if self.expected_end_at.tzinfo is None:
                raise ValueError("expected_end_at must include a timezone")
            if self.expected_end_at <= self.started_at:
                raise ValueError("expected_end_at must be after started_at")
        return self


class PlaybackStartResponse(StrictModel):
    event_id: uuid.UUID


class PlaybackFinishRequest(StrictModel):
    playback_id: uuid.UUID
    outcome: PlaybackOutcome
    finished_at: datetime
    detail: str | None = Field(default=None, max_length=500)

    @field_validator("finished_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("finished_at must include a timezone")
        return value


class AuditRecordView(StrictModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    created_at: datetime
    actor_subject: str
    action: str
    resource_type: str
    resource_id: str | None
    request_id: str
    peer_ip: str | None
    detail: dict[str, Any]


class HealthResponse(StrictModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, str] = Field(default_factory=dict)


class LoginRequest(StrictModel):
    username: str
    password: str


class LoginResponse(StrictModel):
    subject: str
    expires_at: datetime


def multipart_part_count(size_bytes: int, part_size_bytes: int) -> int:
    return math.ceil(size_bytes / part_size_bytes)
