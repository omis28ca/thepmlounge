from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.models import PlaylistEntry, Track, TrackStatus
from app.services.playlist import (
    append_ready_track,
    get_playlist,
    place_track_first,
    reorder,
)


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


@pytest.mark.asyncio
async def test_play_now_places_existing_or_new_track_first(session_factory) -> None:
    first, second, third = track("First"), track("Second"), track("Third")
    async with session_factory() as session, session.begin():
        session.add_all([first, second, third])
        await append_ready_track(session, track=first, actor="owner")
        await append_ready_track(session, track=second, actor="owner")

    async with session_factory() as session, session.begin():
        _, moved_version, moved = await place_track_first(
            session,
            track_id=second.id,
            actor="owner",
        )
        assert moved is True

    async with session_factory() as session, session.begin():
        _, added_version, added = await place_track_first(
            session,
            track_id=third.id,
            actor="owner",
        )
        assert added is True
        assert added_version == moved_version + 1

    async with session_factory() as session, session.begin():
        _, unchanged_version, changed = await place_track_first(
            session,
            track_id=third.id,
            actor="owner",
        )
        current = await get_playlist(session)
        assert changed is False
        assert unchanged_version == added_version
        assert [item.track.title for item in current.entries] == [
            "Third",
            "Second",
            "First",
        ]
