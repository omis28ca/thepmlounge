from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.models import PlaylistEntry, Track, TrackStatus
from app.services.playlist import append_ready_track, get_playlist, reorder


def track(name: str) -> Track:
    track_id = uuid.uuid4()
    return Track(
        id=track_id,
        status=TrackStatus.READY,
        enabled=True,
        original_filename=f"{name}.mp3",
        object_bucket="media",
        object_key=f"originals/{track_id}/source.mp3",
        content_type="audio/mpeg",
        size_bytes=100_000,
        artist="Artist",
        title=name,
    )


@pytest.mark.asyncio
async def test_auto_append_is_idempotent_and_reorder_is_versioned(session_factory) -> None:
    first, second = track("First"), track("Second")
    async with session_factory() as session, session.begin():
        session.add_all([first, second])
        first_entry, was_added = await append_ready_track(
            session, track=first, actor="system:ingestion"
        )
        same_entry, was_added_again = await append_ready_track(
            session, track=first, actor="system:ingestion"
        )
        second_entry, _ = await append_ready_track(session, track=second, actor="system:ingestion")
        assert was_added is True
        assert was_added_again is False
        assert same_entry.id == first_entry.id
        assert int(await session.scalar(select(func.count()).select_from(PlaylistEntry)) or 0) == 2

    async with session_factory() as session, session.begin():
        current = await get_playlist(session)
        changed = await reorder(
            session,
            entry_ids=[second_entry.id, first_entry.id],
            expected_version=current.version,
        )
        assert [item.track.title for item in changed.entries] == ["Second", "First"]
        assert changed.version == current.version + 1
