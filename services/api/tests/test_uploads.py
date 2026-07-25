from __future__ import annotations

import uuid

import pytest

from app.models import IngestionJob, IngestionStatus, Track, TrackStatus, UploadMode
from app.schemas import CompletedPart
from app.services.uploads import complete_upload


class FakeStorage:
    def __init__(self, size_bytes: int, *, fail_after_multipart_commit: bool = False) -> None:
        self.size_bytes = size_bytes
        self.fail_after_multipart_commit = fail_after_multipart_commit
        self.multipart_calls = 0

    def complete_multipart(self, **_: object) -> None:
        self.multipart_calls += 1
        if self.fail_after_multipart_commit:
            raise RuntimeError("simulated lost completion response")

    def head_object(self, **_: object) -> dict[str, int]:
        return {"ContentLength": self.size_bytes}


def upload_job(mode: UploadMode) -> tuple[Track, IngestionJob]:
    track_id = uuid.uuid4()
    track = Track(
        id=track_id,
        status=TrackStatus.UPLOADING,
        enabled=True,
        original_filename="batch.mp3",
        object_bucket="media",
        object_key=f"originals/{track_id}/source.mp3",
        content_type="audio/mpeg",
        size_bytes=100_000,
    )
    job = IngestionJob(
        track=track,
        status=IngestionStatus.AWAITING_UPLOAD,
        upload_mode=mode,
        multipart_upload_id="upload-1" if mode == UploadMode.MULTIPART else None,
    )
    return track, job


@pytest.mark.asyncio
async def test_upload_completion_is_idempotent(session_factory) -> None:
    _, job = upload_job(UploadMode.SINGLE)
    storage = FakeStorage(100_000)
    async with session_factory() as session, session.begin():
        session.add(job)
        await session.flush()
        completed = await complete_upload(session, storage, job_id=job.id, parts=[])
        assert completed.status == IngestionStatus.QUEUED

    async with session_factory() as session, session.begin():
        retried = await complete_upload(session, storage, job_id=job.id, parts=[])
        assert retried.status == IngestionStatus.QUEUED
        assert retried.track.status == TrackStatus.QUEUED


@pytest.mark.asyncio
async def test_multipart_lost_response_reconciles_from_final_object(session_factory) -> None:
    _, job = upload_job(UploadMode.MULTIPART)
    storage = FakeStorage(100_000, fail_after_multipart_commit=True)
    async with session_factory() as session, session.begin():
        session.add(job)
        await session.flush()
        completed = await complete_upload(
            session,
            storage,
            job_id=job.id,
            parts=[CompletedPart(part_number=1, etag="abc123")],
        )
        assert completed.status == IngestionStatus.QUEUED
        assert storage.multipart_calls == 1
