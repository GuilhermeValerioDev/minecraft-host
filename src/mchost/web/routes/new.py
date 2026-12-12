"""Instance creation: the chooser and the custom-server wizard."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ...compose import write_compose
from ...config import (
    LOADERS,
    LOADER_LABELS,
    Instance,
    default_tz,
    java_for_mc,
    new_rcon_password,
    slugify,
    utc_now,
)
from ...errors import ConfigError, MchostError
from ..app import WebState
from .dashboard import _engine_message, _render, _sidebar_context

router = APIRouter()


# -- shared helpers -------------------------------------------------------------


def _page(
    request: Request,
    state: WebState,
    template: str,
    context: dict[str, Any],
    *,
    selected: str | None = None,
) -> HTMLResponse:
    context.setdefault("sidebar", _sidebar_context(state, selected))
    context.setdefault("engine_error", _engine_message(state))
    return _render(request, template, context)


# -- chooser ----------------------------------------------------------------------


@router.get("/new")
async def chooser(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    return _page(request, state, "new.html", {})


# -- wizard fragments ---------------------------------------------------------------


@router.get("/new/custom/versions")
async def mc_versions(request: Request) -> HTMLResponse:
    """The Minecraft version select, live from the loader's metadata."""
    from ...versions import supported_mc_versions

    loader = request.query_params.get("loader", "vanilla").lower()
    if loader not in LOADERS:
        loader = "vanilla"
    include = request.query_params.get("include", "").strip()
    error = ""
    versions: list[str] = []
    try:
        versions = supported_mc_versions(loader)
    except MchostError as exc:
        error = str(exc)
    return _render(
        request,
        "partials/mc_versions.html",
        {
            "loader": loader,
            "versions": versions,
            "error": error,
            "include": include,
        },
    )


@router.get("/new/custom/builds")
async def loader_builds(request: Request) -> HTMLResponse:
    """The loader build select for one loader + Minecraft version."""
    from ...versions import loader_builds as fetch_builds

    loader = request.query_params.get("loader", "vanilla").lower()
    mc = request.query_params.get("mc_version", "").strip()
    selected = request.query_params.get("selected", "").strip()
    builds: list[Any] = []
    error = ""
    if loader in LOADERS and loader != "vanilla" and mc:
        try:
            builds = fetch_builds(loader, mc)
        except MchostError as exc:
            error = str(exc)
    return _render(
        request,
        "partials/loader_builds.html",
        {
            "loader": loader,
            "mc": mc,
            "builds": builds,
            "error": error,
            "selected": selected,
        },
    )


# -- creation -----------------------------------------------------------------------


def _int_form(form, key: str, default: int) -> int:
    raw = (form.get(key) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@router.post("/new/custom")
async def create_custom(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    form = await request.form()
    form_data = {key: str(value) for key, value in form.items()}

    context = _form_context(form_data)
    name = (form_data.get("name") or "").strip()
    loader = (form_data.get("loader") or "vanilla").lower()
    mc_version = (form_data.get("mc_version") or "").strip()
    loader_version = (form_data.get("loader_version") or "").strip() or None

    slug = slugify(name)
    if not name:
        context["error"] = "The instance needs a name."
        return _page(request, state, "new_custom.html", context)
    if state.layout.config_file(slug).is_file():
        context["error"] = f"An instance named {slug!r} already exists."
        return _page(request, state, "new_custom.html", context)
    if not mc_version:
        context["error"] = "Pick a Minecraft version."
        return _page(request, state, "new_custom.html", context)

    java_raw = (form_data.get("java_version") or "").strip()
    java_version = int(java_raw) if java_raw.isdigit() else None
    bluemap = form_data.get("bluemap") == "on"
    bluemap_port = _int_form(form_data, "bluemap_port", 8100) if bluemap else None

    instance = Instance(
        name=name,
        slug=slug,
        kind="server",
        loader=loader,
        mc_version=mc_version,
        loader_version=loader_version,
        memory=((form_data.get("memory") or "4G").strip() or "4G").upper(),
        tz=(form_data.get("tz") or "").strip() or default_tz(),
        java_version=java_version,
        eula=True,
        rcon_password=form_data.get("rcon_password") or new_rcon_password(),
        port=_int_form(form_data, "port", 25565),
        rcon_port=_int_form(form_data, "rcon_port", 25575),
        bluemap_port=bluemap_port,
        motd=(form_data.get("motd") or "").strip(),
        created_at=utc_now(),
    )
    try:
        instance.validate()
    except ConfigError as exc:
        context["error"] = str(exc)
        return _page(request, state, "new_custom.html", context)

    layout = state.layout
    layout.instance_dir(slug).mkdir(parents=True, exist_ok=True)
    layout.server_dir(slug).mkdir(parents=True, exist_ok=True)
    layout.backups_for(slug).mkdir(parents=True, exist_ok=True)
    from ...config import save_instance

    save_instance(layout, instance)
    write_compose(layout, instance)
    return RedirectResponse(f"/i/{slug}", status_code=303)


def _form_context(form_data: dict[str, str]) -> dict[str, Any]:
    return {
        "loaders": LOADERS,
        "labels": LOADER_LABELS,
        "form": form_data,
        "defaults": {
            "loader": form_data.get("loader") or "vanilla",
            "memory": form_data.get("memory") or "4G",
            "tz": form_data.get("tz") or default_tz(),
            "port": form_data.get("port") or "25565",
            "rcon_port": form_data.get("rcon_port") or "25575",
            "bluemap_port": form_data.get("bluemap_port") or "8100",
        },
    }


@router.get("/new/custom")
async def custom_form(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    return _page(request, state, "new_custom.html", _form_context({}))
