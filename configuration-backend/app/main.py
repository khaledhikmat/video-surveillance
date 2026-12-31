"""FastAPI entrypoint and application factory for configuration-backend."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import inspect, text

from app.config import Settings, get_settings
from app.database import Base, create_db_engine, create_session_factory
from app.routers import (
    appliances,
    cameras,
    detections,
    detectors,
    notifications,
    tenants,
    webhooks,
)
from app.seed import seed_database
from app.services.notifier import NotifierService


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    engine = create_db_engine(cfg.resolved_database_url)
    session_factory = create_session_factory(engine)
    notifier = NotifierService(cfg)

    def _ensure_schema_columns() -> None:
        inspector = inspect(engine)
        if not inspector.has_table("detection_events"):
            return
        existing_cols = {col["name"] for col in inspector.get_columns("detection_events")}
        with engine.begin() as conn:
            if "description" not in existing_cols:
                conn.execute(
                    text(
                        "ALTER TABLE detection_events "
                        "ADD COLUMN description TEXT NOT NULL DEFAULT ''"
                    )
                )
            if "matched_detections_json" not in existing_cols:
                col_type = "JSON" if engine.dialect.name == "postgresql" else "TEXT"
                conn.execute(
                    text(
                        "ALTER TABLE detection_events "
                        f"ADD COLUMN matched_detections_json {col_type}"
                    )
                )

    def _init_db() -> None:
        Base.metadata.create_all(bind=engine)
        _ensure_schema_columns()
        with session_factory() as db:
            seed_database(db, seed_demo_data=cfg.seed_demo_data)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
        _init_db()
        yield
        engine.dispose()

    application = FastAPI(
        title="Video Detectors — Configuration Backend",
        version="0.1.0",
        description="Central multi-tenant control plane for appliances, cameras, detectors, reviews, and webhooks.",
        lifespan=lifespan,
    )

    application.state.settings = cfg
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.notifier = notifier
    application.state.http_client = None

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/health", tags=["health"])
    def health(request: Request) -> dict[str, str]:
        with request.app.state.session_factory() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ok", "service": "configuration-backend"}

    application.include_router(tenants.router)
    application.include_router(appliances.router)
    application.include_router(cameras.router)
    application.include_router(detectors.router)
    application.include_router(webhooks.router)
    application.include_router(detections.router)
    application.include_router(notifications.router)

    return application


app = create_app()
