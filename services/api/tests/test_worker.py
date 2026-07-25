from __future__ import annotations

import pytest

from app.config import Settings
from app.worker.main import IngestionWorker


@pytest.mark.asyncio
async def test_stale_job_recovery_is_periodic() -> None:
    worker = object.__new__(IngestionWorker)
    worker.settings = Settings(
        app_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        ingestion_lock_timeout_seconds=60,
    )
    calls = 0

    async def fake_recovery() -> int:
        nonlocal calls
        calls += 1
        return 1

    worker.recover_stale_jobs = fake_recovery
    next_recovery_at = await worker._recover_stale_jobs_if_due(0.0)
    assert calls == 1
    assert next_recovery_at > 0

    unchanged = await worker._recover_stale_jobs_if_due(next_recovery_at)
    assert unchanged == next_recovery_at
    assert calls == 1

    await worker._recover_stale_jobs_if_due(0.0)
    assert calls == 2
