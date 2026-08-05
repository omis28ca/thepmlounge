from __future__ import annotations

import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import PlaylistEntry, StationState, Track, TrackStatus
from app.schemas import PlaylistEntryView, PlaylistTrack, PlaylistView


async def get_station_state(session: AsyncSession, *, lock: bool = False) -> StationState:
    statement = select(StationState).where(StationState.id == 1)
    if lock:
        statement = statement.with_for_update()
    state = await session.scalar(statement)
    if state is None:
        state = StationState(id=1, playlist_version=1)
        session.add(state)
        await session.flush()
    return state


async def require_playable_track(session: AsyncSession, track_id: uuid.UUID) -> Track:
    track = await session.get(Track, track_id)
    if not track:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="track not found")
    if track.status != TrackStatus.READY or not track.enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="track must be ready and enabled",
        )
    return track


async def _entries(session: AsyncSession, *, lock: bool = False) -> list[PlaylistEntry]:
    statement = (
        select(PlaylistEntry)
        .options(selectinload(PlaylistEntry.track))
        .order_by(PlaylistEntry.position, PlaylistEntry.id)
    )
    if lock:
        statement = statement.with_for_update()
    return list((await session.scalars(statement)).all())


def _view(entries: list[PlaylistEntry], version: int) -> PlaylistView:
    return PlaylistView(
        version=version,
        entries=[
            PlaylistEntryView(
                id=entry.id,
                position=entry.position,
                created_at=entry.created_at,
                track=PlaylistTrack(
                    id=entry.track.id,
                    artist=entry.track.display_artist,
                    title=entry.track.display_title,
                    duration_seconds=entry.track.duration_seconds,
                    status=entry.track.status,
                    enabled=entry.track.enabled,
                ),
            )
            for entry in entries
        ],
    )


async def get_playlist(session: AsyncSession) -> PlaylistView:
    state = await get_station_state(session)
    return _view(await _entries(session), state.playlist_version)


async def _set_positions(session: AsyncSession, entries: list[PlaylistEntry]) -> None:
    # A positive temporary range avoids transient unique-key collisions on every
    # supported database, including SQLite in tests.
    offset = len(entries) + 1
    for index, entry in enumerate(entries):
        entry.position = offset + index
    await session.flush()
    for index, entry in enumerate(entries):
        entry.position = index
    await session.flush()


async def add_track(
    session: AsyncSession,
    *,
    track_id: uuid.UUID,
    position: int | None,
    actor: str,
) -> tuple[PlaylistEntry, int]:
    await require_playable_track(session, track_id)
    state = await get_station_state(session, lock=True)
    entries = await _entries(session, lock=True)
    if any(entry.track_id == track_id for entry in entries):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="track is already in playlist"
        )

    insert_at = len(entries) if position is None else position
    if insert_at > len(entries):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="position is outside the playlist",
        )
    new_entry = PlaylistEntry(track_id=track_id, position=len(entries) + 1, added_by=actor)
    session.add(new_entry)
    await session.flush()
    entries.insert(insert_at, new_entry)
    await _set_positions(session, entries)
    state.playlist_version += 1
    await session.flush()
    return new_entry, state.playlist_version


async def add_tracks(
    session: AsyncSession,
    *,
    track_ids: list[uuid.UUID],
    actor: str,
) -> tuple[int, int, PlaylistView]:
    """Append playable tracks in request order with one playlist version change."""
    state = await get_station_state(session, lock=True)
    tracks = list(
        (
            await session.scalars(
                select(Track).where(Track.id.in_(track_ids)).with_for_update()
            )
        ).all()
    )
    tracks_by_id = {track.id: track for track in tracks}
    missing_ids = [track_id for track_id in track_ids if track_id not in tracks_by_id]
    if missing_ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "message": "tracks not found",
                "track_ids": [str(track_id) for track_id in missing_ids],
            },
        )

    entries = await _entries(session, lock=True)
    existing_track_ids = {entry.track_id for entry in entries}
    unavailable_ids = [
        track_id
        for track_id in track_ids
        if track_id not in existing_track_ids
        and (
            tracks_by_id[track_id].status != TrackStatus.READY
            or not tracks_by_id[track_id].enabled
        )
    ]
    if unavailable_ids:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "tracks must be ready and enabled",
                "track_ids": [str(track_id) for track_id in unavailable_ids],
            },
        )

    tracks_to_add = [
        tracks_by_id[track_id] for track_id in track_ids if track_id not in existing_track_ids
    ]
    already_present_count = len(track_ids) - len(tracks_to_add)
    if not tracks_to_add:
        return 0, already_present_count, _view(entries, state.playlist_version)

    first_position = entries[-1].position + 1 if entries else 0
    new_entries = [
        PlaylistEntry(
            track_id=track.id,
            track=track,
            position=first_position + index,
            added_by=actor,
        )
        for index, track in enumerate(tracks_to_add)
    ]
    session.add_all(new_entries)
    state.playlist_version += 1
    await session.flush()
    return (
        len(new_entries),
        already_present_count,
        _view([*entries, *new_entries], state.playlist_version),
    )


async def place_track_first(
    session: AsyncSession,
    *,
    track_id: uuid.UUID,
    actor: str,
) -> tuple[PlaylistEntry, int, bool]:
    """Ensure a playable track is the first entry in the active loop."""
    await require_playable_track(session, track_id)
    state = await get_station_state(session, lock=True)
    entries = await _entries(session, lock=True)
    existing = next((entry for entry in entries if entry.track_id == track_id), None)

    if existing and entries[0].id == existing.id:
        return existing, state.playlist_version, False

    if existing:
        ordered = [existing, *[entry for entry in entries if entry.id != existing.id]]
    else:
        existing = PlaylistEntry(
            track_id=track_id,
            position=len(entries) + 1,
            added_by=actor,
        )
        session.add(existing)
        await session.flush()
        ordered = [existing, *entries]

    await _set_positions(session, ordered)
    state.playlist_version += 1
    await session.flush()
    return existing, state.playlist_version, True


async def append_ready_track(
    session: AsyncSession,
    *,
    track: Track,
    actor: str,
) -> tuple[PlaylistEntry, bool]:
    """Idempotently append a newly approved track and bump the playlist version."""
    if track.status != TrackStatus.READY or not track.enabled:
        raise ValueError("only ready, enabled tracks can be auto-added")
    state = await get_station_state(session, lock=True)
    existing = await session.scalar(
        select(PlaylistEntry)
        .where(PlaylistEntry.track_id == track.id)
        .options(selectinload(PlaylistEntry.track))
        .with_for_update()
    )
    if existing:
        return existing, False
    # StationState is already locked, so concurrent ingestion workers cannot
    # choose the same tail position. A scalar MAX keeps a large batch import
    # O(n) overall instead of repeatedly loading the growing playlist.
    last_position = await session.scalar(select(func.max(PlaylistEntry.position)))
    next_position = 0 if last_position is None else int(last_position) + 1
    entry = PlaylistEntry(
        track_id=track.id,
        track=track,
        position=next_position,
        added_by=actor,
    )
    session.add(entry)
    state.playlist_version += 1
    await session.flush()
    return entry, True


async def reorder(
    session: AsyncSession,
    *,
    entry_ids: list[uuid.UUID],
    expected_version: int,
) -> PlaylistView:
    state = await get_station_state(session, lock=True)
    if state.playlist_version != expected_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": "playlist changed", "current_version": state.playlist_version},
        )
    entries = await _entries(session, lock=True)
    by_id = {entry.id: entry for entry in entries}
    if set(entry_ids) != set(by_id):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="entry_ids must contain every current playlist entry exactly once",
        )
    ordered = [by_id[entry_id] for entry_id in entry_ids]
    await _set_positions(session, ordered)
    state.playlist_version += 1
    await session.flush()
    return _view(ordered, state.playlist_version)


async def remove_entry(session: AsyncSession, entry_id: uuid.UUID) -> int:
    state = await get_station_state(session, lock=True)
    entries = await _entries(session, lock=True)
    entry = next((candidate for candidate in entries if candidate.id == entry_id), None)
    if not entry:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="playlist entry not found"
        )
    await session.delete(entry)
    remaining = [candidate for candidate in entries if candidate.id != entry_id]
    await session.flush()
    await _set_positions(session, remaining)
    state.playlist_version += 1
    if state.playlist_cursor_entry_id == entry_id:
        state.playlist_cursor_entry_id = None
    if state.playlist_claim_entry_id == entry_id:
        state.playlist_claim_token = None
        state.playlist_claim_request_id = None
        state.playlist_claim_entry_id = None
        state.playlist_claim_previous_cursor_entry_id = None
        state.playlist_claim_instance = None
        state.playlist_claim_expires_at = None
    if state.playlist_claim_previous_cursor_entry_id == entry_id:
        state.playlist_claim_previous_cursor_entry_id = None
    await session.flush()
    return state.playlist_version


async def playlist_count(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(PlaylistEntry)) or 0)
