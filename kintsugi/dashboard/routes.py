"""Dashboard routes: full page + htmx partials + form actions."""

from __future__ import annotations

import logging
import secrets
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRoute
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from kintsugi.agents.manager import get_agent_manager
from kintsugi.api.auth import Principal, audit, require_admin
from kintsugi.agents.personality import get_personality_registry
from kintsugi.agents.sessions import get_session_manager
from kintsugi.oracle.monitor import get_oracle_monitor
from kintsugi.org_scope import in_scope
from kintsugi.skills.registry import get_registry

logger = logging.getLogger(__name__)

_here = Path(__file__).resolve().parent
static_dir = _here / "static"
templates = Jinja2Templates(directory=str(_here / "templates"))
# One URL path segment, every reserved character encoded ('/' too, which Jinja's urlencode leaves alone). Agent ids are
# checked when they are made (manager.check_agent_id); this is the second layer.
templates.env.filters["path_segment"] = lambda value: quote(str(value), safe="")


def content_security_policy(nonce: str) -> str:
    """The dashboard's policy: only scripts carrying this response's nonce run, and nothing else loads from anywhere
    but this server. Defence in depth under Jinja's autoescape (O12; Vera's review of 0dd8de6, 2026-11-21): markup that
    ever escaped a template still couldn't run script. Styles may be inline (the page's own <style>, style attributes
    and htmx's indicator style); a style can't run script."""
    return "; ".join([
        "default-src 'none'",
        f"script-src 'nonce-{nonce}'",
        "style-src 'self' 'unsafe-inline'",
        "connect-src 'self'",
        "img-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ])


class DashboardRoute(APIRoute):
    """Every dashboard route: a fresh script nonce per response, for the templates (``csp_nonce``), and the policy
    that names it on the response. A route class rather than a call in each handler, so a new route can't miss it."""

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()

        async def with_policy(request: Request) -> Response:
            nonce = secrets.token_urlsafe(18)
            request.state.csp_nonce = nonce
            response = await handler(request)
            response.headers["Content-Security-Policy"] = content_security_policy(nonce)
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response

        return with_policy


# The admin console: its actions change state, so the whole dashboard is admin-only (step 3). Its partials show the key's
# own org's agents, sessions and Oracle verdicts, and its actions reach only that org's agents; only the operator key
# (KINTSUGI_OPERATOR_KEYS) sees and stops every org's (batch 8's verifier, O8: an admin of one org read another's
# verdicts here). The Oracle mode is one setting for the whole server, as on PUT /api/v1/oracle/mode.
router = APIRouter(prefix="/dashboard", tags=["dashboard"], include_in_schema=False, route_class=DashboardRoute,
                   dependencies=[Depends(require_admin)])

# The dashboard's own chat sessions, one per personality, created lazily.
_chat_sessions: dict[tuple, str] = {}   # (org, key, personality) -> session id


def _in_scope(org_id: str | None, scope) -> bool:
    """Whether a record of ``org_id`` is shown to a console scoped to ``scope`` (ALL_ORGS: the operator, every org;
    None raises, kintsugi.org_scope)."""
    return in_scope(org_id, scope)


def _context(request: Request, principal: Principal) -> dict:
    manager = get_agent_manager()
    sessions = get_session_manager()
    oracle = get_oracle_monitor()
    scope = principal.console_scope
    return {
        "request": request,
        "csp_nonce": getattr(request.state, "csp_nonce", ""),
        "agents": [a.describe() for a in manager.list() if _in_scope(a.org_id, scope)],
        "sessions": [s.to_dict() for s in sessions.list() if _in_scope(s.org_id, scope)],
        "oracle": oracle.status(),
        "verdicts": oracle.recent_verdicts(limit=10, org_id=scope)[::-1],
        "skills": get_registry().list_all(),
        "personalities": [p.to_dict() for p in get_personality_registry().list()],
    }


@router.get("", response_class=HTMLResponse)
async def index(request: Request, principal: Principal = Depends(require_admin)) -> HTMLResponse:
    return templates.TemplateResponse(request, "index.html", _context(request, principal))


@router.get("/partials/agents", response_class=HTMLResponse)
async def partial_agents(request: Request, principal: Principal = Depends(require_admin)) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/agents.html", _context(request, principal))


@router.get("/partials/sessions", response_class=HTMLResponse)
async def partial_sessions(request: Request, principal: Principal = Depends(require_admin)) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/sessions.html", _context(request, principal))


@router.get("/partials/oracle", response_class=HTMLResponse)
async def partial_oracle(request: Request, principal: Principal = Depends(require_admin)) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/oracle.html", _context(request, principal))


@router.get("/partials/skills", response_class=HTMLResponse)
async def partial_skills(request: Request, principal: Principal = Depends(require_admin)) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/skills.html", _context(request, principal))


@router.post("/actions/spawn", response_class=HTMLResponse)
async def action_spawn(request: Request, personality: str = Form("default"),
                       principal: Principal = Depends(require_admin)) -> HTMLResponse:
    try:
        get_agent_manager().spawn(personality=personality, org_id=principal.org_id)
    except Exception as exc:
        logger.warning("dashboard spawn failed: %s", exc)
    return templates.TemplateResponse(request, "partials/agents.html", _context(request, principal))


@router.post("/actions/stop/{agent_id}", response_class=HTMLResponse)
async def action_stop(request: Request, agent_id: str,
                      principal: Principal = Depends(require_admin)) -> HTMLResponse:
    manager = get_agent_manager()
    try:
        if _in_scope(manager.get(agent_id).org_id, principal.console_scope):   # another org's agent reads as unknown
            manager.stop(agent_id)
    except KeyError:
        pass
    return templates.TemplateResponse(request, "partials/agents.html", _context(request, principal))


@router.post("/actions/oracle-mode", response_class=HTMLResponse)
async def action_oracle_mode(request: Request, mode: str = Form("observe"),
                             principal: Principal = Depends(require_admin)) -> HTMLResponse:
    if mode in ("off", "observe", "enforce"):
        audit(principal, "oracle.mode", old=get_oracle_monitor().mode, new=mode, via="dashboard")
        get_oracle_monitor().mode = mode
    return templates.TemplateResponse(request, "partials/oracle.html", _context(request, principal))


@router.post("/actions/chat", response_class=HTMLResponse)
async def action_chat(
    request: Request,
    message: str = Form(...),
    personality: str = Form("default"),
    principal: Principal = Depends(require_admin),
) -> HTMLResponse:
    sessions = get_session_manager()
    turn = None
    error = None
    # The dashboard acts as the admin's own key, in the admin's own org, like every other route: it used to be user
    # "dashboard" in org "default", so a held action's asker and org were wrong (Vera, 10-18 follow-ons).
    who, key = f"key:{principal.key_id}", (principal.org_id, principal.key_id, personality)
    try:
        session_id = _chat_sessions.get(key)
        if session_id is None or session_id not in {s.id for s in sessions.list()}:
            session = sessions.create(personality=personality, org_id=principal.org_id, user_id=who)
            _chat_sessions[key] = session.id
            session_id = session.id
        turn = (await sessions.send_message(session_id, message, user_id=who)).to_dict()
    except Exception as exc:
        logger.warning("dashboard chat failed: %s", exc)
        error = str(exc)
    ctx = _context(request, principal)
    ctx.update({"turn": turn, "error": error, "sent_message": message})
    return templates.TemplateResponse(request, "partials/chat_turn.html", ctx)
