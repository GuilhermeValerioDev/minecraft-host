"""Backups: create, list, restore, delete, and prune."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from ...backups import (
    Backup,
    create_backup,
    delete_backup,
    get_backup,
    list_backups,
    prune_backups,
    restore_backup,
)
from ...errors import MchostError
from ..app import WebState, format_size, safe_state
from .dashboard import (
    _detail_context,
    _engine_message,
    _load,
    _render,
    _sidebar_context,
)

router = APIRouter()


# -- helpers -----------------------------------------------------------------------


def _load_instance(state: WebState, slug: str):
    try:
        return _load(state, slug), ""
    except MchostError as exc:
        return None, str(exc)


def _instance_shell(request, state, slug, tab, extra) -> HTMLResponse:
    try:
        instance = _load(state, slug)
        detail = _detail_context(state, instance)
    except MchostError as exc:
        detail = {"instance": None, "error": str(exc)}
        extra.setdefault(
            "table",
            {"slug": slug, "rows": [], "count": 0, "keep": 5, "error": str(exc)},
        )
    context = {
        "slug": slug,
        "name": slug,
        "sidebar": _sidebar_context(state, slug),
        "tab": tab,
        "d": detail,
        "engine_error": _engine_message(state),
        **extra,
    }
    return _render(request, "instance.html", context)


def _table_context(
    state: WebState, instance, *, error: str = ""
) -> dict[str, Any]:
    backups = list_backups(state.layout, instance.slug)
    rows = [
        {
            "id": backup.backup_id,
            "created": backup.created_at.replace("T", " ")[:16],
            "kind": backup.kind,
            "size": format_size(backup.size),
            "sha256": backup.sha256[:12],
        }
        for backup in backups
    ]
    keep = instance.backup_keep
    return {
        "slug": instance.slug,
        "name": instance.name,
        "rows": rows,
        "count": len(rows),
        "keep": keep,
        "error": error,
        "engine_error": _engine_message(state),
    }


def _fragment(request, state, instance, *, error: str = "") -> HTMLResponse:
    return _render(
        request,
        "partials/backups_table.html",
        {"t": _table_context(state, instance, error=error)},
    )


def _fragment_for(request, state, slug, *, error: str = "") -> HTMLResponse:
    instance, load_error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse(load_error, status_code=404)
    return _fragment(request, state, instance, error=error)


# -- page and fragment ----------------------------------------------------------------


@router.get("/i/{slug}/backups")
async def backups_page(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return _instance_shell(request, state, slug, "backups", {})
    return _instance_shell(
        request,
        state,
        slug,
        "backups",
        {"table": _table_context(state, instance)},
    )


@router.get("/i/{slug}/fragments/backups")
async def backups_fragment(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    return _fragment_for(request, state, slug)


# -- actions ---------------------------------------------------------------------------


@router.post("/i/{slug}/backup")
async def create(request: Request, slug: str, kind: str = Form("world")) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse("unknown instance", status_code=404)
    if kind not in ("world", "full"):
        return _fragment_for(request, state, slug, error="kind must be world or full")
    engine = state.engine
    jobs = state.jobs
    assert jobs is not None

    def run(_job) -> str:
        backup = create_backup(state.layout, instance, kind=kind, engine=engine)
        return f"Created {backup.kind} backup {backup.backup_id} ({format_size(backup.size)})."

    label = "Backing up world" if kind == "world" else "Full backup"
    jobs.submit(f"backup-{kind}", f"{label} · {instance.name}", run, slug=slug)
    return _fragment(request, state, instance)


@router.post("/i/{slug}/backups/delete")
async def remove(request: Request, slug: str, id: str = Form("")) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse("unknown instance", status_code=404)
    try:
        delete_backup(state.layout, slug, id)
    except MchostError as exc:
        return _fragment(request, state, instance, error=str(exc))
    return _fragment(request, state, instance, error=f"Deleted backup {id}.")


@router.post("/i/{slug}/backups/prune")
async def prune(request: Request, slug: str, keep: str = Form("")) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse("unknown instance", status_code=404)
    try:
        count = int(keep) if keep.strip() else instance.backup_keep
    except ValueError:
        return _fragment(request, state, instance, error="keep must be a number")
    try:
        removed = prune_backups(state.layout, slug, count)
    except MchostError as exc:
        return _fragment(request, state, instance, error=str(exc))
    if removed:
        detail = f"Pruned {len(removed)} backup(s)."
    else:
        detail = "Nothing to prune."
    return _fragment(request, state, instance, error=detail)


@router.post("/i/{slug}/backups/restore")
async def restore(request: Request, slug: str, id: str = Form("")) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse("unknown instance", status_code=404)
    engine = state.engine
    jobs = state.jobs
    assert jobs is not None

    try:
        backup: Backup = get_backup(state.layout, slug, id)
    except MchostError as exc:
        return _fragment(request, state, instance, error=str(exc))

    def run(_job) -> str:
        was_running = False
        if engine is not None:
            try:
                was_running = engine.is_running(slug)
            except MchostError:
                was_running = False
        restore_backup(
            state.layout,
            instance,
            backup,
            engine=engine,
            start_after=was_running,
        )
        return f"Restored {backup.backup_id}."

    jobs.submit(
        "restore", f"Restoring {backup.backup_id} · {instance.name}", run, slug=slug
    )
    return _fragment(request, state, instance)
