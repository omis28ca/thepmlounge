from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db import get_session
from app.models import StationState
from app.schemas import NowPlayingResponse, PublicStatusResponse, PublicTrack

router = APIRouter(prefix="/public", tags=["public"])


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _is_online(state: StationState | None, stale_seconds: int) -> bool:
    if not state or not state.stream_online or not state.heartbeat_at:
        return False
    age = (datetime.now(UTC) - _as_utc(state.heartbeat_at)).total_seconds()
    return 0 <= age <= stale_seconds


@router.get("/now-playing", response_model=NowPlayingResponse)
async def now_playing(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> NowPlayingResponse:
    state = await session.scalar(
        select(StationState)
        .where(StationState.id == 1)
        .options(selectinload(StationState.now_playing_track))
    )
    track = None
    progress = None
    if state and state.now_playing_track:
        current = state.now_playing_track
        track = PublicTrack(
            id=current.id,
            artist=current.display_artist,
            title=current.display_title,
            album=current.album,
        )
        if state.started_at:
            progress = max(
                0.0,
                (datetime.now(UTC) - _as_utc(state.started_at)).total_seconds(),
            )
    settings = request.app.state.settings
    return NowPlayingResponse(
        stream_url=settings.public_stream_url,
        stream_online=_is_online(state, settings.heartbeat_stale_seconds),
        track=track,
        started_at=state.started_at if state else None,
        expected_end_at=state.expected_end_at if state else None,
        progress_seconds=progress,
        heartbeat_at=state.heartbeat_at if state else None,
    )


@router.get("/status", response_model=PublicStatusResponse)
async def public_status(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> PublicStatusResponse:
    state = await session.get(StationState, 1)
    settings = request.app.state.settings
    return PublicStatusResponse(
        online=_is_online(state, settings.heartbeat_stale_seconds),
        heartbeat_at=state.heartbeat_at if state else None,
        message=state.status_message if state else None,
    )
