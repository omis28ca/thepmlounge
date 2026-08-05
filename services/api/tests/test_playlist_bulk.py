from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.config import Settings
from app.main import create_app
from app.models import AuditRecord, PlaylistEntry, Track, TrackStatus
from app.services.playlist import add_tracks, append_ready_track, get_playlist


def track(name: str, *, enabled: bool = True) -> Track:
    track_id = uuid.uuid4()
    return Track(
        id=track_id,
        status=TrackStatus.READY,
        enabled=enabled,
        original_filename=f"{name}.mp3",
        object_bucket="media",
        object_key=f"originals/{track_id}/source.mp3",
        content_type="audio/mpeg",
        size_bytes=100_000,
        artist="Artist",
        title=name,
    )


@pytest.mark.asyncio
async def test_bulk_add_preserves_order_skips_existing_and_versions_once(
    session_factory,
) -> None:
    existing, third, second = track("Existing"), track("Third"), track("Second")
    async with session_factory() as session, session.begin():
        session.add_all([existing, third, second])
        await append_ready_track(session, track=existing, actor="owner")
        before = await get_playlist(session)

    async with session_factory() as session, session.begin():
        added, already_present, result = await add_tracks(
            session,
            track_ids=[third.id, existing.id, second.id],
            actor="owner",
        )
        assert added == 2
        assert already_present == 1
        assert result.version == before.version + 1
        assert [entry.track.title for entry in result.entries] == [
            "Existing",
            "Third",
            "Second",
        ]

    async with session_factory() as session, session.begin():
        added_again, already_present_again, unchanged = await add_tracks(
            session,
            track_ids=[second.id, third.id],
            actor="owner",
        )
        assert added_again == 0
        assert already_present_again == 2
        assert unchanged.version == result.version
        assert [entry.track.title for entry in unchanged.entries] == [
            "Existing",
            "Third",
            "Second",
        ]


@pytest.mark.asyncio
async def test_bulk_add_skips_existing_track_even_if_it_was_disabled(
    session_factory,
) -> None:
    existing, new_track = track("Existing"), track("New")
    async with session_factory() as session, session.begin():
        session.add_all([existing, new_track])
        await append_ready_track(session, track=existing, actor="owner")
        existing.enabled = False

    async with session_factory() as session, session.begin():
        added, already_present, result = await add_tracks(
            session,
            track_ids=[existing.id, new_track.id],
            actor="owner",
        )

    assert added == 1
    assert already_present == 1
    assert [entry.track.title for entry in result.entries] == ["Existing", "New"]


@pytest.mark.asyncio
async def test_bulk_add_rejects_invalid_track_without_partial_mutation(session_factory) -> None:
    ready, disabled = track("Ready"), track("Disabled", enabled=False)
    missing_id = uuid.uuid4()
    async with session_factory() as session, session.begin():
        session.add_all([ready, disabled])

    with pytest.raises(HTTPException) as raised:
        async with session_factory() as session, session.begin():
            await add_tracks(
                session,
                track_ids=[ready.id, disabled.id],
                actor="owner",
            )
    assert raised.value.status_code == 409
    assert raised.value.detail["track_ids"] == [str(disabled.id)]

    with pytest.raises(HTTPException) as missing:
        async with session_factory() as session, session.begin():
            await add_tracks(
                session,
                track_ids=[ready.id, missing_id],
                actor="owner",
            )
    assert missing.value.status_code == 404
    assert missing.value.detail["track_ids"] == [str(missing_id)]

    async with session_factory() as session:
        assert int(
            await session.scalar(select(func.count()).select_from(PlaylistEntry)) or 0
        ) == 0


@pytest.mark.asyncio
async def test_track_list_filters_by_loop_membership() -> None:
    settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        dev_auth_bypass=True,
        readiness_check_storage=False,
    )
    app = create_app(settings)
    async with app.state.engine.begin() as connection:
        from app.db import Base

        await connection.run_sync(Base.metadata.create_all)

    in_loop, outside_loop = track("In Loop"), track("Outside Loop")
    async with app.state.session_factory() as session, session.begin():
        session.add_all([in_loop, outside_loop])
        await append_ready_track(session, track=in_loop, actor="owner")

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        included = await client.get("/api/admin/tracks", params={"in_loop": "true"})
        excluded = await client.get(
            "/api/admin/tracks",
            params={"in_loop": "false", "q": "Outside", "limit": 1},
        )

    assert included.status_code == 200
    assert included.json()["total"] == 1
    assert [item["id"] for item in included.json()["items"]] == [str(in_loop.id)]
    assert excluded.status_code == 200
    assert excluded.json()["total"] == 1
    assert excluded.json()["limit"] == 1
    assert [item["id"] for item in excluded.json()["items"]] == [str(outside_loop.id)]
    await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_bulk_endpoint_rejects_duplicates_and_writes_one_audit_record() -> None:
    settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        dev_auth_bypass=True,
        readiness_check_storage=False,
    )
    app = create_app(settings)
    async with app.state.engine.begin() as connection:
        from app.db import Base

        await connection.run_sync(Base.metadata.create_all)

    first, second = track("First"), track("Second")
    async with app.state.session_factory() as session, session.begin():
        session.add_all([first, second])

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        duplicate = await client.post(
            "/api/admin/playlist/entries/bulk",
            json={"track_ids": [str(first.id), str(first.id)]},
        )
        added = await client.post(
            "/api/admin/playlist/entries/bulk",
            json={"track_ids": [str(second.id), str(first.id)]},
        )

    assert duplicate.status_code == 422
    assert added.status_code == 200
    assert added.json()["added_count"] == 2
    assert added.json()["already_present_count"] == 0
    assert [entry["track"]["id"] for entry in added.json()["playlist"]["entries"]] == [
        str(second.id),
        str(first.id),
    ]

    async with app.state.session_factory() as session:
        audits = list(
            (
                await session.scalars(
                    select(AuditRecord).where(AuditRecord.action == "playlist.bulk_add")
                )
            ).all()
        )
        assert len(audits) == 1
        assert audits[0].detail["added_count"] == 2
        assert audits[0].detail["already_present_count"] == 0
    await app.state.engine.dispose()
