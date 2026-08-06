from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import Settings, get_settings
from app.db import make_engine, make_session_factory
from app.routers import admin, auth, health, internal, public, studio_internal
from app.security import RequestContextMiddleware
from app.services.storage import ObjectStorage


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    engine = make_engine(settings)
    session_factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        yield
        await application.state.engine.dispose()

    application = FastAPI(
        title="Zoom Black Magic Station API",
        version="0.1.0",
        docs_url="/api/docs" if settings.app_env != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
        lifespan=lifespan,
    )
    application.state.settings = settings
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.storage = ObjectStorage(settings)
    application.add_middleware(RequestContextMiddleware, settings=settings)

    application.include_router(health.router)
    application.include_router(public.router, prefix="/api")
    application.include_router(auth.router, prefix="/api")
    application.include_router(admin.router, prefix="/api")
    application.include_router(internal.router, prefix="/api")
    application.include_router(studio_internal.router, prefix="/api")
    return application


app = create_app()
