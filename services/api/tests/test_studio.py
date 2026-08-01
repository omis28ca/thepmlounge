from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.config import Settings
from app.db import Base, utcnow
from app.main import create_app
from app.models import StudioState
from app.services import studio as studio_service


def studio_settings() -> Settings:
    return Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        dev_auth_bypass=True,
        readiness_check_storage=False,
        playout_api_token="playout-secret",
        studio_publish_token_secret="p" * 40,
        studio_reader_user="studio-reader",
        studio_reader_password="r" * 40,
        studio_session_timeout_seconds=12,
    )


@pytest.mark.asyncio
async def test_studio_preferences_session_media_auth_and_playout_fail_safe() -> None:
    settings = studio_settings()
    app = create_app(settings)
    async with app.state.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        saved = await client.put(
            "/api/admin/studio/config",
            json={
                "preferred_mic_device_id": "browser-device-id",
                "preferred_mic_label": "  DJ's USB   microphone  ",
                "mic_hotkey": "Space",
            },
        )
        assert saved.status_code == 200
        assert saved.json()["preferred_mic_label"] == "DJ's USB microphone"
        assert saved.json()["mic_hotkey"] == "Space"

        created = await client.post("/api/admin/studio/session")
        assert created.status_code == 201
        studio_session = created.json()
        session_id = studio_session["session_id"]
        publish_token = studio_session["publish_token"]
        assert studio_session["whip_url"].endswith("/studio-mic/whip")

        monitor = await client.post("/api/admin/studio/monitor-token")
        assert monitor.status_code == 200
        monitor_token = monitor.json()["token"]
        assert monitor.json()["whep_url"] == "/studio-webrtc/studio-program/whep"
        monitor_expiry = datetime.fromisoformat(monitor.json()["expires_at"])
        assert timedelta(seconds=250) < monitor_expiry - datetime.now(UTC) <= timedelta(
            seconds=300
        )

        publisher = await client.post(
            "/api/internal/studio/media-auth",
            json={
                "token": publish_token,
                "action": "publish",
                "path": "studio-mic",
                "protocol": "webrtc",
            },
        )
        assert publisher.status_code == 204

        reader = await client.post(
            "/api/internal/studio/media-auth",
            json={
                "user": "studio-reader",
                "password": "r" * 40,
                "action": "read",
                "path": "studio-mic",
                "protocol": "rtsp",
            },
        )
        assert reader.status_code == 204

        monitor_reader = await client.post(
            "/api/internal/studio/media-auth",
            json={
                "token": monitor_token,
                "action": "read",
                "path": "studio-program",
                "protocol": "webrtc",
            },
        )
        assert monitor_reader.status_code == 204

        for rejected_scope in (
            {"action": "publish", "path": "studio-program", "protocol": "webrtc"},
            {"action": "publish", "path": "studio-mic", "protocol": "webrtc"},
            {"action": "read", "path": "studio-mic", "protocol": "webrtc"},
            {"action": "read", "path": "studio-program", "protocol": "rtsp"},
        ):
            rejected_monitor = await client.post(
                "/api/internal/studio/media-auth",
                json={"token": monitor_token, **rejected_scope},
            )
            assert rejected_monitor.status_code == 401

        publish_token_cannot_monitor = await client.post(
            "/api/internal/studio/media-auth",
            json={
                "token": publish_token,
                "action": "read",
                "path": "studio-program",
                "protocol": "webrtc",
            },
        )
        assert publish_token_cannot_monitor.status_code == 401

        token_payload, token_signature = monitor_token.split(".", 1)
        tampered_signature = ("A" if token_signature[0] != "A" else "B") + token_signature[1:]
        tampered_monitor = await client.post(
            "/api/internal/studio/media-auth",
            json={
                "token": f"{token_payload}.{tampered_signature}",
                "action": "read",
                "path": "studio-program",
                "protocol": "webrtc",
            },
        )
        assert tampered_monitor.status_code == 401

        live = await client.put(
            "/api/admin/studio/mic-live",
            json={"session_id": session_id, "live": True},
        )
        assert live.status_code == 200
        assert live.json() == {"live": True}

        playout = await client.get(
            "/api/internal/playout/studio-state",
            headers={"X-Playout-Token": "playout-secret"},
        )
        assert playout.status_code == 200
        assert playout.json()["live"] is True

        async with app.state.session_factory() as session, session.begin():
            state = await session.get(StudioState, 1)
            assert state is not None
            state.session_last_seen_at = utcnow() - timedelta(seconds=20)

        stale = await client.get(
            "/api/internal/playout/studio-state",
            headers={"X-Playout-Token": "playout-secret"},
        )
        assert stale.status_code == 200
        assert stale.json()["live"] is False
        assert stale.json()["session_active"] is False

    await app.state.engine.dispose()


def test_monitor_token_expires_and_is_purpose_scoped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = studio_settings()
    issued_at = datetime(2026, 7, 31, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(studio_service, "utcnow", lambda: issued_at)
    monitor_token, expires_at = studio_service.create_monitor_token(
        settings,
        subject="local-owner",
    )
    assert expires_at == issued_at + timedelta(seconds=300)
    assert studio_service.verify_monitor_token(settings, monitor_token)["sub"] == "local-owner"
    with pytest.raises(studio_service.StudioSessionError):
        studio_service.verify_publish_token(settings, monitor_token)

    monkeypatch.setattr(
        studio_service,
        "utcnow",
        lambda: issued_at + timedelta(seconds=301),
    )
    with pytest.raises(studio_service.StudioSessionError):
        studio_service.verify_monitor_token(settings, monitor_token)


@pytest.mark.asyncio
async def test_new_studio_session_invalidates_previous_publish_token() -> None:
    app = create_app(studio_settings())
    async with app.state.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = (await client.post("/api/admin/studio/session")).json()
        second = (await client.post("/api/admin/studio/session")).json()
        assert first["session_id"] != second["session_id"]
        rejected = await client.post(
            "/api/internal/studio/media-auth",
            json={
                "token": first["publish_token"],
                "action": "publish",
                "path": "studio-mic",
                "protocol": "webrtc",
            },
        )
        accepted = await client.post(
            "/api/internal/studio/media-auth",
            json={
                "token": second["publish_token"],
                "action": "publish",
                "path": "studio-mic",
                "protocol": "webrtc",
            },
        )
        assert rejected.status_code == 401
        assert accepted.status_code == 204
    await app.state.engine.dispose()
