"""Live log streaming and the RCON console."""

from __future__ import annotations

import asyncio
import json
import queue
from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from ..app import HEARTBEAT_SECONDS, WebState
from ..logtail import snapshot
from .dashboard import (
    _detail_context,
    _engine_message,
    _load,
    _render,
    _sidebar_context,
)

router = APIRouter()


# -- pages ----------------------------------------------------------------------


def _page_context(
    request: Request, state: WebState, slug: str, tab: str
) -> dict[str, Any]:
    try:
        instance = _load(state, slug)
        detail = _detail_context(state, instance)
    except Exception as exc:  # ConfigError and engine failures render as banners
        detail = {"instance": None, "error": str(exc)}
    return {
        "slug": slug,
        "name": detail["instance"].name if detail.get("instance") else slug,
        "sidebar": _sidebar_context(state, slug),
        "tab": tab,
        "d": detail,
        "engine_error": _engine_message(state),
    }


@router.get("/i/{slug}/logs")
async def logs_page(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    return _render(request, "instance.html", _page_context(request, state, slug, "logs"))


@router.get("/i/{slug}/console")
async def console_page(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    context = _page_context(request, state, slug, "console")
    context["recent"] = _recent_lines(state, slug)
    return _render(request, "instance.html", context)


# -- log streaming ----------------------------------------------------------------


def _recent_lines(state: WebState, slug: str) -> list[str]:
    """A one-shot snapshot for the console's initial render."""
    if state.engine is None:
        return []
    from ..logtail import snapshot

    return snapshot(state.engine, slug)


@router.get("/api/logs/{slug}")
async def logs_stream(request: Request, slug: str) -> StreamingResponse:
    """Server-sent events with a snapshot first, then live lines."""
    state: WebState = request.app.state.mchost
    engine = state.engine
    if engine is None:
        raise RuntimeError(_engine_message(state) or "no container engine")

    tail = state.tails.acquire(engine, slug, state.hub)
    if tail is None:
        raise RuntimeError("could not follow container logs")

    async def stream():
        try:
            for line in snapshot(engine, slug):
                yield "data: " + json.dumps({"line": line}) + "\n\n"
            subscriber = state.hub.subscribe()
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await _next_event(subscriber)
                    except queue.Empty:
                        # The follow process dies with the container; restart
                        # it when the server comes up while the page is open.
                        if not tail.alive() and _is_running(engine, slug):
                            tail.start()
                        yield ": ping\n\n"
                        continue
                    if event.get("kind") != "log" or event.get("slug") != slug:
                        continue
                    line = event.get("line", "")
                    yield "data: " + json.dumps({"line": line}) + "\n\n"
            finally:
                state.hub.unsubscribe(subscriber)
        finally:
            state.tails.release(slug)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _next_event(subscriber) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, lambda: subscriber.get(timeout=HEARTBEAT_SECONDS)
    )


def _is_running(engine, slug: str) -> bool:
    try:
        return engine.is_running(slug)
    except Exception:  # noqa: BLE001 - never kill the stream over a probe
        return False


# -- console ----------------------------------------------------------------------


@router.post("/i/{slug}/cmd")
async def console_command(
    request: Request, slug: str, command: str = Form("")
) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    engine = state.engine
    command = (command or "").strip()
    context: dict[str, Any] = {"command": command, "output": "", "error": ""}

    if not command:
        context["error"] = ""
        return _render(request, "partials/console_lines.html", context)
    if engine is None:
        context["error"] = _engine_message(state) or "no container engine"
        return _render(request, "partials/console_lines.html", context)
    if not engine.is_running(slug):
        context["error"] = f"{slug} is not running"
        return _render(request, "partials/console_lines.html", context)

    def run() -> str:
        assert engine is not None
        return engine.exec_capture(slug, ["rcon-cli", command])

    try:
        context["output"] = await asyncio.to_thread(run)
    except Exception as exc:  # EngineError and friends
        context["error"] = str(exc)
    return _render(request, "partials/console_lines.html", context)
