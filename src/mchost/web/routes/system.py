"""Login, health checks (doctor), and legacy .env migration."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..app import WebState
from ..auth import SESSION_COOKIE, load_config, session_token, verify_password
from .dashboard import _engine_message, _render, _sidebar_context

router = APIRouter()


def _page(
    request: Request,
    state: WebState,
    template: str,
    context: dict[str, Any],
) -> HTMLResponse:
    context.setdefault("sidebar", _sidebar_context(state, None))
    context.setdefault("engine_error", _engine_message(state))
    return _render(request, template, context)


# -- login ---------------------------------------------------------------------------


@router.get("/login")
async def login_page(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    next_url = request.query_params.get("next", "/")
    if not next_url.startswith("/"):
        next_url = "/"
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request, "login.html", {"next": next_url, "error": ""}
    )


@router.post("/login")
async def login_submit(request: Request, password: str = Form("")) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    form = await request.form()
    next_url = str(form.get("next") or "/")
    if not next_url.startswith("/"):
        next_url = "/"
    config = load_config(state.layout)
    if not verify_password(config, password):
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": next_url, "error": "Wrong password."},
            status_code=401,
        )
    token = session_token(config)
    response = RedirectResponse(next_url, status_code=303)
    if token:
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            samesite="strict",
            max_age=60 * 60 * 24 * 30,
        )
    return response


# -- doctor ---------------------------------------------------------------------------


@router.get("/doctor")
async def doctor_page(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    from ...doctor import run_checks

    checks = run_checks(state.layout)
    legacy = {
        "present": state.layout.legacy_env.is_file(),
        "migrated": state.layout.migration_marker.is_file(),
    }
    return _page(
        request,
        state,
        "doctor.html",
        {"checks": checks, "legacy": legacy, "migrate_error": ""},
    )


@router.post("/migrate")
async def migrate(request: Request) -> HTMLResponse:
    state: WebState = request.app.state.mchost
    jobs = state.jobs
    assert jobs is not None
    from ...migrate import migrate as run_migrate

    def run(_job) -> str:
        result = run_migrate(state.layout)
        return f"Imported {result.instance.name} → {result.instance.slug}."

    jobs.submit("migrate", "Importing legacy .env", run)
    return RedirectResponse("/doctor", status_code=303)
