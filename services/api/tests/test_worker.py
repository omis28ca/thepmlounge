from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.models import (
    IngestionJob,
    IngestionStatus,
    PlaylistEntry,
    Track,
    TrackStatus,
    UploadMode,
)
from app.worker.analysis import AudioAnalysis
from app.worker.main import IngestionWorker
from app.worker.recognition.base import NullRecognizer


@pytest.mark.asyncio
async def test_stale_job_recovery_is_periodic() -> None:
    worker = object.__new__(IngestionWorker)
    worker.settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        ingestion_lock_timeout_seconds=60,
    )
    calls = 0

    async def fake_recovery() -> int:
        nonlocal calls
        calls += 1
        return 1

    worker.recover_stale_jobs = fake_recovery
    next_recovery_at = await worker._recover_stale_jobs_if_due(0.0)
    assert calls == 1
    assert next_recovery_at > 0

    unchanged = await worker._recover_stale_jobs_if_due(next_recovery_at)
    assert unchanged == next_recovery_at
    assert calls == 1

    await worker._recover_stale_jobs_if_due(0.0)
    assert calls == 2


@pytest.mark.asyncio
async def test_valid_audio_is_playable_without_recognition_or_duplicate_review(
    session_factory,
) -> None:
    worker = object.__new__(IngestionWorker)
    worker.settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        auto_add_ready_tracks=False,
    )
    worker.session_factory = session_factory
    worker.recognizer = NullRecognizer()

    first_id = uuid.uuid4()
    second_id = uuid.uuid4()
    first_job_id = uuid.uuid4()
    second_job_id = uuid.uuid4()
    async with session_factory() as session, session.begin():
        first = Track(
            id=first_id,
            status=TrackStatus.PROCESSING,
            enabled=True,
            original_filename="first upload.mp3",
            object_bucket="media",
            object_key=f"originals/{first_id}/source.mp3",
            content_type="audio/mpeg",
            size_bytes=100_000,
        )
        second = Track(
            id=second_id,
            status=TrackStatus.PROCESSING,
            enabled=True,
            original_filename="same song again.mp3",
            object_bucket="media",
            object_key=f"originals/{second_id}/source.mp3",
            content_type="audio/mpeg",
            size_bytes=100_000,
        )
        session.add_all(
            [
                first,
                second,
                IngestionJob(
                    id=first_job_id,
                    track=first,
                    status=IngestionStatus.PROCESSING,
                    upload_mode=UploadMode.SINGLE,
                    progress_percent=50,
                ),
                IngestionJob(
                    id=second_job_id,
                    track=second,
                    status=IngestionStatus.PROCESSING,
                    upload_mode=UploadMode.SINGLE,
                    progress_percent=50,
                ),
            ]
        )

    analysis = AudioAnalysis(
        duration_seconds=180,
        codec_name="mp3",
        bitrate_kbps=192,
        sample_rate_hz=44_100,
        channels=2,
        integrated_lufs=-19,
        true_peak_dbfs=-3,
        loudness_range_lu=8,
        replay_gain_db=5,
        checksum_sha256="a" * 64,
        source_tags={},
        raw_loudness={},
    )
    await worker.complete(first_job_id, analysis, None, "recognition unavailable")
    await worker.complete(second_job_id, analysis, None, "recognition unavailable")

    async with session_factory() as session:
        first = await session.get(Track, first_id)
        second = await session.get(Track, second_id)
        first_job = await session.get(IngestionJob, first_job_id)
        second_job = await session.get(IngestionJob, second_job_id)
        playlist_count = int(
            await session.scalar(select(func.count()).select_from(PlaylistEntry)) or 0
        )

        assert first.status == TrackStatus.READY
        assert second.status == TrackStatus.READY
        assert first.title == "first upload"
        assert second.title == "same song again"
        assert second.duplicate_of == first.id
        assert first.failure_code is None
        assert second.failure_code is None
        assert first_job.status == IngestionStatus.COMPLETE
        assert second_job.status == IngestionStatus.COMPLETE
        assert playlist_count == 0
