"""monorepo backend — FastAPI. Sole writer of its DB."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.errors import RequestIdMiddleware, register_exception_handlers

settings = get_settings()  # fail-fast on invalid config

app = FastAPI(
    title="monorepo API",
    version=__version__,
    docs_url=None if settings.is_prod else "/docs",
    redoc_url=None if settings.is_prod else "/redoc",
    openapi_url=None if settings.is_prod else "/openapi.json",
)

app.add_middleware(RequestIdMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
)

register_exception_handlers(app)
app.include_router(api_v1_router, prefix=f"/{settings.API_VERSION}")


@app.get("/", include_router=False)
def root() -> dict:
    return {
        "service": "monorepo-api",
        "app_version": __version__,
        "api_version": settings.API_VERSION,
        "health": f"/{settings.API_VERSION}/health",
    }
