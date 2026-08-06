from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import utcnow
from app.models import StudioState

HOTKEY_PART = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,31}$")
MONITOR_TOKEN_PURPOSE = b"studio-monitor-v1."


class StudioSessionError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class StudioSnapshot:
    live: bool
    session_active: bool
    heartbeat_at: datetime | None


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _session_active(
    state: StudioState,
    settings: Settings,
    *,
    now: datetime,
) -> bool:
    seen = _aware(state.session_last_seen_at)
    return bool(
        state.session_id
        and seen
        and now - seen <= timedelta(seconds=settings.studio_session_timeout_seconds)
    )


async def get_studio_state(
    session: AsyncSession,
    *,
    for_update: bool = False,
) -> StudioState:
    state = await session.get(StudioState, 1, with_for_update=for_update)
    if state is None:
        state = StudioState(id=1)
        session.add(state)
        await session.flush()
    return state


def validate_hotkey(value: str) -> str:
    parts = value.split("+")
    if not parts or len(parts) > 5 or any(not HOTKEY_PART.fullmatch(part) for part in parts):
        raise ValueError("invalid microphone hotkey")
    key_parts = [
        part for part in parts if part not in {"Control", "Alt", "Shift", "Meta"}
    ]
    if len(key_parts) != 1:
        raise ValueError("microphone hotkey must contain exactly one key")
    if len(parts) == 1 and key_parts[0] not in {
        "Space",
        "F8",
        "F9",
        "F10",
        "F11",
        "F12",
    }:
        raise ValueError(
            "microphone hotkey must use Space, a modifier, or an F8-F12 key"
        )
    return value


async def update_studio_config(
    session: AsyncSession,
    *,
    preferred_mic_device_id: str | None,
    preferred_mic_label: str | None,
    mic_hotkey: str,
) -> StudioState:
    state = await get_studio_state(session, for_update=True)
    state.preferred_mic_device_id = preferred_mic_device_id or None
    state.preferred_mic_label = (
        " ".join(preferred_mic_label.split())[:255] if preferred_mic_label else None
    )
    state.mic_hotkey = validate_hotkey(mic_hotkey)
    await session.flush()
    return state


async def start_studio_session(
    session: AsyncSession,
    *,
    subject: str,
) -> tuple[StudioState, uuid.UUID]:
    state = await get_studio_state(session, for_update=True)
    session_id = uuid.uuid4()
    state.session_id = session_id
    state.session_subject = subject
    state.session_last_seen_at = utcnow()
    state.mic_live = False
    await session.flush()
    return state, session_id


def _require_session(
    state: StudioState,
    *,
    session_id: uuid.UUID,
    subject: str,
) -> None:
    if state.session_id != session_id or state.session_subject != subject:
        raise StudioSessionError("studio microphone session is no longer active")


async def heartbeat_studio_session(
    session: AsyncSession,
    *,
    session_id: uuid.UUID,
    subject: str,
) -> StudioState:
    state = await get_studio_state(session, for_update=True)
    _require_session(state, session_id=session_id, subject=subject)
    state.session_last_seen_at = utcnow()
    await session.flush()
    return state


async def set_studio_mic_live(
    session: AsyncSession,
    settings: Settings,
    *,
    session_id: uuid.UUID,
    subject: str,
    live: bool,
) -> StudioState:
    state = await get_studio_state(session, for_update=True)
    _require_session(state, session_id=session_id, subject=subject)
    if live and not _session_active(state, settings, now=utcnow()):
        raise StudioSessionError("studio microphone connection has expired")
    state.mic_live = live
    state.session_last_seen_at = utcnow()
    await session.flush()
    return state


async def close_studio_session(
    session: AsyncSession,
    *,
    session_id: uuid.UUID,
    subject: str,
) -> StudioState:
    state = await get_studio_state(session, for_update=True)
    _require_session(state, session_id=session_id, subject=subject)
    state.mic_live = False
    state.session_id = None
    state.session_subject = None
    state.session_last_seen_at = None
    await session.flush()
    return state


async def read_studio_snapshot(
    session: AsyncSession,
    settings: Settings,
    *,
    expire_stale: bool = False,
) -> StudioSnapshot:
    state = await get_studio_state(session, for_update=expire_stale)
    active = _session_active(state, settings, now=utcnow())
    if expire_stale and not active and state.mic_live:
        state.mic_live = False
        await session.flush()
    return StudioSnapshot(
        live=bool(state.mic_live and active),
        session_active=active,
        heartbeat_at=_aware(state.session_last_seen_at),
    )


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def create_publish_token(
    settings: Settings,
    *,
    session_id: uuid.UUID,
    subject: str,
) -> tuple[str, datetime]:
    expires_at = utcnow() + timedelta(seconds=settings.studio_publish_token_ttl_seconds)
    payload = {
        "action": "publish",
        "exp": int(expires_at.timestamp()),
        "path": "studio-mic",
        "sid": str(session_id),
        "sub": subject,
    }
    encoded = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        settings.studio_publish_token_secret.get_secret_value().encode("utf-8"),
        encoded.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded}.{_b64url_encode(signature)}", expires_at


def create_monitor_token(
    settings: Settings,
    *,
    subject: str,
) -> tuple[str, datetime]:
    expires_at = utcnow() + timedelta(seconds=settings.studio_monitor_token_ttl_seconds)
    payload = {
        "action": "read",
        "exp": int(expires_at.timestamp()),
        "path": "studio-program",
        "protocol": "webrtc",
        "sub": subject,
    }
    encoded = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        settings.studio_publish_token_secret.get_secret_value().encode("utf-8"),
        MONITOR_TOKEN_PURPOSE + encoded.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded}.{_b64url_encode(signature)}", expires_at


def create_turn_credentials(
    settings: Settings,
    *,
    subject: str,
) -> tuple[str, str, int]:
    expires_at = int(utcnow().timestamp()) + settings.turn_credential_ttl_seconds
    username = f"{expires_at}:{subject}"
    credential = base64.b64encode(
        hmac.new(
            settings.turn_shared_secret.get_secret_value().encode("utf-8"),
            username.encode("utf-8"),
            hashlib.sha1,
        ).digest()
    ).decode("ascii")
    return username, credential, expires_at


def verify_publish_token(settings: Settings, token: str) -> dict[str, str | int]:
    try:
        encoded, supplied_signature = token.split(".", 1)
        expected_signature = hmac.new(
            settings.studio_publish_token_secret.get_secret_value().encode("utf-8"),
            encoded.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(_b64url_decode(supplied_signature), expected_signature):
            raise ValueError("signature mismatch")
        payload = json.loads(_b64url_decode(encoded))
        if not isinstance(payload, dict):
            raise ValueError("invalid payload")
        if int(payload.get("exp", 0)) <= int(utcnow().timestamp()):
            raise ValueError("token expired")
        if payload.get("action") != "publish" or payload.get("path") != "studio-mic":
            raise ValueError("token scope mismatch")
        uuid.UUID(str(payload.get("sid")))
        if not isinstance(payload.get("sub"), str) or not payload["sub"]:
            raise ValueError("token subject missing")
        return payload
    except (ValueError, TypeError, KeyError, binascii.Error, json.JSONDecodeError) as exc:
        raise StudioSessionError("invalid studio publish token") from exc


def verify_monitor_token(settings: Settings, token: str) -> dict[str, str | int]:
    try:
        encoded, supplied_signature = token.split(".", 1)
        expected_signature = hmac.new(
            settings.studio_publish_token_secret.get_secret_value().encode("utf-8"),
            MONITOR_TOKEN_PURPOSE + encoded.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(_b64url_decode(supplied_signature), expected_signature):
            raise ValueError("signature mismatch")
        payload = json.loads(_b64url_decode(encoded))
        if not isinstance(payload, dict):
            raise ValueError("invalid payload")
        if int(payload.get("exp", 0)) <= int(utcnow().timestamp()):
            raise ValueError("token expired")
        if (
            payload.get("action") != "read"
            or payload.get("path") != "studio-program"
            or payload.get("protocol") != "webrtc"
        ):
            raise ValueError("token scope mismatch")
        if not isinstance(payload.get("sub"), str) or not payload["sub"]:
            raise ValueError("token subject missing")
        return payload
    except (ValueError, TypeError, KeyError, binascii.Error, json.JSONDecodeError) as exc:
        raise StudioSessionError("invalid studio monitor token") from exc


async def publish_token_is_current(
    session: AsyncSession,
    settings: Settings,
    token: str,
) -> bool:
    try:
        payload = verify_publish_token(settings, token)
    except StudioSessionError:
        return False
    state = await get_studio_state(session)
    return bool(
        state.session_id == uuid.UUID(str(payload["sid"]))
        and state.session_subject == payload["sub"]
        and _session_active(state, settings, now=utcnow())
    )
