from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.models import (
    IngestionJob,
    IngestionStatus,
    Track,
    TrackStatus,
    UploadMode,
)
from app.schemas import (
    CompletedPart,
    UploadInitiateRequest,
    UploadInitiateResponse,
    UploadPart,
    multipart_part_count,
)
from app.services.storage import ObjectStorage


async def initiate_upload(
    session: AsyncSession,
    storage: ObjectStorage,
    settings: Settings,
    request: UploadInitiateRequest,
) -> tuple[Track, IngestionJob, UploadInitiateResponse]:
    if request.size_bytes > settings.max_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"file exceeds the {settings.max_upload_bytes}-byte upload limit",
        )

    track_id = uuid.uuid4()
    object_key = f"originals/{track_id}/source.mp3"
    mode = (
        UploadMode.MULTIPART
        if request.size_bytes >= settings.multipart_threshold_bytes
        else UploadMode.SINGLE
    )
    track = Track(
        id=track_id,
        status=TrackStatus.UPLOADING,
        original_filename=request.filename,
        object_bucket=settings.s3_bucket,
        object_key=object_key,
        content_type="audio/mpeg",
        size_bytes=request.size_bytes,
    )
    job = IngestionJob(
        track=track,
        status=IngestionStatus.AWAITING_UPLOAD,
        upload_mode=mode,
        expected_checksum_sha256=(
            request.checksum_sha256.lower() if request.checksum_sha256 else None
        ),
    )
    session.add_all([track, job])
    await session.flush()

    required_headers = {
        "Content-Type": request.content_type,
        "x-amz-meta-track-id": str(track.id),
    }
    if request.checksum_sha256:
        required_headers["x-amz-meta-expected-sha256"] = request.checksum_sha256.lower()

    if mode == UploadMode.SINGLE:
        url = await run_in_threadpool(
            storage.presign_single_upload,
            key=object_key,
            content_type=request.content_type,
            track_id=str(track.id),
            expected_sha256=request.checksum_sha256,
        )
        result = UploadInitiateResponse(
            job_id=job.id,
            track_id=track.id,
            mode=mode,
            object_key=object_key,
            expires_in_seconds=settings.s3_presign_ttl_seconds,
            required_headers=required_headers,
            upload_url=url,
        )
        return track, job, result

    part_count = multipart_part_count(request.size_bytes, settings.multipart_part_size_bytes)
    if part_count > 10_000:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="file requires more than 10,000 multipart chunks",
        )
    upload_id = await run_in_threadpool(
        storage.create_multipart_upload,
        key=object_key,
        content_type=request.content_type,
        track_id=str(track.id),
        expected_sha256=request.checksum_sha256,
    )
    job.multipart_upload_id = upload_id
    parts = [
        UploadPart(
            part_number=part_number,
            url=await run_in_threadpool(
                storage.presign_part,
                key=object_key,
                upload_id=upload_id,
                part_number=part_number,
            ),
        )
        for part_number in range(1, part_count + 1)
    ]
    return (
        track,
        job,
        UploadInitiateResponse(
            job_id=job.id,
            track_id=track.id,
            mode=mode,
            object_key=object_key,
            expires_in_seconds=settings.s3_presign_ttl_seconds,
            required_headers={},
            upload_id=upload_id,
            part_size_bytes=settings.multipart_part_size_bytes,
            parts=parts,
        ),
    )


async def complete_upload(
    session: AsyncSession,
    storage: ObjectStorage,
    *,
    job_id: uuid.UUID,
    parts: list[CompletedPart],
) -> IngestionJob:
    job = await session.get(IngestionJob, job_id, with_for_update=True)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ingestion job not found")
    await session.refresh(job, attribute_names=["track"])
    if job.status != IngestionStatus.AWAITING_UPLOAD:
        # Completion is deliberately idempotent. The browser may retry after a
        # response is lost while the object has already queued or even finished
        # ingestion. Canceled jobs are the only terminal state that was never
        # authorized to proceed.
        if job.status != IngestionStatus.CANCELED:
            return job
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"upload cannot be completed from status {job.status.value}",
        )

    if job.upload_mode == UploadMode.SINGLE:
        if parts:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="parts are not accepted for a single upload",
            )
    else:
        if not job.multipart_upload_id or not parts:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="multipart completion requires every uploaded part",
            )
        completed_parts: list[dict[str, Any]] = [
            {"PartNumber": part.part_number, "ETag": part.etag} for part in parts
        ]
        try:
            await run_in_threadpool(
                storage.complete_multipart,
                key=job.track.object_key,
                upload_id=job.multipart_upload_id,
                parts=completed_parts,
            )
        except Exception:
            # Completing a multipart upload is an external side effect. If the
            # object store committed it but the response was lost, a retry sees
            # NoSuchUpload. The HEAD check below reconciles that outcome.
            pass

    try:
        head = await run_in_threadpool(
            storage.head_object,
            bucket=job.track.object_bucket,
            key=job.track.object_key,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="upload completion is not confirmed; retry the same request",
        ) from exc

    actual_size = int(head.get("ContentLength", -1))
    if actual_size != job.track.size_bytes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "uploaded size does not match declaration",
                "actual_size": actual_size,
            },
        )

    job.status = IngestionStatus.QUEUED
    job.progress_percent = 1
    job.error_code = None
    job.error_message = None
    job.track.status = TrackStatus.QUEUED
    await session.flush()
    return job


async def abort_upload(
    session: AsyncSession,
    storage: ObjectStorage,
    *,
    job_id: uuid.UUID,
) -> IngestionJob:
    job = await session.get(IngestionJob, job_id, with_for_update=True)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ingestion job not found")
    await session.refresh(job, attribute_names=["track"])
    if job.status != IngestionStatus.AWAITING_UPLOAD:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="upload is not pending")
    if job.upload_mode == UploadMode.MULTIPART and job.multipart_upload_id:
        await run_in_threadpool(
            storage.abort_multipart,
            key=job.track.object_key,
            upload_id=job.multipart_upload_id,
        )
    job.status = IngestionStatus.CANCELED
    job.track.status = TrackStatus.FAILED
    job.track.enabled = False
    job.track.failure_code = "upload_canceled"
    job.track.failure_message = "Upload canceled by administrator"
    await session.flush()
    return job
