from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.db import get_session
from app.schemas import HealthResponse

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", response_model=HealthResponse)
async def liveness() -> HealthResponse:
    return HealthResponse(status="ok", checks={"process": "ok"})


@router.get("/ready", response_model=HealthResponse)
async def readiness(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> HealthResponse:
    checks: dict[str, str] = {}
    failed = False
    try:
        await session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "unavailable"
        failed = True

    if request.app.state.settings.readiness_check_storage:
        try:
            await run_in_threadpool(request.app.state.storage.check_bucket)
            checks["object_storage"] = "ok"
        except Exception:
            checks["object_storage"] = "unavailable"
            failed = True
    else:
        checks["object_storage"] = "check_disabled"

    if failed:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "degraded", "checks": checks},
        )
    return HealthResponse(status="ok", checks=checks)
