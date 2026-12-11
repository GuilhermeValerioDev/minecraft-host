"""Modpacks: Modrinth browser, installs and updates, and local packs."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ...errors import MchostError
from ..app import WebState, format_size
from .dashboard import (
    _detail_context,
    _engine_message,
    _load,
    _render,
    _sidebar_context,
)

router = APIRouter()

MODRINTH_URL = "https://modrinth.com/project/{slug}"


def _load_instance(state: WebState, slug: str):
    try:
        return _load(state, slug), ""
    except MchostError as exc:
        return None, str(exc)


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


def _pane_context(
    state: WebState, instance, *, error: str = "", note: str = ""
) -> dict[str, Any]:
    pack = instance.modpack
    check = state.modpack_checks.get(instance.slug)
    check_data = None
    if check is not None:
        check_data = {
            "available": check.available,
            "reason": check.reason,
            "latest": check.latest.version_number,
            "mode": check.artifact.mode,
            "file": check.artifact.file.filename,
            "size": format_size(check.artifact.file.size),
        }
    return {
        "slug": instance.slug,
        "name": instance.name,
        "kind": instance.kind,
        "pack": pack,
        "url": MODRINTH_URL.format(slug=pack.project) if pack and pack.source == "modrinth" else "",
        "resolved": pack.resolved if pack else {},
        "check": check_data,
        "error": error,
        "note": note,
        "engine_error": _engine_message(state),
    }


def _fragment(request, state, instance, *, error: str = "", note: str = "") -> HTMLResponse:
    return _render(
        request,
        "partials/modpacks_pane.html",
        {"t": _pane_context(state, instance, error=error, note=note)},
    )


def _instance_shell(request, state, slug, tab, extra) -> HTMLResponse:
    try:
        instance = _load(state, slug)
        detail = _detail_context(state, instance)
    except MchostError as exc:
        detail = {"instance": None, "error": str(exc)}
        extra.setdefault(
            "table",
            {"slug": slug, "rows": [], "error": str(exc), "url": "", "resolved": {},
             "check": None, "kind": "server", "pack": None, "note": ""},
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


# -- instance pane -------------------------------------------------------------------


@router.get("/i/{slug}/modpacks")
async def modpacks_page(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return _instance_shell(request, state, slug, "modpacks", {})
    return _instance_shell(
        request,
        state,
        slug,
        "modpacks",
        {"table": _pane_context(state, instance)},
    )


@router.get("/i/{slug}/fragments/modpacks")
async def modpacks_fragment(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse("unknown instance", status_code=404)
    return _fragment(request, state, instance)


@router.post("/i/{slug}/modpacks/check")
async def check_updates(request: Request, slug: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse("unknown instance", status_code=404)
    from ...modrinth import check_modpack_update

    try:
        check = check_modpack_update(instance)
    except MchostError as exc:
        return _fragment(request, state, instance, error=str(exc))
    state.modpack_checks[slug] = check
    return _fragment(request, state, instance)


@router.post("/i/{slug}/modpacks/update")
async def update(request: Request, slug: str, version: str = Form(""), mode: str = Form("")) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    instance, _error = _load_instance(state, slug)
    if instance is None:
        return HTMLResponse("unknown instance", status_code=404)
    engine = state.engine
    jobs = state.jobs
    assert jobs is not None
    from ...modrinth import update_modpack

    def run(job) -> str:
        result = update_modpack(
            state.layout,
            instance,
            version_reference=version or None,
            mode=mode or None,
            engine=engine,
            progress=_download_progress(job),
        )
        return (
            f"Updated {result.project.title}: {result.old_version} → "
            f"{result.new_version}."
        )

    jobs.submit("modpack-update", f"Updating {instance.name}", run, slug=slug)
    return _fragment(request, state, instance)


def _download_progress(job):
    def progress(done: int, total: int) -> None:
        if total:
            job.set_progress(done, total, f"{format_size(done)} / {format_size(total)}")
        else:
            job.set_progress(done, 0, format_size(done))

    return progress


def _item_progress(job):
    def progress(done: int, total: int) -> None:
        job.set_progress(done, total, f"{done} / {total} files")

    return progress


# -- Modrinth browser ------------------------------------------------------------------


@router.get("/modpacks/search")
async def search(request: Request, q: str = "") -> HTMLResponse:
    state: WebState = request.app.state.mchost
    results: list[Any] = []
    error = ""
    if q.strip():
        from ...modrinth import search_modpacks

        try:
            results = search_modpacks(q.strip(), limit=24)
        except MchostError as exc:
            error = str(exc)
    return _page(
        request,
        state,
        "modpack_search.html",
        {"query": q, "results": results, "error": error},
    )


@router.get("/modpacks/pack/{reference}")
async def pack_page(request: Request, reference: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    from ...modrinth import get_project, get_versions

    error = ""
    project = None
    versions = []
    try:
        project = get_project(reference)
        versions = get_versions(project.slug)
    except MchostError as exc:
        error = str(exc)
    return _page(
        request,
        state,
        "modpack_pack.html",
        {
            "project": project,
            "versions": versions,
            "url": MODRINTH_URL.format(slug=project.slug) if project else "",
            "error": error,
        },
    )


@router.post("/modpacks/install")
async def install(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    jobs = state.jobs
    assert jobs is not None
    form = await request.form()
    project = str(form.get("project") or "").strip()
    version = str(form.get("version") or "").strip()
    name = str(form.get("name") or "").strip()
    mode = str(form.get("mode") or "auto")
    memory = str(form.get("memory") or "6G").strip() or "6G"
    if not project:
        return RedirectResponse("/modpacks/search", status_code=303)
    from ...modrinth import install_modpack

    def run(job) -> str:
        result = install_modpack(
            state.layout,
            project,
            version_reference=version or None,
            name=name or None,
            mode=mode,
            memory=memory,
            progress=_download_progress(job),
        )
        job.slug = result.instance.slug
        return f"Installed {result.project.title} {result.version.version_number}."

    label = f"Installing {name or project}"
    job = jobs.submit("modpack-install", label, run)
    return RedirectResponse(f"/jobs/{job.id}", status_code=303)


# -- job wait page ---------------------------------------------------------------------


@router.get("/jobs/{job_id}")
async def job_wait(request: Request, job_id: str) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    jobs = state.jobs
    assert jobs is not None
    job = jobs.get(job_id)
    if job is None:
        return _page(request, state, "job_wait.html", {"job": None})
    return _page(request, state, "job_wait.html", {"job": job.public()})


@router.get("/api/jobs/{job_id}")
async def job_status(request: Request, job_id: str) -> dict[str, Any]:
    state: WebState = request.app.state.mchost
    jobs = state.jobs
    assert jobs is not None
    job = jobs.get(job_id)
    if job is None:
        return {"status": "unknown"}
    return job.public()


# -- local CurseForge packs --------------------------------------------------------------


@router.get("/modpacks/local")
async def local_form(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    return _page(request, state, "modpack_local.html", {"step": "path", "info": None, "error": ""})


@router.post("/modpacks/local/inspect")
async def local_inspect(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    from ...localpack import inspect_local_pack
    from pathlib import Path

    form = await request.form()
    raw = str(form.get("archive") or "").strip()
    error = ""
    info = None
    if raw:
        try:
            info = inspect_local_pack(Path(raw))
        except MchostError as exc:
            error = str(exc)
    else:
        error = "Choose an archive path."
    if info is None:
        return _page(
            request,
            state,
            "modpack_local.html",
            {"step": "path", "info": None, "error": error, "archive": raw},
        )
    return _page(
        request,
        state,
        "modpack_local.html",
        {
            "step": "confirm",
            "info": info,
            "archive": raw,
            "error": "",
        },
    )


@router.post("/modpacks/local/install")
async def local_install(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    jobs = state.jobs
    assert jobs is not None
    from pathlib import Path

    from ...localpack import install_local_pack

    form = await request.form()
    archive = str(form.get("archive") or "").strip()
    name = str(form.get("name") or "").strip()
    loader = str(form.get("loader") or "vanilla").lower()
    mc_version = str(form.get("mc_version") or "").strip()
    loader_version = str(form.get("loader_version") or "").strip()
    memory = str(form.get("memory") or "6G").strip() or "6G"
    if not archive or not name or not mc_version:
        return RedirectResponse("/modpacks/local", status_code=303)

    def run(job) -> str:
        instance = install_local_pack(
            state.layout,
            Path(archive),
            name=name,
            loader=loader,
            mc_version=mc_version,
            loader_version=loader_version or None,
            memory=memory,
            progress=_item_progress(job),
        )
        job.slug = instance.slug
        return f"Installed local pack {instance.name}."

    job = jobs.submit("local-install", f"Installing {name}", run)
    return RedirectResponse(f"/jobs/{job.id}", status_code=303)
