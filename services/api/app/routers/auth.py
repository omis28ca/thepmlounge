from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.schemas import LoginRequest, LoginResponse
from app.security import SESSION_COOKIE_NAME
from app.services.auth import InvalidCredentialsError, create_access_token, verify_password

router = APIRouter(prefix="/admin", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
async def login(body: LoginRequest, request: Request, response: Response) -> LoginResponse:
    settings = request.app.state.settings
    try:
        verify_password(settings, username=body.username, password=body.password)
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid username or password"
        ) from exc
    token = create_access_token(
        settings,
        subject=settings.admin_username,
        groups=frozenset({settings.required_admin_group}),
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token.token,
        max_age=settings.jwt_expire_minutes * 60,
        httponly=True,
        secure=settings.app_env in {"staging", "production"},
        samesite="strict",
        path="/",
    )
    return LoginResponse(
        subject=settings.admin_username,
        expires_at=datetime.fromtimestamp(token.expires_at_seconds, tz=UTC),
    )


@router.post("/logout", status_code=204, response_class=Response, response_model=None)
async def logout(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/", samesite="strict")
