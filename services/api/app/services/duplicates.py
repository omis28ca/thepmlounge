from __future__ import annotations

import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ContentFingerprint


async def register_content_fingerprint(
    session: AsyncSession,
    *,
    checksum_sha256: str,
    track_id: uuid.UUID,
) -> uuid.UUID | None:
    """Atomically register a checksum or return the canonical matching track.

    The unique checksum row is the concurrency boundary. On PostgreSQL, a
    competing insert waits for the first worker's transaction and then loses
    inside the savepoint without poisoning the ingestion transaction.
    """

    checksum = checksum_sha256.casefold()
    existing = await session.get(ContentFingerprint, checksum)
    if existing:
        return None if existing.track_id == track_id else existing.track_id

    try:
        async with session.begin_nested():
            session.add(
                ContentFingerprint(
                    checksum_sha256=checksum,
                    track_id=track_id,
                )
            )
            await session.flush()
    except IntegrityError:
        # Another worker registered the checksum (or this track) while the
        # analysis ran. The savepoint rollback keeps the outer job usable.
        existing = await session.get(
            ContentFingerprint,
            checksum,
            populate_existing=True,
        )
        if existing:
            return None if existing.track_id == track_id else existing.track_id
        raise

    return None
