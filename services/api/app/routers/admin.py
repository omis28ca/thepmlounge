from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.audit import add_audit_record
from app.db import get_session, utcnow
from app.models import (
    AuditRecord,
    ContentFingerprint,
    IngestionJob,
    IngestionStatus,
    PlaylistEntry,
    PriorityQueueEntry,
    QueueMode,
    QueueStatus,
    Track,
    TrackStatus,
)
from app.schemas import (
    AuditRecordView,
    IngestionJobView,
    PlaylistAddRequest,
    PlaylistBulkAddRequest,
    PlaylistBulkAddResponse,
    PlaylistReorderRequest,
    PlaylistView,
    QueueCreateRequest,
    QueueEntryView,
    StudioConfigUpdate,
    StudioConfigView,
    StudioMicLiveRequest,
    StudioMicLiveView,
    StudioMonitorTokenView,
    StudioSessionHeartbeat,
    StudioSessionView,
    TrackApprovalRequest,
    TrackDetail,
    TrackPage,
    TrackPatch,
    TrackSummary,
    TurnCredentialsView,
    UploadCompleteRequest,
    UploadInitiateRequest,
    UploadInitiateResponse,
)
from app.security import AdminIdentity, require_admin
from app.services.playlist import (
    add_track,
    add_tracks,
    append_ready_track,
    get_playlist,
    get_station_state,
    place_track_first,
    remove_entry,
    reorder,
)
from app.services.playout import cancel_queue_entry, enqueue, queue_view
from app.services.studio import (
    StudioSessionError,
    close_studio_session,
    create_monitor_token,
    create_publish_token,
    create_turn_credentials,
    get_studio_state,
    heartbeat_studio_session,
    read_studio_snapshot,
    set_studio_mic_live,
    start_studio_session,
    update_studio_config,
)
from app.services.uploads import abort_upload, complete_upload, initiate_upload

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


@router.get("/me")
async def me(identity: AdminIdentity = Depends(require_admin)) -> dict[str, str]:
    return {"subject": identity.subject, "auth_source": identity.source}


@router.get("/studio/config", response_model=StudioConfigView)
async def read_studio_config(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> StudioConfigView:
    async with session.begin():
        state = await get_studio_state(session)
        snapshot = await read_studio_snapshot(session, request.app.state.settings)
        return StudioConfigView(
            preferred_mic_device_id=state.preferred_mic_device_id,
            preferred_mic_label=state.preferred_mic_label,
            mic_hotkey=state.mic_hotkey,
            mic_live=snapshot.live,
            session_active=snapshot.session_active,
        )


@router.put("/studio/config", response_model=StudioConfigView)
async def save_studio_config(
    body: StudioConfigUpdate,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> StudioConfigView:
    async with session.begin():
        try:
            state = await update_studio_config(
                session,
                preferred_mic_device_id=body.preferred_mic_device_id,
                preferred_mic_label=body.preferred_mic_label,
                mic_hotkey=body.mic_hotkey,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        snapshot = await read_studio_snapshot(session, request.app.state.settings)
        add_audit_record(
            session,
            request,
            identity,
            action="studio.config.update",
            resource_type="studio",
            resource_id="main",
            detail={
                "preferred_microphone": state.preferred_mic_label,
                "mic_hotkey": state.mic_hotkey,
            },
        )
        return StudioConfigView(
            preferred_mic_device_id=state.preferred_mic_device_id,
            preferred_mic_label=state.preferred_mic_label,
            mic_hotkey=state.mic_hotkey,
            mic_live=snapshot.live,
            session_active=snapshot.session_active,
        )


def _turn_credentials(settings, subject: str) -> TurnCredentialsView:
    username, credential, expires_at = create_turn_credentials(settings, subject=subject)
    return TurnCredentialsView(
        urls=list(settings.turn_url_list),
        username=username,
        credential=credential,
        expires_at=datetime.fromtimestamp(expires_at, tz=UTC),
    )


@router.post("/studio/session", response_model=StudioSessionView, status_code=201)
async def create_studio_session(
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> StudioSessionView:
    async with session.begin():
        _, session_id = await start_studio_session(session, subject=identity.subject)
        token, expires_at = create_publish_token(
            request.app.state.settings,
            session_id=session_id,
            subject=identity.subject,
        )
        add_audit_record(
            session,
            request,
            identity,
            action="studio.session.start",
            resource_type="studio_session",
            resource_id=str(session_id),
        )
        return StudioSessionView(
            session_id=session_id,
            publish_token=token,
            whip_url="/studio-webrtc/studio-mic/whip",
            expires_at=expires_at,
            turn=_turn_credentials(request.app.state.settings, identity.subject),
        )


@router.post("/studio/monitor-token", response_model=StudioMonitorTokenView)
async def create_studio_monitor_token(
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
) -> StudioMonitorTokenView:
    token, expires_at = create_monitor_token(
        request.app.state.settings,
        subject=identity.subject,
    )
    return StudioMonitorTokenView(
        token=token,
        whep_url="/studio-webrtc/studio-program/whep",
        expires_at=expires_at,
        turn=_turn_credentials(request.app.state.settings, identity.subject),
    )


@router.post(
    "/studio/session/heartbeat",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def studio_session_heartbeat(
    body: StudioSessionHeartbeat,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    async with session.begin():
        try:
            await heartbeat_studio_session(
                session,
                session_id=body.session_id,
                subject=identity.subject,
            )
        except StudioSessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.put("/studio/mic-live", response_model=StudioMicLiveView)
async def change_studio_mic_live(
    body: StudioMicLiveRequest,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> StudioMicLiveView:
    async with session.begin():
        try:
            state = await set_studio_mic_live(
                session,
                request.app.state.settings,
                session_id=body.session_id,
                subject=identity.subject,
                live=body.live,
            )
        except StudioSessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        add_audit_record(
            session,
            request,
            identity,
            action="studio.mic.live" if state.mic_live else "studio.mic.ready",
            resource_type="studio_session",
            resource_id=str(body.session_id),
        )
        return StudioMicLiveView(live=state.mic_live)


@router.delete(
    "/studio/session/{session_id}",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def delete_studio_session(
    session_id: uuid.UUID,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    async with session.begin():
        try:
            await close_studio_session(
                session,
                session_id=session_id,
                subject=identity.subject,
            )
        except StudioSessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        add_audit_record(
            session,
            request,
            identity,
            action="studio.session.close",
            resource_type="studio_session",
            resource_id=str(session_id),
        )


@router.get("/tracks", response_model=TrackPage)
async def list_tracks(
    q: str | None = Query(default=None, min_length=1, max_length=100),
    track_status: TrackStatus | None = Query(default=None, alias="status"),
    in_loop: bool | None = None,
    include_archived: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10_000_000),
    session: AsyncSession = Depends(get_session),
) -> TrackPage:
    filters = []
    if not include_archived:
        filters.append(Track.status != TrackStatus.ARCHIVED)
    if track_status:
        filters.append(Track.status == track_status)
    if in_loop is not None:
        loop_membership = (
            select(PlaylistEntry.id).where(PlaylistEntry.track_id == Track.id).exists()
        )
        filters.append(loop_membership if in_loop else ~loop_membership)
    if q:
        pattern = f"%{q.strip()}%"
        filters.append(
            or_(
                Track.artist.ilike(pattern),
                Track.title.ilike(pattern),
                Track.album.ilike(pattern),
                Track.original_filename.ilike(pattern),
            )
        )
    total = int(await session.scalar(select(func.count()).select_from(Track).where(*filters)) or 0)
    tracks = list(
        (
            await session.scalars(
                select(Track)
                .where(*filters)
                .order_by(Track.created_at.desc(), Track.id)
                .offset(offset)
                .limit(limit)
            )
        ).all()
    )
    return TrackPage(
        items=[TrackSummary.model_validate(track) for track in tracks],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/tracks/{track_id}", response_model=TrackDetail)
async def get_track(
    track_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> TrackDetail:
    track = await session.get(Track, track_id)
    if not track:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="track not found")
    return TrackDetail.model_validate(track)


@router.patch("/tracks/{track_id}", response_model=TrackDetail)
async def patch_track(
    track_id: uuid.UUID,
    body: TrackPatch,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> TrackDetail:
    async with session.begin():
        track = await session.get(Track, track_id, with_for_update=True)
        if not track:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="track not found")
        if track.status == TrackStatus.ARCHIVED:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="track is archived")
        changes = body.model_dump(exclude_unset=True)
        for field, value in changes.items():
            setattr(track, field, value)
        add_audit_record(
            session,
            request,
            identity,
            action="track.update",
            resource_type="track",
            resource_id=str(track.id),
            detail={"fields": sorted(changes)},
        )
        await session.flush()
        return TrackDetail.model_validate(track)


@router.delete(
    "/tracks/{track_id}",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def permanently_delete_track(
    track_id: uuid.UUID,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    async with session.begin():
        station = await get_station_state(session, lock=True)
        track = await session.get(Track, track_id, with_for_update=True)
        if not track:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="track not found")
        if track.media_deleted_at:
            return
        if station.now_playing_track_id == track_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="wait until this song finishes before deleting it",
            )
        if track.status not in {TrackStatus.READY, TrackStatus.ARCHIVED}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="only songs in the library can be permanently deleted",
            )
        playlist_entry_id = await session.scalar(
            select(PlaylistEntry.id).where(PlaylistEntry.track_id == track_id)
        )
        if playlist_entry_id:
            await remove_entry(session, playlist_entry_id)
        await session.execute(
            update(PriorityQueueEntry)
            .where(
                PriorityQueueEntry.track_id == track_id,
                PriorityQueueEntry.status.in_([QueueStatus.QUEUED, QueueStatus.CLAIMED]),
            )
            .values(status=QueueStatus.CANCELED, finished_at=utcnow())
        )
        try:
            removed_versions = await run_in_threadpool(
                request.app.state.storage.purge_object,
                bucket=track.object_bucket,
                key=track.object_key,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="the song could not be removed from storage; nothing was changed",
            ) from exc
        await session.execute(
            delete(ContentFingerprint).where(ContentFingerprint.track_id == track_id)
        )
        deleted_at = utcnow()
        track.status = TrackStatus.ARCHIVED
        track.enabled = False
        track.archived_at = deleted_at
        track.media_deleted_at = deleted_at
        add_audit_record(
            session,
            request,
            identity,
            action="track.delete_permanently",
            resource_type="track",
            resource_id=str(track.id),
            detail={
                "original_filename": track.original_filename,
                "stored_versions_removed": removed_versions,
            },
        )


@router.post("/tracks/{track_id}/restore", response_model=TrackDetail)
async def restore_track(
    track_id: uuid.UUID,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> TrackDetail:
    async with session.begin():
        track = await session.get(Track, track_id, with_for_update=True)
        if not track:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="track not found")
        if track.status != TrackStatus.ARCHIVED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="track is not archived"
            )
        if track.media_deleted_at:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="track media was permanently deleted and cannot be restored",
            )
        was_fully_approved = bool(
            track.analyzed_at
            and track.artist
            and track.artist.strip()
            and track.title
            and track.title.strip()
            and not track.failure_code
        )
        track.status = TrackStatus.READY if was_fully_approved else TrackStatus.NEEDS_REVIEW
        track.enabled = True
        track.archived_at = None
        add_audit_record(
            session,
            request,
            identity,
            action="track.restore",
            resource_type="track",
            resource_id=str(track.id),
        )
        await session.flush()
        return TrackDetail.model_validate(track)


@router.post("/tracks/{track_id}/approve", response_model=TrackDetail)
async def approve_track(
    track_id: uuid.UUID,
    request: Request,
    body: TrackApprovalRequest | None = None,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> TrackDetail:
    async with session.begin():
        track = await session.get(Track, track_id, with_for_update=True)
        if not track:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="track not found")
        if track.status != TrackStatus.NEEDS_REVIEW:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="only a track needing review can be approved",
            )
        if (
            not track.artist
            or not track.artist.strip()
            or not track.title
            or not track.title.strip()
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="artist and title are required before approval",
            )
        duplicate_of = track.duplicate_of
        acknowledge_duplicate = bool(body and body.acknowledge_duplicate)
        if (
            track.failure_code == "possible_duplicate"
            and duplicate_of
            and not acknowledge_duplicate
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "message": "explicit duplicate acknowledgement is required",
                    "duplicate_of": str(duplicate_of),
                },
            )
        track.artist = track.artist.strip()
        track.title = track.title.strip()
        track.status = TrackStatus.READY
        track.enabled = True
        if duplicate_of and acknowledge_duplicate:
            analysis_metadata = dict(track.analysis_metadata)
            analysis_metadata["duplicate_review"] = {
                "acknowledged": True,
                "actor": identity.subject,
                "at": utcnow().isoformat(),
            }
            track.analysis_metadata = analysis_metadata
        track.failure_code = None
        track.failure_message = None
        await session.execute(
            update(IngestionJob)
            .where(
                IngestionJob.track_id == track.id,
                IngestionJob.status == IngestionStatus.NEEDS_REVIEW,
            )
            .values(
                status=IngestionStatus.COMPLETE,
                error_code=None,
                error_message=None,
                progress_percent=100,
            )
        )
        auto_added = False
        if request.app.state.settings.auto_add_ready_tracks:
            _, auto_added = await append_ready_track(
                session,
                track=track,
                actor=identity.subject,
            )
        add_audit_record(
            session,
            request,
            identity,
            action="track.approve",
            resource_type="track",
            resource_id=str(track.id),
            detail={
                "auto_added_to_playlist": auto_added,
                "duplicate_acknowledged": bool(duplicate_of and acknowledge_duplicate),
                "duplicate_of": str(duplicate_of) if duplicate_of else None,
            },
        )
        await session.flush()
        return TrackDetail.model_validate(track)


@router.post(
    "/uploads/initiate",
    response_model=UploadInitiateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_upload(
    body: UploadInitiateRequest,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> UploadInitiateResponse:
    async with session.begin():
        track, job, response = await initiate_upload(
            session, request.app.state.storage, request.app.state.settings, body
        )
        add_audit_record(
            session,
            request,
            identity,
            action="upload.initiate",
            resource_type="ingestion_job",
            resource_id=str(job.id),
            detail={"track_id": str(track.id), "size_bytes": track.size_bytes},
        )
        return response


@router.post("/uploads/{job_id}/complete", response_model=IngestionJobView)
async def finish_upload(
    job_id: uuid.UUID,
    body: UploadCompleteRequest,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> IngestionJobView:
    async with session.begin():
        job = await complete_upload(
            session, request.app.state.storage, job_id=job_id, parts=body.parts
        )
        add_audit_record(
            session,
            request,
            identity,
            action="upload.complete",
            resource_type="ingestion_job",
            resource_id=str(job.id),
            detail={"track_id": str(job.track_id)},
        )
        return IngestionJobView.model_validate(job)


@router.delete(
    "/uploads/{job_id}",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def cancel_upload(
    job_id: uuid.UUID,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    async with session.begin():
        job = await abort_upload(session, request.app.state.storage, job_id=job_id)
        add_audit_record(
            session,
            request,
            identity,
            action="upload.cancel",
            resource_type="ingestion_job",
            resource_id=str(job.id),
        )


@router.get("/ingestion-jobs", response_model=list[IngestionJobView])
async def list_ingestion_jobs(
    job_status: IngestionStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> list[IngestionJobView]:
    statement = select(IngestionJob)
    if job_status:
        statement = statement.where(IngestionJob.status == job_status)
    jobs = list(
        (
            await session.scalars(statement.order_by(IngestionJob.created_at.desc()).limit(limit))
        ).all()
    )
    return [IngestionJobView.model_validate(job) for job in jobs]


@router.post("/ingestion-jobs/{job_id}/retry", response_model=IngestionJobView)
async def retry_ingestion_job(
    job_id: uuid.UUID,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> IngestionJobView:
    async with session.begin():
        job = await session.get(IngestionJob, job_id, with_for_update=True)
        if not job:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="job not found")
        await session.refresh(job, attribute_names=["track"])
        if job.status not in {IngestionStatus.FAILED, IngestionStatus.NEEDS_REVIEW}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="only failed or review jobs may be retried",
            )
        job.status = IngestionStatus.QUEUED
        job.progress_percent = 1
        job.error_code = None
        job.error_message = None
        job.locked_at = None
        job.worker_id = None
        job.track.status = TrackStatus.QUEUED
        job.track.failure_code = None
        job.track.failure_message = None
        add_audit_record(
            session,
            request,
            identity,
            action="ingestion.retry",
            resource_type="ingestion_job",
            resource_id=str(job.id),
        )
        await session.flush()
        return IngestionJobView.model_validate(job)


@router.get("/playlist", response_model=PlaylistView)
async def read_playlist(session: AsyncSession = Depends(get_session)) -> PlaylistView:
    return await get_playlist(session)


@router.post("/playlist/entries", response_model=PlaylistView, status_code=201)
async def create_playlist_entry(
    body: PlaylistAddRequest,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> PlaylistView:
    async with session.begin():
        entry, version = await add_track(
            session,
            track_id=body.track_id,
            position=body.position,
            actor=identity.subject,
        )
        add_audit_record(
            session,
            request,
            identity,
            action="playlist.add",
            resource_type="playlist_entry",
            resource_id=str(entry.id),
            detail={"track_id": str(body.track_id), "version": version},
        )
    return await get_playlist(session)


@router.post("/playlist/entries/bulk", response_model=PlaylistBulkAddResponse)
async def create_playlist_entries_bulk(
    body: PlaylistBulkAddRequest,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> PlaylistBulkAddResponse:
    async with session.begin():
        added_count, already_present_count, playlist = await add_tracks(
            session,
            track_ids=body.track_ids,
            actor=identity.subject,
        )
        add_audit_record(
            session,
            request,
            identity,
            action="playlist.bulk_add",
            resource_type="playlist",
            resource_id="main",
            detail={
                "track_ids": [str(track_id) for track_id in body.track_ids],
                "added_count": added_count,
                "already_present_count": already_present_count,
                "version": playlist.version,
            },
        )
        return PlaylistBulkAddResponse(
            added_count=added_count,
            already_present_count=already_present_count,
            playlist=playlist,
        )


@router.put("/playlist/order", response_model=PlaylistView)
async def reorder_playlist(
    body: PlaylistReorderRequest,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> PlaylistView:
    async with session.begin():
        result = await reorder(session, entry_ids=body.entry_ids, expected_version=body.version)
        add_audit_record(
            session,
            request,
            identity,
            action="playlist.reorder",
            resource_type="playlist",
            resource_id="main",
            detail={"version": result.version, "entry_count": len(result.entries)},
        )
        return result


@router.delete(
    "/playlist/entries/{entry_id}",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def delete_playlist_entry(
    entry_id: uuid.UUID,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    async with session.begin():
        version = await remove_entry(session, entry_id)
        add_audit_record(
            session,
            request,
            identity,
            action="playlist.remove",
            resource_type="playlist_entry",
            resource_id=str(entry_id),
            detail={"version": version},
        )


async def _queue_create(
    mode: QueueMode,
    body: QueueCreateRequest,
    request: Request,
    identity: AdminIdentity,
    session: AsyncSession,
) -> QueueEntryView:
    async with session.begin():
        playlist_version = None
        moved_to_front = False
        if mode == QueueMode.PLAY_NOW:
            _, playlist_version, moved_to_front = await place_track_first(
                session,
                track_id=body.track_id,
                actor=identity.subject,
            )
        entry = await enqueue(
            session,
            track_id=body.track_id,
            mode=mode,
            fade_seconds=request.app.state.settings.crossfade_seconds,
            actor=identity.subject,
        )
        add_audit_record(
            session,
            request,
            identity,
            action=f"queue.{mode.value}",
            resource_type="priority_queue_entry",
            resource_id=str(entry.id),
            detail={
                "track_id": str(body.track_id),
                "transition_seconds": request.app.state.settings.crossfade_seconds,
                "playlist_version": playlist_version,
                "moved_to_front": moved_to_front,
            },
        )
        return queue_view(entry)


@router.post("/queue/play-next", response_model=QueueEntryView, status_code=201)
async def play_next(
    body: QueueCreateRequest,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> QueueEntryView:
    return await _queue_create(QueueMode.PLAY_NEXT, body, request, identity, session)


@router.post("/queue/play-now", response_model=QueueEntryView, status_code=201)
async def play_now(
    body: QueueCreateRequest,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> QueueEntryView:
    return await _queue_create(QueueMode.PLAY_NOW, body, request, identity, session)


@router.get("/queue", response_model=list[QueueEntryView])
async def list_queue(
    include_history: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> list[QueueEntryView]:
    statement = select(PriorityQueueEntry).options(selectinload(PriorityQueueEntry.track))
    if not include_history:
        statement = statement.where(
            PriorityQueueEntry.status.in_(
                [QueueStatus.QUEUED, QueueStatus.CLAIMED, QueueStatus.PLAYING]
            )
        )
    entries = list(
        (
            await session.scalars(
                statement.order_by(PriorityQueueEntry.created_at, PriorityQueueEntry.id).limit(
                    limit
                )
            )
        ).all()
    )
    return [queue_view(entry) for entry in entries]


@router.delete("/queue/{entry_id}", response_model=QueueEntryView)
async def cancel_queued_track(
    entry_id: uuid.UUID,
    request: Request,
    identity: AdminIdentity = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> QueueEntryView:
    async with session.begin():
        entry = await cancel_queue_entry(session, entry_id)
        add_audit_record(
            session,
            request,
            identity,
            action="queue.cancel",
            resource_type="priority_queue_entry",
            resource_id=str(entry.id),
        )
        return queue_view(entry)


@router.get("/audit", response_model=list[AuditRecordView])
async def audit_log(
    before: datetime | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> list[AuditRecordView]:
    statement = select(AuditRecord)
    if before:
        statement = statement.where(AuditRecord.created_at < before)
    records = list(
        (
            await session.scalars(
                statement.order_by(AuditRecord.created_at.desc(), AuditRecord.id).limit(limit)
            )
        ).all()
    )
    return [AuditRecordView.model_validate(record) for record in records]
