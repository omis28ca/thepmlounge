from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db import utcnow
from app.models import (
    PlaybackEvent,
    PlaybackOutcome,
    PlaylistEntry,
    PriorityQueueEntry,
    QueueMode,
    QueueStatus,
    StationState,
    Track,
    TrackStatus,
)
from app.schemas import PlaylistTrack, PlayoutClaimResponse, QueueEntryView
from app.services.playlist import get_station_state, require_playable_track


def _lease_expired(value: datetime | None) -> bool:
    if value is None:
        return True
    now = utcnow()
    if value.tzinfo is None:
        now = now.replace(tzinfo=None)
    return value <= now


def queue_view(entry: PriorityQueueEntry) -> QueueEntryView:
    return QueueEntryView(
        id=entry.id,
        mode=entry.mode,
        status=entry.status,
        fade_seconds=entry.fade_seconds,
        requested_by=entry.requested_by,
        created_at=entry.created_at,
        claimed_at=entry.claimed_at,
        started_at=entry.started_at,
        finished_at=entry.finished_at,
        track=PlaylistTrack(
            id=entry.track.id,
            artist=entry.track.display_artist,
            title=entry.track.display_title,
            duration_seconds=entry.track.duration_seconds,
            status=entry.track.status,
            enabled=entry.track.enabled,
        ),
    )


async def enqueue(
    session: AsyncSession,
    *,
    track_id: uuid.UUID,
    mode: QueueMode,
    fade_seconds: float,
    actor: str,
) -> PriorityQueueEntry:
    track = await require_playable_track(session, track_id)
    entry = PriorityQueueEntry(
        track_id=track_id,
        track=track,
        mode=mode,
        status=QueueStatus.QUEUED,
        fade_seconds=fade_seconds,
        requested_by=actor,
    )
    session.add(entry)
    await session.flush()
    return entry


async def cancel_queue_entry(session: AsyncSession, entry_id: uuid.UUID) -> PriorityQueueEntry:
    entry = await session.scalar(
        select(PriorityQueueEntry)
        .where(PriorityQueueEntry.id == entry_id)
        .options(selectinload(PriorityQueueEntry.track))
        .with_for_update()
    )
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="queue entry not found")
    if entry.status not in {QueueStatus.QUEUED, QueueStatus.CLAIMED}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"cannot cancel a {entry.status.value} queue entry",
        )
    was_claimed = entry.status == QueueStatus.CLAIMED
    entry.status = QueueStatus.CANCELED
    entry.finished_at = utcnow()
    if was_claimed:
        _clear_queue_claim(entry)
    await session.flush()
    return entry


def _claim_response(
    track: Track,
    *,
    queue_entry: PriorityQueueEntry | None = None,
    playlist_entry: PlaylistEntry | None = None,
    claim_token: uuid.UUID,
    lease_expires_at: datetime,
) -> PlayoutClaimResponse:
    return PlayoutClaimResponse(
        claim_type="queue" if queue_entry else "playlist",
        track_id=track.id,
        object_bucket=track.object_bucket,
        object_key=track.object_key,
        queue_entry_id=queue_entry.id if queue_entry else None,
        playlist_entry_id=playlist_entry.id if playlist_entry else None,
        artist=track.display_artist,
        title=track.display_title,
        duration_seconds=track.duration_seconds,
        replay_gain_db=track.replay_gain_db,
        claim_token=claim_token,
        lease_expires_at=lease_expires_at,
    )


def _clear_queue_claim(entry: PriorityQueueEntry) -> None:
    entry.claim_token = None
    entry.claim_request_id = None
    entry.claim_instance = None
    entry.lease_expires_at = None
    entry.claimed_at = None


async def _expire_queue_claims(session: AsyncSession) -> None:
    now = utcnow()
    expired = list(
        (
            await session.scalars(
                select(PriorityQueueEntry)
                .where(
                    PriorityQueueEntry.status == QueueStatus.CLAIMED,
                    PriorityQueueEntry.lease_expires_at < now,
                )
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    for entry in expired:
        entry.status = QueueStatus.QUEUED
        _clear_queue_claim(entry)
    if expired:
        await session.flush()


async def _claim_queue_mode(
    session: AsyncSession,
    *,
    mode: QueueMode,
    request_id: uuid.UUID,
    instance_id: str,
    lease_seconds: int,
) -> PlayoutClaimResponse:
    await _expire_queue_claims(session)
    previous = await session.scalar(
        select(PriorityQueueEntry)
        .where(PriorityQueueEntry.claim_request_id == request_id)
        .options(selectinload(PriorityQueueEntry.track))
        .with_for_update()
    )
    if previous:
        if previous.mode != mode:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="claim request ID was used for a different queue mode",
            )
        if previous.status in {QueueStatus.CLAIMED, QueueStatus.PLAYING}:
            return _claim_response(
                previous.track,
                queue_entry=previous,
                claim_token=previous.claim_token,
                lease_expires_at=previous.lease_expires_at or utcnow(),
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="claim request ID has already completed",
        )

    # Iterative invalid-entry cleanup avoids recursion regardless of stale queue size.
    for _ in range(10_000):
        entry = await session.scalar(
            select(PriorityQueueEntry)
            .where(
                PriorityQueueEntry.status == QueueStatus.QUEUED,
                PriorityQueueEntry.mode == mode,
            )
            .options(selectinload(PriorityQueueEntry.track))
            .order_by(PriorityQueueEntry.created_at, PriorityQueueEntry.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if not entry:
            return PlayoutClaimResponse(claim_type="none")
        if entry.track.status != TrackStatus.READY or not entry.track.enabled:
            entry.status = QueueStatus.FAILED
            entry.failure_message = "Track became unavailable before playback"
            entry.finished_at = utcnow()
            await session.flush()
            continue
        now = utcnow()
        entry.status = QueueStatus.CLAIMED
        entry.claimed_at = now
        entry.claim_token = uuid.uuid4()
        entry.claim_request_id = request_id
        entry.claim_instance = instance_id
        entry.lease_expires_at = now + timedelta(seconds=lease_seconds)
        await session.flush()
        return _claim_response(
            entry.track,
            queue_entry=entry,
            claim_token=entry.claim_token,
            lease_expires_at=entry.lease_expires_at,
        )
    return PlayoutClaimResponse(claim_type="none")


async def claim_interrupt(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
    instance_id: str,
    lease_seconds: int,
) -> PlayoutClaimResponse:
    return await _claim_queue_mode(
        session,
        mode=QueueMode.PLAY_NOW,
        request_id=request_id,
        instance_id=instance_id,
        lease_seconds=lease_seconds,
    )


async def claim_priority(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
    instance_id: str,
    lease_seconds: int,
) -> PlayoutClaimResponse:
    return await _claim_queue_mode(
        session,
        mode=QueueMode.PLAY_NEXT,
        request_id=request_id,
        instance_id=instance_id,
        lease_seconds=lease_seconds,
    )


def _clear_playlist_claim(state: StationState) -> None:
    state.playlist_claim_token = None
    state.playlist_claim_request_id = None
    state.playlist_claim_entry_id = None
    state.playlist_claim_previous_cursor_entry_id = None
    state.playlist_claim_instance = None
    state.playlist_claim_expires_at = None


async def claim_next(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
    instance_id: str,
    lease_seconds: int,
) -> PlayoutClaimResponse:
    state = await get_station_state(session, lock=True)
    now = utcnow()
    if state.playlist_claim_token and state.playlist_claim_expires_at:
        if _lease_expired(state.playlist_claim_expires_at):
            if state.playlist_cursor_entry_id == state.playlist_claim_entry_id:
                state.playlist_cursor_entry_id = state.playlist_claim_previous_cursor_entry_id
            _clear_playlist_claim(state)
            await session.flush()
        elif state.playlist_claim_request_id == request_id:
            entry = await session.scalar(
                select(PlaylistEntry)
                .where(PlaylistEntry.id == state.playlist_claim_entry_id)
                .options(selectinload(PlaylistEntry.track))
            )
            if entry:
                return _claim_response(
                    entry.track,
                    playlist_entry=entry,
                    claim_token=state.playlist_claim_token,
                    lease_expires_at=state.playlist_claim_expires_at,
                )
        else:
            # Only one loop reservation may exist; the caller must start or release it.
            return PlayoutClaimResponse(claim_type="none")

    entries = list(
        (
            await session.scalars(
                select(PlaylistEntry)
                .join(PlaylistEntry.track)
                .where(Track.status == TrackStatus.READY, Track.enabled.is_(True))
                .options(selectinload(PlaylistEntry.track))
                .order_by(PlaylistEntry.position, PlaylistEntry.id)
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    if not entries:
        return PlayoutClaimResponse(claim_type="none")

    next_index = 0
    if state.playlist_cursor_entry_id:
        current_index = next(
            (
                index
                for index, candidate in enumerate(entries)
                if candidate.id == state.playlist_cursor_entry_id
            ),
            None,
        )
        if current_index is not None:
            next_index = (current_index + 1) % len(entries)
    entry = entries[next_index]
    previous_cursor = state.playlist_cursor_entry_id
    state.playlist_cursor_entry_id = entry.id
    state.playlist_claim_token = uuid.uuid4()
    state.playlist_claim_request_id = request_id
    state.playlist_claim_entry_id = entry.id
    state.playlist_claim_previous_cursor_entry_id = previous_cursor
    state.playlist_claim_instance = instance_id
    state.playlist_claim_expires_at = now + timedelta(seconds=lease_seconds)
    await session.flush()
    return _claim_response(
        entry.track,
        playlist_entry=entry,
        claim_token=state.playlist_claim_token,
        lease_expires_at=state.playlist_claim_expires_at,
    )


async def release_claim(
    session: AsyncSession,
    *,
    claim_token: uuid.UUID,
    instance_id: str,
    reason: str,
) -> None:
    queue_entry = await session.scalar(
        select(PriorityQueueEntry)
        .where(PriorityQueueEntry.claim_token == claim_token)
        .with_for_update()
    )
    if queue_entry:
        if queue_entry.claim_instance != instance_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="claim owner mismatch")
        if queue_entry.status == QueueStatus.CLAIMED:
            queue_entry.status = QueueStatus.QUEUED
            queue_entry.failure_message = f"Preparation released: {reason}"[:2000]
            _clear_queue_claim(queue_entry)
            await session.flush()
        return
    state = await get_station_state(session, lock=True)
    if state.playlist_claim_token == claim_token:
        if state.playlist_claim_instance != instance_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="claim owner mismatch")
        if state.playlist_cursor_entry_id == state.playlist_claim_entry_id:
            state.playlist_cursor_entry_id = state.playlist_claim_previous_cursor_entry_id
        _clear_playlist_claim(state)
        await session.flush()
    # Unknown tokens are an idempotent no-op so retrying a lost release is safe.


async def renew_claim(
    session: AsyncSession,
    *,
    claim_token: uuid.UUID,
    instance_id: str,
    lease_seconds: int,
) -> datetime:
    new_expiry = utcnow() + timedelta(seconds=lease_seconds)
    queue_entry = await session.scalar(
        select(PriorityQueueEntry)
        .where(PriorityQueueEntry.claim_token == claim_token)
        .with_for_update()
    )
    if queue_entry:
        if (
            queue_entry.status != QueueStatus.CLAIMED
            or queue_entry.claim_instance != instance_id
            or _lease_expired(queue_entry.lease_expires_at)
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="claim is not renewable"
            )
        queue_entry.lease_expires_at = new_expiry
        await session.flush()
        return new_expiry
    state = await get_station_state(session, lock=True)
    if (
        state.playlist_claim_token == claim_token
        and state.playlist_claim_instance == instance_id
        and not _lease_expired(state.playlist_claim_expires_at)
    ):
        state.playlist_claim_expires_at = new_expiry
        await session.flush()
        return new_expiry
    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="claim is not renewable")


async def start_playback(
    session: AsyncSession,
    *,
    playback_id: uuid.UUID,
    track_id: uuid.UUID,
    claim_token: uuid.UUID | None,
    queue_entry_id: uuid.UUID | None,
    playlist_entry_id: uuid.UUID | None,
    started_at: datetime,
    expected_end_at: datetime | None,
    instance_id: str,
) -> PlaybackEvent:
    existing = await session.scalar(
        select(PlaybackEvent).where(PlaybackEvent.playback_id == playback_id).with_for_update()
    )
    if existing:
        if (
            existing.track_id != track_id
            or existing.queue_entry_id != queue_entry_id
            or existing.playlist_entry_id != playlist_entry_id
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="playback ID was reused with different content",
            )
        return existing
    track = await session.get(Track, track_id)
    if not track:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="track not found")
    if track.status != TrackStatus.READY or not track.enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="claimed track is no longer playable",
        )
    queue_entry = None
    if queue_entry_id:
        queue_entry = await session.get(PriorityQueueEntry, queue_entry_id, with_for_update=True)
        if not queue_entry or queue_entry.track_id != track_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="invalid queue claim")
        if (
            queue_entry.status != QueueStatus.CLAIMED
            or queue_entry.claim_token != claim_token
            or _lease_expired(queue_entry.lease_expires_at)
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="queue claim is not active"
            )
        if queue_entry.claim_instance != instance_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="claim owner mismatch")
        queue_entry.status = QueueStatus.PLAYING
        queue_entry.started_at = started_at
        queue_entry.lease_expires_at = None
    if playlist_entry_id:
        playlist_entry = await session.get(PlaylistEntry, playlist_entry_id)
        if not playlist_entry or playlist_entry.track_id != track_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="invalid playlist claim"
            )
        state = await get_station_state(session, lock=True)
        if (
            state.playlist_claim_token != claim_token
            or state.playlist_claim_entry_id != playlist_entry_id
            or state.playlist_claim_instance != instance_id
            or _lease_expired(state.playlist_claim_expires_at)
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="playlist claim is not active",
            )
        _clear_playlist_claim(state)

    event = PlaybackEvent(
        playback_id=playback_id,
        track_id=track_id,
        queue_entry_id=queue_entry_id,
        playlist_entry_id=playlist_entry_id,
        started_at=started_at,
    )
    session.add(event)
    await session.flush()

    state = await get_station_state(session, lock=True)
    state.now_playing_event_id = event.id
    state.now_playing_track_id = track_id
    state.now_playing_queue_entry_id = queue_entry_id
    state.now_playing_playlist_entry_id = playlist_entry_id
    state.started_at = started_at
    state.expected_end_at = expected_end_at
    state.stream_online = True
    state.heartbeat_at = utcnow()
    state.playout_instance = instance_id
    await session.flush()
    return event


async def finish_playback(
    session: AsyncSession,
    *,
    playback_id: uuid.UUID,
    outcome: PlaybackOutcome,
    finished_at: datetime,
    detail: str | None,
) -> PlaybackEvent:
    event = await session.scalar(
        select(PlaybackEvent).where(PlaybackEvent.playback_id == playback_id).with_for_update()
    )
    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="playback event not found"
        )
    if event.finished_at:
        if event.outcome == outcome:
            return event
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="playback already finished with a different outcome",
        )
    event.finished_at = finished_at
    event.outcome = outcome
    event.detail = detail

    if event.queue_entry_id:
        queue_entry = await session.get(
            PriorityQueueEntry, event.queue_entry_id, with_for_update=True
        )
        if queue_entry:
            queue_entry.status = (
                QueueStatus.PLAYED
                if outcome in {PlaybackOutcome.COMPLETED, PlaybackOutcome.INTERRUPTED}
                else QueueStatus.FAILED
            )
            queue_entry.finished_at = finished_at
            if outcome == PlaybackOutcome.FAILED:
                queue_entry.failure_message = detail or "Playback failed"

    state = await get_station_state(session, lock=True)
    if state.now_playing_event_id == event.id:
        state.now_playing_event_id = None
        state.now_playing_track_id = None
        state.now_playing_queue_entry_id = None
        state.now_playing_playlist_entry_id = None
        state.started_at = None
        state.expected_end_at = None
    await session.flush()
    return event


async def update_heartbeat(
    session: AsyncSession,
    *,
    instance_id: str,
    stream_online: bool,
    status_message: str | None,
) -> StationState:
    state = await get_station_state(session, lock=True)
    state.heartbeat_at = utcnow()
    state.stream_online = stream_online
    state.playout_instance = instance_id
    state.status_message = status_message
    await session.flush()
    return state
