"""Mods and configs: file listings, enable/disable/delete, and editing."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ...config import Instance
from ...errors import MchostError
from ...files import (
    delete_file,
    is_mod_disabled,
    read_text_file,
    toggle_mod,
    write_text_file,
)
from ...versions import version_key
from ..app import WebState, format_size, safe_state
from .dashboard import (
    _detail_context,
    _engine_message,
    _load,
    _render,
    _sidebar_context,
)

router = APIRouter()

FILE_LIMIT = 500
FOLDERS = {"mods": "mods", "configs": "config"}


# -- helpers ----------------------------------------------------------------------


def _list_files(root: Path) -> tuple[list[dict[str, Any]], bool]:
    """``(relative_path, size, modified)`` entries under ``root``."""
    if not root.is_dir():
        return [], False
    entries: list[dict[str, Any]] = []
    truncated = False
    for current, dirs, names in os.walk(root):
        dirs.sort(key=version_key)
        names.sort(key=version_key)
        for name in names:
            full = Path(current) / name
            try:
                stat = full.stat()
            except OSError:
                continue
            entries.append(
                {
                    "path": str(full.relative_to(root)),
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                }
            )
            if len(entries) >= FILE_LIMIT:
                truncated = True
                return entries, truncated
    return entries, truncated


def _folder_root(state: WebState, instance: Instance, kind: str) -> Path:
    folder = FOLDERS[kind]
    return (state.layout.server_dir_for(instance) / folder).resolve()


def _safe_path(root: Path, relative: str) -> Path | None:
    """Resolve a user-supplied relative path inside ``root``, or None."""
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _table_context(
    state: WebState, instance: Instance, kind: str, *, error: str = ""
) -> dict[str, Any]:
    root = _folder_root(state, instance, kind)
    entries, truncated = _list_files(root)
    running = safe_state(state.engine, instance.slug) in ("running", "restarting")
    shown = [
        {
            "path": entry["path"],
            "size": format_size(entry["size"]),
            "modified": datetime.fromtimestamp(entry["mtime"]).strftime(
                "%Y-%m-%d %H:%M"
            ),
            "disabled": is_mod_disabled(Path(entry["path"])),
        }
        for entry in entries
    ]
    total = sum(entry["size"] for entry in entries)
    if not root.is_dir():
        summary = (
            f"No {FOLDERS[kind]}/ folder yet. Start the server once to generate it."
        )
    elif truncated:
        summary = f"showing the first {FILE_LIMIT} of {len(entries)}+ files · {format_size(total)}"
    else:
        summary = f"{len(entries)} file{'s' if len(entries) != 1 else ''} · {format_size(total)}"
    return {
        "kind": kind,
        "folder": FOLDERS[kind],
        "slug": instance.slug,
        "root": root,
        "rows": shown,
        "summary": summary,
        "running": running,
        "error": error,
        "engine_error": _engine_message(state),
    }


def _page(
    request: Request,
    state: WebState,
    template: str,
    context: dict[str, Any],
    *,
    slug: str | None = None,
) -> HTMLResponse:
    context.setdefault("sidebar", _sidebar_context(state, slug))
    context.setdefault("engine_error", _engine_message(state))
    return _render(request, template, context)


def _load_instance(state: WebState, slug: str) -> tuple[Instance | None, str]:
    try:
        return _load(state, slug), ""
    except MchostError as exc:
        return None, str(exc)


# -- pages and fragments ------------------------------------------------------------


def _instance_shell(request, state, slug, tab, extra) -> HTMLResponse:
    try:
        instance = _load(state, slug)
        detail = _detail_context(state, instance)
    except MchostError as exc:
        detail = {"instance": None, "error": str(exc)}
        extra.setdefault(
            "table",
            {
                "kind": tab,
                "folder": "mods",
                "slug": slug,
                "rows": [],
                "summary": "",
                "running": False,
                "error": str(exc),
                "root": "",
            },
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


def _fragment(request, state, instance, kind, *, error: str = "") -> HTMLResponse:
    return _render(
        request,
        "partials/files_table.html",
        {"t": _table_context(state, instance, kind, error=error)},
    )


@router.get("/i/{slug}/mods")
async def mods_page(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _load_instance(state, slug)
    if instance is None:
        return _instance_shell(request, state, slug, "mods", {"d": {"instance": None, "error": error}})
    return _instance_shell(
        request, state, slug, "mods", {"table": _table_context(state, instance, "mods")}
    )


@router.get("/i/{slug}/configs")
async def configs_page(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _load_instance(state, slug)
    if instance is None:
        return _instance_shell(request, state, slug, "configs", {"d": {"instance": None, "error": error}})
    return _instance_shell(
        request, state, slug, "configs", {"table": _table_context(state, instance, "configs")}
    )


@router.get("/i/{slug}/fragments/files")
async def files_fragment(request: Request, slug: str, kind: str = "mods") -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None or kind not in FOLDERS:
        return HTMLResponse("<div>not found</div>", status_code=404)
    return _fragment(request, state, instance, kind)


# -- mod actions ---------------------------------------------------------------------


def _require_stopped(state: WebState, instance: Instance, kind: str) -> str:
    state_name = safe_state(state.engine, instance.slug)
    if state_name in ("running", "restarting"):
        return "Stop the server before changing mods."
    return ""


@router.post("/i/{slug}/mods/toggle")
async def mod_toggle(request: Request, slug: str, path: str = Form("")) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse(error, status_code=404)
    blocked = _require_stopped(state, instance, "mods")
    if blocked:
        return _fragment(request, state, instance, "mods", error=blocked)
    root = _folder_root(state, instance, "mods")
    target = _safe_path(root, path)
    if target is None:
        return _fragment(
            request, state, instance, "mods", error=f"not a mod file: {path}"
        )
    try:
        toggle_mod(target)
    except MchostError as exc:
        return _fragment(request, state, instance, "mods", error=str(exc))
    return _fragment(request, state, instance, "mods")


@router.post("/i/{slug}/mods/delete")
async def mod_delete(request: Request, slug: str, path: str = Form("")) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse(error, status_code=404)
    blocked = _require_stopped(state, instance, "mods")
    if blocked:
        return _fragment(request, state, instance, "mods", error=blocked)
    root = _folder_root(state, instance, "mods")
    target = _safe_path(root, path)
    if target is None:
        return _fragment(
            request, state, instance, "mods", error=f"not a mod file: {path}"
        )
    try:
        delete_file(target)
    except MchostError as exc:
        return _fragment(request, state, instance, "mods", error=str(exc))
    return _fragment(request, state, instance, "mods")


# -- config editor ---------------------------------------------------------------------


@router.get("/i/{slug}/configs/edit")
async def config_editor(request: Request, slug: str, path: str = "") -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _load_instance(state, slug)
    if instance is None:
        return _page(
            request,
            state,
            "config_editor.html",
            {"instance": None, "error": error},
            slug=slug,
        )
    root = _folder_root(state, instance, "configs")
    target = _safe_path(root, path)
    if target is None:
        return _page(
            request,
            state,
            "config_editor.html",
            {"instance": instance, "error": f"not a config file: {path}"},
            slug=slug,
        )
    try:
        text = read_text_file(target)
        read_error = ""
    except MchostError as exc:
        text = ""
        read_error = str(exc)
    return _page(
        request,
        state,
        "config_editor.html",
        {
            "instance": instance,
            "error": read_error,
            "file_path": str(target.relative_to(root)),
            "full_path": str(target),
            "text": text,
        },
        slug=slug,
    )


@router.post("/i/{slug}/configs/edit")
async def config_save(
    request: Request, slug: str, path: str = Form(""), text: str = Form("")
) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _load_instance(state, slug)
    if instance is None:
        return _page(
            request,
            state,
            "config_editor.html",
            {"instance": None, "error": error},
            slug=slug,
        )
    root = _folder_root(state, instance, "configs")
    target = _safe_path(root, path)
    if target is None:
        return _page(
            request,
            state,
            "config_editor.html",
            {"instance": instance, "error": f"not a config file: {path}"},
            slug=slug,
        )
    form = await request.form()
    text = str(form.get("text") or "")
    try:
        write_text_file(target, text)
    except (MchostError, OSError) as exc:
        return _page(
            request,
            state,
            "config_editor.html",
            {
                "instance": instance,
                "error": str(exc),
                "file_path": str(target.relative_to(root)),
                "full_path": str(target),
                "text": text,
            },
            slug=slug,
        )
    return RedirectResponse(f"/i/{slug}/configs", status_code=303)
