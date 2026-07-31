from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.db import utcnow
from app.main import create_app
from app.models import (
    AuditRecord,
    ContentFingerprint,
    PlaylistEntry,
    PriorityQueueEntry,
    QueueMode,
    QueueStatus,
    StationState,
    Track,
    TrackStatus,
)


class FakeStorage:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.purged: list[tuple[str, str]] = []

    def purge_object(self, *, bucket: str, key: str) -> int:
        if self.fail:
            raise RuntimeError("storage unavailable")
        self.purged.append((bucket, key))
        return 3


async def make_app_with_track(*, on_air: bool = False, storage_fails: bool = False):
    settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        dev_auth_bypass=True,
        readiness_check_storage=False,
    )
    app = create_app(settings)
    storage = FakeStorage(fail=storage_fails)
    app.state.storage = storage
    async with app.state.engine.begin() as connection:
        from app.db import Base

        await connection.run_sync(Base.metadata.create_all)

    track_id = uuid.uuid4()
    object_key = f"originals/{track_id}/source.mp3"
    async with app.state.session_factory() as session, session.begin():
        session.add(
            Track(
                id=track_id,
                status=TrackStatus.READY,
                enabled=True,
                original_filename="song.mp3",
                object_bucket="media",
                object_key=object_key,
                content_type="audio/mpeg",
                size_bytes=100_000,
                artist="Artist",
                title="Song",
                duration_seconds=180,
                checksum_sha256="a" * 64,
                analyzed_at=utcnow(),
            )
        )
        session.add(
            ContentFingerprint(checksum_sha256="a" * 64, track_id=track_id)
        )
        session.add(
            PlaylistEntry(
                track_id=track_id,
                position=0,
                added_by="test",
            )
        )
        session.add(
            PriorityQueueEntry(
                track_id=track_id,
                mode=QueueMode.PLAY_NOW,
                status=QueueStatus.QUEUED,
                fade_seconds=2,
                requested_by="test",
            )
        )
        session.add(
            StationState(
                id=1,
                playlist_version=1,
                now_playing_track_id=track_id if on_air else None,
                stream_online=on_air,
            )
        )
    return app, storage, track_id, object_key


@pytest.mark.asyncio
async def test_delete_track_purges_storage_and_removes_active_uses() -> None:
    app, storage, track_id, object_key = await make_app_with_track()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.delete(f"/api/admin/tracks/{track_id}")
        restore = await client.post(f"/api/admin/tracks/{track_id}/restore")

    assert response.status_code == 204
    assert restore.status_code == 409
    assert storage.purged == [("media", object_key)]

    async with app.state.session_factory() as session:
        track = await session.get(Track, track_id)
        assert track is not None
        assert track.status == TrackStatus.ARCHIVED
        assert track.enabled is False
        assert track.archived_at is not None
        assert track.media_deleted_at is not None
        assert (
            await session.scalar(
                select(func.count())
                .select_from(PlaylistEntry)
                .where(PlaylistEntry.track_id == track_id)
            )
            == 0
        )
        queued = await session.scalar(
            select(PriorityQueueEntry).where(PriorityQueueEntry.track_id == track_id)
        )
        assert queued is not None
        assert queued.status == QueueStatus.CANCELED
        assert (
            await session.scalar(
                select(func.count())
                .select_from(ContentFingerprint)
                .where(ContentFingerprint.track_id == track_id)
            )
            == 0
        )
        audit = await session.scalar(
            select(AuditRecord).where(AuditRecord.resource_id == str(track_id))
        )
        assert audit is not None
        assert audit.action == "track.delete_permanently"
        assert audit.detail["stored_versions_removed"] == 3
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_delete_track_is_blocked_while_song_is_on_air() -> None:
    app, storage, track_id, _ = await make_app_with_track(on_air=True)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.delete(f"/api/admin/tracks/{track_id}")

    assert response.status_code == 409
    assert "finishes" in response.json()["detail"]
    assert storage.purged == []
    async with app.state.session_factory() as session:
        track = await session.get(Track, track_id)
        assert track is not None
        assert track.status == TrackStatus.READY
        assert track.media_deleted_at is None
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_storage_failure_keeps_track_and_loop_unchanged() -> None:
    app, storage, track_id, _ = await make_app_with_track(storage_fails=True)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.delete(f"/api/admin/tracks/{track_id}")

    assert response.status_code == 503
    assert storage.purged == []
    async with app.state.session_factory() as session:
        track = await session.get(Track, track_id)
        assert track is not None
        assert track.status == TrackStatus.READY
        assert track.media_deleted_at is None
        assert (
            await session.scalar(
                select(func.count())
                .select_from(PlaylistEntry)
                .where(PlaylistEntry.track_id == track_id)
            )
            == 1
        )
        queued = await session.scalar(
            select(PriorityQueueEntry).where(PriorityQueueEntry.track_id == track_id)
        )
        assert queued is not None
        assert queued.status == QueueStatus.QUEUED
    await app.state.engine.dispose()
