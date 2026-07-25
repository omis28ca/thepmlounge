from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.db import utcnow
from app.main import create_app
from app.models import PlaylistEntry, Track, TrackStatus


@pytest.mark.asyncio
async def test_admin_can_approve_identified_track_and_auto_append() -> None:
    settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        dev_auth_bypass=True,
        auto_add_ready_tracks=True,
        readiness_check_storage=False,
    )
    app = create_app(settings)
    async with app.state.engine.begin() as connection:
        from app.db import Base

        await connection.run_sync(Base.metadata.create_all)
    track_id = uuid.uuid4()
    async with app.state.session_factory() as session, session.begin():
        session.add(
            Track(
                id=track_id,
                status=TrackStatus.NEEDS_REVIEW,
                enabled=True,
                original_filename="garbage-001.mp3",
                object_bucket="media",
                object_key=f"originals/{track_id}/source.mp3",
                content_type="audio/mpeg",
                size_bytes=100_000,
                artist="Correct Artist",
                title="Correct Title",
                analyzed_at=utcnow(),
            )
        )

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(f"/api/admin/tracks/{track_id}/approve")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"

    async with app.state.session_factory() as session:
        approved = await session.get(Track, track_id)
        entry_count = int(
            await session.scalar(
                select(func.count())
                .select_from(PlaylistEntry)
                .where(PlaylistEntry.track_id == track_id)
            )
            or 0
        )
        assert approved.status == TrackStatus.READY
        assert entry_count == 1
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_duplicate_approval_requires_explicit_acknowledgement() -> None:
    settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        dev_auth_bypass=True,
        auto_add_ready_tracks=True,
        readiness_check_storage=False,
    )
    app = create_app(settings)
    async with app.state.engine.begin() as connection:
        from app.db import Base

        await connection.run_sync(Base.metadata.create_all)
    canonical_id = uuid.uuid4()
    duplicate_id = uuid.uuid4()
    async with app.state.session_factory() as session, session.begin():
        session.add_all(
            [
                Track(
                    id=canonical_id,
                    status=TrackStatus.READY,
                    enabled=True,
                    original_filename="canonical.mp3",
                    object_bucket="media",
                    object_key=f"originals/{canonical_id}/source.mp3",
                    content_type="audio/mpeg",
                    size_bytes=100_000,
                    artist="Artist",
                    title="Canonical",
                    analyzed_at=utcnow(),
                ),
                Track(
                    id=duplicate_id,
                    status=TrackStatus.NEEDS_REVIEW,
                    enabled=True,
                    original_filename="duplicate.mp3",
                    object_bucket="media",
                    object_key=f"originals/{duplicate_id}/source.mp3",
                    content_type="audio/mpeg",
                    size_bytes=100_000,
                    artist="Artist",
                    title="Duplicate",
                    analysis_metadata={"duplicate_of": str(canonical_id)},
                    failure_code="possible_duplicate",
                    failure_message=f"Audio content matches track {canonical_id}",
                    analyzed_at=utcnow(),
                ),
            ]
        )

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        rejected = await client.post(f"/api/admin/tracks/{duplicate_id}/approve")
        approved = await client.post(
            f"/api/admin/tracks/{duplicate_id}/approve",
            json={"acknowledge_duplicate": True},
        )

    assert rejected.status_code == 409
    assert rejected.json()["detail"]["duplicate_of"] == str(canonical_id)
    assert approved.status_code == 200
    assert approved.json()["status"] == "ready"

    async with app.state.session_factory() as session:
        duplicate = await session.get(Track, duplicate_id)
        assert duplicate.analysis_metadata["duplicate_review"]["acknowledged"] is True
        assert duplicate.failure_code is None
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_restore_does_not_bypass_duplicate_review() -> None:
    settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        dev_auth_bypass=True,
        auto_add_ready_tracks=True,
        readiness_check_storage=False,
    )
    app = create_app(settings)
    async with app.state.engine.begin() as connection:
        from app.db import Base

        await connection.run_sync(Base.metadata.create_all)
    canonical_id = uuid.uuid4()
    duplicate_id = uuid.uuid4()
    async with app.state.session_factory() as session, session.begin():
        session.add(
            Track(
                id=duplicate_id,
                status=TrackStatus.ARCHIVED,
                enabled=False,
                original_filename="duplicate.mp3",
                object_bucket="media",
                object_key=f"originals/{duplicate_id}/source.mp3",
                content_type="audio/mpeg",
                size_bytes=100_000,
                artist="Artist",
                title="Duplicate",
                analysis_metadata={"duplicate_of": str(canonical_id)},
                failure_code="possible_duplicate",
                failure_message=f"Audio content matches track {canonical_id}",
                analyzed_at=utcnow(),
                archived_at=utcnow(),
            )
        )

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        restored = await client.post(f"/api/admin/tracks/{duplicate_id}/restore")
        rejected = await client.post(f"/api/admin/tracks/{duplicate_id}/approve")

    assert restored.status_code == 200
    assert restored.json()["status"] == "needs_review"
    assert restored.json()["failure_code"] == "possible_duplicate"
    assert rejected.status_code == 409
    await app.state.engine.dispose()
