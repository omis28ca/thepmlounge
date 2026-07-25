from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.models import ContentFingerprint, Track, TrackStatus
from app.services.duplicates import register_content_fingerprint


def make_track(name: str) -> Track:
    track_id = uuid.uuid4()
    return Track(
        id=track_id,
        status=TrackStatus.PROCESSING,
        enabled=True,
        original_filename=f"{name}.mp3",
        object_bucket="media",
        object_key=f"originals/{track_id}/source.mp3",
        content_type="audio/mpeg",
        size_bytes=100_000,
    )


@pytest.mark.asyncio
async def test_fingerprint_keeps_one_canonical_track(session_factory) -> None:
    first = make_track("first")
    second = make_track("second")
    checksum = "a" * 64

    async with session_factory() as session, session.begin():
        session.add_all([first, second])
        await session.flush()
        assert (
            await register_content_fingerprint(
                session,
                checksum_sha256=checksum.upper(),
                track_id=first.id,
            )
            is None
        )
        assert (
            await register_content_fingerprint(
                session,
                checksum_sha256=checksum,
                track_id=first.id,
            )
            is None
        )
        duplicate_of = await register_content_fingerprint(
            session,
            checksum_sha256=checksum,
            track_id=second.id,
        )
        assert duplicate_of == first.id
        assert (
            int(
                await session.scalar(
                    select(func.count()).select_from(ContentFingerprint)
                )
                or 0
            )
            == 1
        )
