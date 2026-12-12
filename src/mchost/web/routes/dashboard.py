"""Dashboard routes: sidebar, instance pages, and lifecycle actions."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ...config import Instance, resolve_instance, scan_instances
from ...errors import ConfigError, MchostError
from ..app import WebState, format_uptime, safe_state
from ..ops import restart_instance, start_instance, stop_instance

router = APIRouter()


# -- context helpers ----------------------------------------------------------


def _scan(state: WebState) -> tuple[list[Instance], list[tuple[str, str]]]:
    instances, errors = scan_instances(state.layout)
    instances.sort(key=lambda item: item.name.casefold())
    return instances, errors


def _load(state: WebState, reference: str) -> Instance:
    return resolve_instance(state.layout, reference)


def _engine_message(state: WebState) -> str:
    if state.engine is not None:
        return ""
    if not state.engine_checked:
        state.engine_checked = True
        from ...engine import Engine

        try:
            Engine(state.layout)
        except MchostError as exc:
            state.engine_error = str(exc)
    return state.engine_error or ""


def _sidebar_context(state: WebState, selected: str | None) -> dict[str, Any]:
    instances, errors = _scan(state)
    rows = [
        {
            "slug": instance.slug,
            "name": instance.name,
            "label": instance.sidebar_label,
            "state": safe_state(state.engine, instance.slug),
        }
        for instance in instances
    ]
    return {"rows": rows, "errors": errors, "selected": selected}


def _detail_context(
    state: WebState, instance: Instance, *, error: str = "", note: str = ""
) -> dict[str, Any]:
    engine = state.engine
    slug = instance.slug
    state_name = safe_state(engine, slug)
    running = state_name in ("running", "restarting")
    uptime = ""
    if running and engine is not None:
        started_at = engine.started_at(slug)
        if started_at is not None:
            uptime = format_uptime(started_at)

    others: list[str] = []
    if engine is not None and not running:
        try:
            others = [
                other.slug
                for other in _scan(state)[0]
                if other.slug != slug and engine.is_running(other.slug)
            ]
        except MchostError:
            others = []

    jobs = state.jobs
    active = jobs.active(slug) if jobs else []
    return {
        "instance": instance,
        "state": state_name,
        "running": running,
        "uptime": uptime,
        "active_job": active[0] if active else None,
        "last_job": jobs.last_for(slug) if jobs else None,
        "others": others,
        "engine_error": _engine_message(state),
        "error": error,
        "note": note,
    }


def _render(request: Request, template: str, context: dict[str, Any]) -> HTMLResponse:
    templates = request.app.state.templates
    return templates.TemplateResponse(request, template, context)


def _instance_page(
    request: Request,
    state: WebState,
    slug: str,
    tab: str,
    detail: dict[str, Any],
) -> HTMLResponse:
    return _render(
        request,
        "instance.html",
        {
            "slug": slug,
            "name": detail.get("instance").name
            if detail.get("instance")
            else slug,
            "sidebar": _sidebar_context(state, slug),
            "tab": tab,
            "d": detail,
        },
    )


def _overview_tab(request: Request, state: WebState, slug: str) -> HTMLResponse:
    try:
        instance = _load(state, slug)
        detail = _detail_context(state, instance)
    except ConfigError as exc:
        detail = {"instance": None, "error": str(exc)}
    return _instance_page(request, state, slug, "overview", detail)


# -- pages and fragments --------------------------------------------------------


@router.get("/")
async def index(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instances, _errors = _scan(state)
    if instances:
        return RedirectResponse(f"/i/{instances[0].slug}", status_code=307)
    return _render(
        request,
        "empty.html",
        {"sidebar": _sidebar_context(state, None), "engine_error": _engine_message(state)},
    )


@router.get("/i/{slug}")
async def instance_page(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    return _overview_tab(request, state, slug)


@router.get("/fragments/sidebar")
async def sidebar_fragment(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    selected = request.query_params.get("selected")
    return _render(
        request, "partials/sidebar.html", _sidebar_context(state, selected)
    )


@router.get("/fragments/action/{slug}")
async def action_fragment(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    return await _fragment(request, state, slug, "partials/actionbar.html")


@router.get("/fragments/overview/{slug}")
async def overview_fragment(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    return await _fragment(request, state, slug, "partials/overview.html")


async def _fragment(
    request: Request, state: WebState, slug: str, template: str
) -> HTMLResponse:
    try:
        instance = _load(state, slug)
    except ConfigError as exc:
        return _render(
            request, template, {"d": {"instance": None, "error": str(exc)}}
        )
    return _render(
        request,
        template,
        {"d": _detail_context(state, instance)},
    )


# -- actions --------------------------------------------------------------------


async def _action(
    request: Request, slug: str, kind: str, *, switch: bool = False
) -> HTMLResponse:
    """Shared start/stop/restart flow.

    Fast checks run synchronously so common mistakes fail instantly; the slow
    part (compose up/down) runs as a background job, and the dashboard
    refreshes when the hub publishes its completion event.
    """
    state: WebState = request.app.state.mchost
    engine = state.engine
    hub = state.hub
    jobs = state.jobs
    assert jobs is not None

    if engine is None:
        return await _action_error(request, state, slug, error=_engine_message(state))

    try:
        instance = _load(state, slug)
    except ConfigError as exc:
        return await _action_error(request, state, slug, error=str(exc))

    label = {"start": "Starting", "stop": "Stopping", "restart": "Restarting"}[kind]

    try:
        if kind == "stop":
            if safe_state(engine, slug) == "missing":
                return await _action_error(
                    request, state, slug, note=f"{slug} has no container yet."
                )
        else:
            if engine.is_running(slug) and kind == "start":
                return await _action_error(
                    request, state, slug, note=f"{slug} is already running."
                )
            others = [
                other.slug
                for other in _scan(state)[0]
                if other.slug != slug and engine.is_running(other.slug)
            ]
            if others and not switch:
                names = ", ".join(_load(state, other).name for other in others)
                return await _action_error(
                    request,
                    state,
                    slug,
                    f"{names} is running. mchost runs one server at a time; "
                    "switch to this instance to replace it.",
                )
    except MchostError as exc:
        return await _action_error(request, state, slug, error=str(exc))

    def run(job) -> str:
        if kind == "start":
            return start_instance(
                state.layout, engine, instance, hub, switch=switch
            )
        if kind == "stop":
            return stop_instance(state.layout, engine, instance, hub)
        return restart_instance(
            state.layout, engine, instance, hub, switch=switch
        )

    jobs.submit(kind, f"{label} {instance.name}", run, slug=slug)
    return await _action_response(request, state, slug)


async def _action_error(
    request: Request,
    state: WebState,
    slug: str,
    error: str = "",
    note: str = "",
) -> HTMLResponse:
    try:
        instance = _load(state, slug)
    except ConfigError as exc:
        return _render(
            request, "partials/actionbar.html", {"d": {"instance": None, "error": str(exc)}}
        )
    return _render(
        request,
        "partials/actionbar.html",
        {"d": _detail_context(state, instance, error=error, note=note)},
    )


async def _action_response(
    request: Request, state: WebState, slug: str
) -> HTMLResponse:
    try:
        instance = _load(state, slug)
    except ConfigError as exc:
        return _render(
            request, "partials/actionbar.html", {"d": {"instance": None, "error": str(exc)}}
        )
    return _render(
        request,
        "partials/actionbar.html",
        {"d": _detail_context(state, instance)},
    )


@router.post("/i/{slug}/start")
async def action_start(request: Request, slug: str) -> HTMLResponse:
    return await _action(request, slug, "start")


@router.post("/i/{slug}/switch")
async def action_switch(request: Request, slug: str) -> HTMLResponse:
    return await _action(request, slug, "start", switch=True)


@router.post("/i/{slug}/stop")
async def action_stop(request: Request, slug: str) -> HTMLResponse:
    return await _action(request, slug, "stop")


@router.post("/i/{slug}/restart")
async def action_restart(request: Request, slug: str) -> HTMLResponse:
    return await _action(request, slug, "restart", switch=True)
