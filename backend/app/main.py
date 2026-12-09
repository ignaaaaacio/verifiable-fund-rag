"""FastAPI entry point. All endpoints live under /v1."""

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.api import ask, facts, health, search
from app.config import get_settings

log = logging.getLogger(__name__)

_QUERY_PATHS = {"/v1/ask", "/v1/facts", "/v1/search"}
_DATABASE_UNAVAILABLE = {
    "error": "database_unavailable",
    "message": "The fund database is temporarily unavailable. Please try again.",
}


def _cors_origins(raw: str) -> list[str]:
    origins = ["http://localhost:5173"]
    for item in raw.split(","):
        origin = item.strip()
        if origin and origin not in origins:
            origins.append(origin)
    return origins


def _install_error_handlers(app: FastAPI) -> None:
    async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
        if request.url.path not in _QUERY_PATHS:
            return await internal_error(request, exc)
        return JSONResponse(status_code=503, content=_DATABASE_UNAVAILABLE)

    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        if request.url.path not in _QUERY_PATHS:
            raise exc
        log.exception("unhandled error")
        return JSONResponse(status_code=500, content={"error": "internal_error"})

    for error in (OperationalError, DBAPIError, PoolTimeout):
        app.add_exception_handler(error, database_unavailable)
    app.add_exception_handler(Exception, internal_error)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(settings.cors_origins),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
    )
    app.include_router(health.router, prefix="/v1")
    app.include_router(search.router, prefix="/v1")
    app.include_router(facts.router, prefix="/v1")
    app.include_router(ask.router, prefix="/v1")
    _install_error_handlers(app)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/docs")

    return app


app = create_app()
