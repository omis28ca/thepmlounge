from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.schemas import (
    PlaybackFinishRequest,
    PlaybackStartRequest,
    PlaybackStartResponse,
    PlayoutClaimLeaseResponse,
    PlayoutClaimReleaseRequest,
    PlayoutClaimRenewRequest,
    PlayoutClaimRequest,
    PlayoutClaimResponse,
    PlayoutHeartbeatRequest,
    StudioPlayoutState,
)
from app.security import require_playout_token
from app.services.playout import (
    claim_interrupt,
    claim_next,
    claim_priority,
    finish_playback,
    release_claim,
    renew_claim,
    start_playback,
    update_heartbeat,
)
from app.services.studio import read_studio_snapshot

router = APIRouter(
    prefix="/internal/playout",
    tags=["internal-playout"],
    dependencies=[Depends(require_playout_token)],
)


@router.get("/studio-state", response_model=StudioPlayoutState)
async def studio_state(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> StudioPlayoutState:
    async with session.begin():
        snapshot = await read_studio_snapshot(
            session,
            request.app.state.settings,
            expire_stale=True,
        )
        return StudioPlayoutState(
            live=snapshot.live,
            session_active=snapshot.session_active,
            heartbeat_at=snapshot.heartbeat_at,
        )


@router.post(
    "/heartbeat",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def heartbeat(
    body: PlayoutHeartbeatRequest,
    session: AsyncSession = Depends(get_session),
) -> None:
    async with session.begin():
        await update_heartbeat(
            session,
            instance_id=body.instance_id,
            stream_online=body.stream_online,
            status_message=body.status_message,
        )


@router.post("/claims/interrupt", response_model=PlayoutClaimResponse)
async def interrupt_claim(
    body: PlayoutClaimRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> PlayoutClaimResponse:
    async with session.begin():
        return await claim_interrupt(
            session,
            request_id=body.request_id,
            instance_id=body.instance_id,
            lease_seconds=request.app.state.settings.playout_claim_lease_seconds,
        )


@router.post("/claims/next", response_model=PlayoutClaimResponse)
async def next_claim(
    body: PlayoutClaimRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> PlayoutClaimResponse:
    async with session.begin():
        return await claim_next(
            session,
            request_id=body.request_id,
            instance_id=body.instance_id,
            lease_seconds=request.app.state.settings.playout_claim_lease_seconds,
        )


@router.post("/claims/priority", response_model=PlayoutClaimResponse)
async def priority_claim(
    body: PlayoutClaimRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> PlayoutClaimResponse:
    async with session.begin():
        return await claim_priority(
            session,
            request_id=body.request_id,
            instance_id=body.instance_id,
            lease_seconds=request.app.state.settings.playout_claim_lease_seconds,
        )


@router.post(
    "/claims/release",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def release_playout_claim(
    body: PlayoutClaimReleaseRequest,
    session: AsyncSession = Depends(get_session),
) -> None:
    async with session.begin():
        await release_claim(
            session,
            claim_token=body.claim_token,
            instance_id=body.instance_id,
            reason=body.reason,
        )


@router.post("/claims/renew", response_model=PlayoutClaimLeaseResponse)
async def renew_playout_claim(
    body: PlayoutClaimRenewRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> PlayoutClaimLeaseResponse:
    async with session.begin():
        expiry = await renew_claim(
            session,
            claim_token=body.claim_token,
            instance_id=body.instance_id,
            lease_seconds=request.app.state.settings.playout_claim_lease_seconds,
        )
        return PlayoutClaimLeaseResponse(lease_expires_at=expiry)


@router.post("/events/start", response_model=PlaybackStartResponse)
async def playback_started(
    body: PlaybackStartRequest,
    session: AsyncSession = Depends(get_session),
) -> PlaybackStartResponse:
    async with session.begin():
        event = await start_playback(
            session,
            playback_id=body.playback_id,
            track_id=body.track_id,
            claim_token=body.claim_token,
            queue_entry_id=body.queue_entry_id,
            playlist_entry_id=body.playlist_entry_id,
            started_at=body.started_at,
            expected_end_at=body.expected_end_at,
            instance_id=body.instance_id,
        )
        return PlaybackStartResponse(event_id=event.id)


@router.post(
    "/events/finish",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def playback_finished(
    body: PlaybackFinishRequest,
    session: AsyncSession = Depends(get_session),
) -> None:
    async with session.begin():
        await finish_playback(
            session,
            playback_id=body.playback_id,
            outcome=body.outcome,
            finished_at=body.finished_at,
            detail=body.detail,
        )
