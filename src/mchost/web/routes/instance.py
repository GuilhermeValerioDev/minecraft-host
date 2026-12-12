"""Edit, compose preview, and deletion of a single instance."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ...compose import render_compose, write_compose
from ...config import LOADER_LABELS, MEMORY_RE, java_for_mc, save_instance
from ...errors import ConfigError, MchostError
from ..app import WebState
from .dashboard import _engine_message, _load, _render, _sidebar_context

router = APIRouter()


# -- helpers ----------------------------------------------------------------------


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


def _try_load(state: WebState, slug: str) -> tuple[Any, str]:
    try:
        return _load(state, slug), ""
    except ConfigError as exc:
        return None, str(exc)


# -- edit ---------------------------------------------------------------------------


@router.get("/i/{slug}/edit")
async def edit_form(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _try_load(state, slug)
    if instance is None:
        return _page(request, state, "edit_instance.html", {"instance": None, "error": error}, slug=slug)
    return _page(
        request,
        state,
        "edit_instance.html",
        {"instance": instance, "labels": LOADER_LABELS, "error": ""},
        slug=slug,
    )


@router.post("/i/{slug}/edit")
async def edit_apply(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, load_error = _try_load(state, slug)
    if instance is None:
        return _page(
            request, state, "edit_instance.html", {"instance": None, "error": load_error}, slug=slug
        )

    form = await request.form()
    name = str(form.get("name") or "").strip()
    memory = str(form.get("memory") or "").strip().upper()
    mc_version = str(form.get("mc_version") or "").strip()
    loader_version = str(form.get("loader_version") or "").strip() or None

    error = ""
    if not name:
        error = "The instance needs a name."
    elif not MEMORY_RE.match(memory):
        error = "Memory must look like 4G or 4096M."
    elif not mc_version:
        error = "The Minecraft version cannot be empty."

    if not error:
        old = (
            instance.name,
            instance.memory,
            instance.mc_version,
            instance.loader_version,
            instance.java_version,
            dict(instance.modpack.resolved) if instance.modpack else None,
        )
        instance.name = name
        instance.memory = memory
        instance.mc_version = mc_version
        instance.loader_version = loader_version
        instance.java_version = java_for_mc(mc_version)
        if instance.modpack is not None:
            instance.modpack.resolved["minecraft"] = mc_version
            instance.modpack.resolved["loader"] = instance.loader
            instance.modpack.resolved["loader_version"] = loader_version or ""
        try:
            instance.validate()
            save_instance(state.layout, instance)
            write_compose(state.layout, instance)
        except (MchostError, OSError) as exc:
            (
                instance.name,
                instance.memory,
                instance.mc_version,
                instance.loader_version,
                instance.java_version,
                resolved,
            ) = old
            if resolved is not None and instance.modpack is not None:
                instance.modpack.resolved = resolved
            error = str(exc)

    if error:
        return _page(
            request,
            state,
            "edit_instance.html",
            {"instance": instance, "labels": LOADER_LABELS, "error": error},
            slug=slug,
        )
    return RedirectResponse(f"/i/{slug}", status_code=303)


# -- compose preview ------------------------------------------------------------------


@router.get("/i/{slug}/compose")
async def compose_view(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _try_load(state, slug)
    if instance is None:
        return _page(request, state, "compose_view.html", {"instance": None, "error": error}, slug=slug)
    path = state.layout.compose_file(slug)
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        source = "generated file"
    else:
        from ...paths import Layout as _L

        text = render_compose(instance, state.layout.compose_data_source(instance))
        source = "preview (not written yet)"
    return _page(
        request,
        state,
        "compose_view.html",
        {"instance": instance, "compose": text, "source": source, "error": ""},
        slug=slug,
    )


# -- deletion --------------------------------------------------------------------------


@router.get("/i/{slug}/delete")
async def delete_confirm(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _try_load(state, slug)
    if instance is None:
        return _page(request, state, "delete_confirm.html", {"instance": None, "error": error}, slug=slug)
    layout = state.layout
    return _page(
        request,
        state,
        "delete_confirm.html",
        {
            "instance": instance,
            "error": "",
            "paths": {
                "Instance (config, compose, pack)": layout.instance_dir(slug),
                "Data (the server itself)": layout.server_dir_for(instance),
                "Backups": layout.backups_for(slug),
            },
        },
        slug=slug,
    )


@router.post("/i/{slug}/delete")
async def delete_apply(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, error = _try_load(state, slug)
    if instance is None:
        return _page(
            request, state, "delete_confirm.html", {"instance": None, "error": error}, slug=slug
        )

    form = await request.form()
    confirm = str(form.get("confirm") or "").strip()
    if confirm != instance.name:
        layout = state.layout
        return _page(
            request,
            state,
            "delete_confirm.html",
            {
                "instance": instance,
                "error": f'Type "{instance.name}" exactly to confirm the deletion.',
                "paths": {
                    "Instance (config, compose, pack)": layout.instance_dir(slug),
                    "Data (the server itself)": layout.server_dir_for(instance),
                    "Backups": layout.backups_for(slug),
                },
            },
            slug=slug,
        )

    jobs = state.jobs
    assert jobs is not None
    engine = state.engine

    def run(_job) -> str:
        from ...instances import delete_instance

        removed = delete_instance(state.layout, instance, engine=engine)
        return "Deleted: " + ", ".join(str(path.name) for path in removed)

    jobs.submit("delete", f"Deleting {instance.name}", run, slug=slug)
    return RedirectResponse("/", status_code=303)
