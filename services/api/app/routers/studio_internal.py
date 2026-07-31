from __future__ import annotations

import hmac
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.schemas import MediaMTXAuthRequest
from app.services.studio import publish_token_is_current

router = APIRouter(prefix="/internal/studio", tags=["internal-studio"])


@router.post(
    "/media-auth",
    status_code=204,
    response_class=Response,
    response_model=None,
)
async def media_auth(
    body: MediaMTXAuthRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> None:
    """Authenticate the single browser publisher and Liquidsoap RTSP reader."""

    if body.path != "studio-mic":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)

    settings = request.app.state.settings
    if body.action == "read" and body.protocol == "rtsp":
        expected_user = settings.studio_reader_user
        expected_password = settings.studio_reader_password.get_secret_value()
        if hmac.compare_digest(body.user, expected_user) and hmac.compare_digest(
            body.password, expected_password
        ):
            return
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)

    if body.action == "publish" and body.protocol == "webrtc" and body.token:
        if await publish_token_is_current(session, settings, body.token):
            return

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
