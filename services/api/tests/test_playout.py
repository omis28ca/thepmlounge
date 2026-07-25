from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.db import utcnow
from app.models import (
    PlaybackOutcome,
    PriorityQueueEntry,
    QueueMode,
    QueueStatus,
    Track,
    TrackStatus,
)
from app.services.playlist import append_ready_track, get_station_state
from app.services.playout import (
    claim_interrupt,
    claim_next,
    finish_playback,
    release_claim,
    start_playback,
)


def make_track(name: str, status: TrackStatus = TrackStatus.READY) -> Track:
    track_id = uuid.uuid4()
    return Track(
        id=track_id,
        status=status,
        enabled=status == TrackStatus.READY,
        original_filename=f"{name}.mp3",
        object_bucket="media",
        object_key=f"originals/{track_id}/source.mp3",
        content_type="audio/mpeg",
        size_bytes=100_000,
        artist="Artist",
        title=name,
        duration_seconds=180,
    )


@pytest.mark.asyncio
async def test_queue_claim_skips_invalid_iteratively_and_release_requeues(session_factory) -> None:
    invalid = [make_track(f"invalid-{index}", TrackStatus.ARCHIVED) for index in range(12)]
    valid = make_track("valid")
    async with session_factory() as session, session.begin():
        session.add_all([*invalid, valid])
        await session.flush()
        session.add_all(
            [
                PriorityQueueEntry(
                    track_id=item.id,
                    mode=QueueMode.PLAY_NOW,
                    status=QueueStatus.QUEUED,
                    requested_by="owner",
                    fade_seconds=2,
                )
                for item in [*invalid, valid]
            ]
        )

    request_id = uuid.uuid4()
    async with session_factory() as session, session.begin():
        first = await claim_interrupt(
            session,
            request_id=request_id,
            instance_id="playout-a",
            lease_seconds=90,
        )
        retry = await claim_interrupt(
            session,
            request_id=request_id,
            instance_id="playout-a",
            lease_seconds=90,
        )
        assert first.track_id == valid.id
        assert retry.claim_token == first.claim_token
        await release_claim(
            session,
            claim_token=first.claim_token,
            instance_id="playout-a",
            reason="download failed",
        )

    async with session_factory() as session:
        entry = await session.scalar(
            select(PriorityQueueEntry).where(PriorityQueueEntry.track_id == valid.id)
        )
        assert entry.status == QueueStatus.QUEUED
        assert entry.claim_token is None


@pytest.mark.asyncio
async def test_playlist_release_rolls_back_and_events_are_idempotent(session_factory) -> None:
    media = make_track("loop")
    async with session_factory() as session, session.begin():
        session.add(media)
        await session.flush()
        playlist_entry, _ = await append_ready_track(session, track=media, actor="system:ingestion")

    async with session_factory() as session, session.begin():
        claim = await claim_next(
            session,
            request_id=uuid.uuid4(),
            instance_id="playout-a",
            lease_seconds=90,
        )
        await release_claim(
            session,
            claim_token=claim.claim_token,
            instance_id="playout-a",
            reason="cache unavailable",
        )
        state = await get_station_state(session)
        assert state.playlist_cursor_entry_id is None

    async with session_factory() as session, session.begin():
        claim = await claim_next(
            session,
            request_id=uuid.uuid4(),
            instance_id="playout-a",
            lease_seconds=90,
        )
        playback_id = uuid.uuid4()
        started_at = utcnow()
        event = await start_playback(
            session,
            playback_id=playback_id,
            track_id=media.id,
            claim_token=claim.claim_token,
            queue_entry_id=None,
            playlist_entry_id=playlist_entry.id,
            started_at=started_at,
            expected_end_at=started_at + timedelta(seconds=180),
            instance_id="playout-a",
        )
        retry = await start_playback(
            session,
            playback_id=playback_id,
            track_id=media.id,
            claim_token=claim.claim_token,
            queue_entry_id=None,
            playlist_entry_id=playlist_entry.id,
            started_at=started_at,
            expected_end_at=started_at + timedelta(seconds=180),
            instance_id="playout-a",
        )
        assert retry.id == event.id

    async with session_factory() as session, session.begin():
        finished = utcnow()
        event = await finish_playback(
            session,
            playback_id=playback_id,
            outcome=PlaybackOutcome.COMPLETED,
            finished_at=finished,
            detail=None,
        )
        retry = await finish_playback(
            session,
            playback_id=playback_id,
            outcome=PlaybackOutcome.COMPLETED,
            finished_at=finished,
            detail=None,
        )
        assert retry.id == event.id


@pytest.mark.asyncio
async def test_start_rejects_an_expired_playlist_lease(session_factory) -> None:
    media = make_track("expired")
    async with session_factory() as session, session.begin():
        session.add(media)
        await session.flush()
        playlist_entry, _ = await append_ready_track(session, track=media, actor="system:ingestion")
        claim = await claim_next(
            session,
            request_id=uuid.uuid4(),
            instance_id="playout-a",
            lease_seconds=90,
        )
        state = await get_station_state(session)
        state.playlist_claim_expires_at = utcnow() - timedelta(seconds=1)
        with pytest.raises(HTTPException) as error:
            await start_playback(
                session,
                playback_id=uuid.uuid4(),
                track_id=media.id,
                claim_token=claim.claim_token,
                queue_entry_id=None,
                playlist_entry_id=playlist_entry.id,
                started_at=utcnow(),
                expected_end_at=utcnow() + timedelta(seconds=180),
                instance_id="playout-a",
            )
        assert error.value.status_code == 409
