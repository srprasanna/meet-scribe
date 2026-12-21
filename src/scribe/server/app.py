import secrets
from collections.abc import Awaitable, Callable, Sequence

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import scribe
from scribe.core.datadir import InstallType
from scribe.server.errors import add_error_handlers
from scribe.server.routes import (
    calendar,
    data,
    diagnostics,
    events,
    jobs,
    notifications,
    onboarding,
    providers,
    updates,
)
from scribe.server.services import Services

# Origins the Tauri webview uses (Windows: http(s)://tauri.localhost, Linux/macOS: tauri://localhost).
DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = (
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
)
# The Vite dev server: only for a run by hand, which has no install type.
DEV_ORIGINS: tuple[str, ...] = ("http://localhost:5173",)


def allowed_origins_for(install_type: InstallType) -> tuple[str, ...]:
    """Installed builds answer only the app's own webview; a run from source also the dev server."""
    if install_type == "unknown":
        return DEFAULT_ALLOWED_ORIGINS + DEV_ORIGINS
    return DEFAULT_ALLOWED_ORIGINS


class Health(BaseModel):
    status: str
    version: str


def create_app(
    token: str,
    services: Services | None = None,
    allowed_origins: Sequence[str] = DEFAULT_ALLOWED_ORIGINS,
) -> FastAPI:
    """`services` is None only for OpenAPI generation; routes that need them answer 503."""
    app = FastAPI(title="Meet Scribe Core", version=scribe.__version__)
    app.state.services = services
    add_error_handlers(app)

    @app.middleware("http")
    async def require_token(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method == "OPTIONS":
            return await call_next(request)
        supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
        # Bytes: compare_digest raises on a str that is not ASCII. Headers arrive as latin-1.
        if not secrets.compare_digest(supplied.encode("latin-1"), token.encode()):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return await call_next(request)

    # Added last so it runs first and answers CORS preflights before auth.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(allowed_origins),
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.get("/health", operation_id="health")
    def health() -> Health:  # pyright: ignore[reportUnusedFunction]
        return Health(status="ok", version=scribe.__version__)

    app.include_router(data.router)
    app.include_router(providers.router)
    app.include_router(onboarding.router)
    app.include_router(updates.router)
    app.include_router(diagnostics.router)
    app.include_router(jobs.router)
    app.include_router(notifications.router)
    app.include_router(events.router)
    app.include_router(calendar.router)
    app.include_router(calendar.settings_router)

    return app
