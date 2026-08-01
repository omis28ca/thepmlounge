from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from app.config import Settings
from app.db import Base, utcnow
from app.main import create_app
from app.models import StudioState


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
