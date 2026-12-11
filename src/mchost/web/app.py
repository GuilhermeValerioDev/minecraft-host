"""FastAPI application factory.

The app is created with a :class:`~mchost.paths.Layout` and an optional
:class:`~mchost.engine.Engine`; everything else lives on ``app.state.mchost``.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import queue
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..engine import Engine
from ..errors import MchostError
from ..paths import Layout
from .events import EventHub
from .jobs import JobManager
from .logtail import LogTailManager

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"

HEARTBEAT_SECONDS = 15.0


@dataclass
class WebState:
    """Shared services and context for every route."""

    layout: Layout
    engine: Engine | None = None
    engine_error: str | None = None
    engine_checked: bool = False
    hub: EventHub = field(default_factory=EventHub)
    jobs: JobManager | None = None
    tails: LogTailManager = field(default_factory=LogTailManager)
    modpack_checks: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.jobs is None:
            self.jobs = JobManager(self.hub)


def create_app(layout: Layout, engine: Engine | None = None) -> FastAPI:
    hub = EventHub()
    state = WebState(layout=layout, engine=engine, hub=hub, jobs=JobManager(hub))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            state.tails.stop_all()

    app = FastAPI(title="mchost", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.mchost = state
    app.state.templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    app.mount(
        "/static", StaticFiles(directory=str(STATIC_DIR)), name="static"
    )

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        from . import auth

        # Cheap CSRF protection: reject cross-origin POSTs.
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin:
                from urllib.parse import urlparse

                host = request.headers.get("host", "")
                if urlparse(origin).netloc and urlparse(origin).netloc != host:
                    return PlainTextResponse(
                        "cross-origin request rejected", status_code=403
                    )

        if not auth.has_password(state.layout):
            return await call_next(request)

        path = request.url.path
        if path.startswith("/static") or path == "/login":
            return await call_next(request)

        config = auth.load_config(state.layout)
        token = auth.session_token(config)
        cookie = request.cookies.get(auth.SESSION_COOKIE)
        if token and cookie and hmac.compare_digest(cookie, token):
            return await call_next(request)
        next_url = request.url.path
        if request.query_params:
            next_url += f"?{request.query_params}"
        return RedirectResponse(f"/login?next={quote(next_url)}", status_code=303)

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        """Stream hub events as server-sent events, with keep-alive pings."""
        subscriber = hub.subscribe()

        async def stream():
            try:
                yield ": connected\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio_get(subscriber)
                    except queue.Empty:
                        yield ": ping\n\n"
                        continue
                    yield f"data: {json.dumps(event, separators=(',', ':'))}\n\n"
            finally:
                hub.unsubscribe(subscriber)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    from .routes import (
        backups,
        dashboard,
        files,
        instance,
        logs,
        modpacks,
        new,
        system,
    )

    app.include_router(dashboard.router)
    app.include_router(logs.router)
    app.include_router(new.router)
    app.include_router(instance.router)
    app.include_router(files.router)
    app.include_router(backups.router)
    app.include_router(modpacks.router)
    app.include_router(system.router)

    return app


async def asyncio_get(subscriber: queue.Queue):
    """Await one hub event; raises ``queue.Empty`` on heartbeat timeout."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, lambda: subscriber.get(timeout=HEARTBEAT_SECONDS)
    )


def safe_state(engine: Engine | None, slug: str) -> str:
    """Container state for a slug, tolerant of an unavailable engine."""
    if engine is None:
        return "unknown"
    try:
        return engine.state(slug)
    except MchostError:
        return "unknown"


def format_size(size: int) -> str:
    """Human-readable byte size (ported from the TUI)."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_uptime(started: datetime, now: datetime | None = None) -> str:
    """Format a start time as a compact uptime clock (ported from the TUI)."""
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    seconds = max(0, int((current - started).total_seconds()))
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    if days:
        return f"{days}d {hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
