"""FastAPI uygulaması. Çalıştırma: uvicorn app.api.main:app"""

from __future__ import annotations

import logging

from fastapi import FastAPI

from app.api.routers import approvals, auth, creatives, dashboard, media_buyer, webhooks
from app.core.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    app = FastAPI(title="Social Ads Automation API", version="0.5.0")
    app.include_router(auth.router)
    app.include_router(approvals.router)
    app.include_router(dashboard.router)
    app.include_router(creatives.router)
    app.include_router(media_buyer.router)
    app.include_router(webhooks.router)

    @app.get("/health", tags=["system"])
    def health() -> dict[str, object]:
        return {"status": "ok", "dry_run": settings.dry_run, "env": settings.app_env}

    return app


app = create_app()
