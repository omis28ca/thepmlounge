from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import select

from app.config import get_settings
from app.db import make_engine, make_session_factory, utcnow
from app.models import AuditRecord, StationState, Track, TrackStatus

SEED_TRACKS = (
    ("Demo - Midnight Arrival.mp3", "Midnight Arrival", "Demo Artist"),
    ("Demo - Velvet Horizon.mp3", "Velvet Horizon", "Demo Artist"),
    ("Demo - Last Train Home.mp3", "Last Train Home", "Demo Artist"),
)


async def seed() -> None:
    settings = get_settings()
    if settings.app_env not in {"development", "test"}:
        raise RuntimeError("development seed data is forbidden outside development/test")
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if await session.get(StationState, 1) is None:
                session.add(StationState(id=1, playlist_version=1))
            for filename, title, artist in SEED_TRACKS:
                existing = await session.scalar(
                    select(Track.id).where(Track.original_filename == filename)
                )
                if existing:
                    continue
                track_id = uuid.uuid4()
                session.add(
                    Track(
                        id=track_id,
                        status=TrackStatus.NEEDS_REVIEW,
                        enabled=False,
                        original_filename=filename,
                        object_bucket=settings.s3_bucket,
                        object_key=f"dev-seed/{track_id}/missing.mp3",
                        content_type="audio/mpeg",
                        size_bytes=1_000_000,
                        artist=artist,
                        title=title,
                        duration_seconds=240,
                        analysis_metadata={"dev_seed": True, "object_exists": False},
                        analyzed_at=utcnow(),
                    )
                )
            session.add(
                AuditRecord(
                    actor_subject="development-seed",
                    action="development.seed",
                    resource_type="system",
                    resource_id="seed-v1",
                    request_id="seed",
                    detail={"warning": "seed track objects intentionally do not exist"},
                )
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
