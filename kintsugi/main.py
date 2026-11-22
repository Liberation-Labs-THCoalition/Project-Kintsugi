"""Kintsugi FastAPI application."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from kintsugi import __version__
from kintsugi.api.auth import require_principal
from kintsugi.config.settings import settings

logger = logging.getLogger("kintsugi")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Database is optional for the framework layer: agents, sessions, the
    # dashboard, and the Oracle Loop are all process-local. Persistent
    # memory (CMA, temporal log) activates only when Postgres is reachable.
    # Load the built-in skill chip catalog so agents have skills to route to.
    try:
        from kintsugi.skills.bootstrap import register_builtin_chips

        register_builtin_chips()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("skill bootstrap failed: %s", exc)

    app.state.db_available = False
    try:
        from kintsugi.db import engine

        async with engine.connect() as conn:
            await conn.execute(__import__("sqlalchemy").text("SELECT 1"))
        app.state.db_available = True
    except Exception as exc:
        logger.warning(
            "database unavailable (%s) — running without persistent memory", exc
        )

    if settings.KINTSUGI_AUTH_DISABLED:
        logger.warning("KINTSUGI_AUTH_DISABLED is set: every request not from loopback will be refused")

    # Admin keys that name no person: the two-person rule assumes each is a different person (Vera, 10-19).
    try:
        from kintsugi.security.api_keys import admin_keys_without_person

        unnamed = admin_keys_without_person()
        if unnamed:
            logger.warning("admin keys with no person set (the two-person rule treats each as a different person; "
                           "set one with `keys set-person`): %s", ", ".join(unnamed))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("key store check failed: %s", type(exc).__name__)

    # The operator keys (KINTSUGI_OPERATOR_KEYS) are named at startup, and so is every listed id that grants nothing:
    # resolving them logs both (KeyStore.operator_ids). The retired KINTSUGI_OPERATOR_ORG never gets this far: the
    # settings refuse to load with it set.
    try:
        from kintsugi.security.api_keys import operator_keys

        operator_keys()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("operator key check failed: %s", type(exc).__name__)

    # Approvals a crash or restart left unrun: run them inside their window, expire the rest.
    try:
        from kintsugi.governance.consumer import sweep_approved

        swept = await sweep_approved()
        if swept["ran"] or swept["expired"]:
            logger.warning("consent sweep at startup: ran %s, expired %s", swept["ran"], swept["expired"])
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("consent sweep failed: %s", type(exc).__name__)

    # On-call roster entries that can't work are named now, not at the first raid (Vera, 2026-10-20).
    try:
        from kintsugi.governance.oncall import roster_problems

        for problem in roster_problems():
            logger.warning("on-call roster: %s", problem)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("on-call roster check failed: %s", type(exc).__name__)

    # On-call alerts whose acknowledgement window closed while the server was down are escalated now, and then
    # checked every ONCALL_TICK_SECONDS (kintsugi/governance/oncall.py). A failed check is logged and retried next tick.
    async def _oncall_loop() -> None:
        from kintsugi.governance.oncall import tick

        while True:
            try:
                escalated = await tick()
                if escalated:
                    logger.warning("on-call alerts escalated: %s", [r.id for r in escalated])
            except Exception as exc:
                logger.warning("on-call check failed: %s", type(exc).__name__)
            await asyncio.sleep(settings.ONCALL_TICK_SECONDS)

    oncall_task = asyncio.create_task(_oncall_loop())

    yield

    oncall_task.cancel()
    if app.state.db_available:
        from kintsugi.db import engine

        await engine.dispose()


app = FastAPI(
    title="Kintsugi Engine",
    version=__version__,
    lifespan=lifespan,
    # The docs enumerate every route, so they are off unless PUBLIC_DOCS is set (step 3).
    docs_url="/docs" if settings.PUBLIC_DOCS else None,
    redoc_url="/redoc" if settings.PUBLIC_DOCS else None,
    openapi_url="/openapi.json" if settings.PUBLIC_DOCS else None,
)

# Bearer keys need no credentials mode, and only these two request headers matter.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type"],
)

# --- Route registration (graceful if modules missing) ---
# Every router is included behind the principal dependency except the ones listed here; a route-table test fails if
# any route escapes it (step 3).
PUBLIC_ROUTE_MODULES = {"kintsugi.api.routes.health"}
_route_modules = [
    # Legacy org-scoped routes (DB-backed)
    "kintsugi.api.routes.health",
    "kintsugi.api.routes.agent",
    "kintsugi.api.routes.agent_v2",
    "kintsugi.api.routes.memory",
    "kintsugi.api.routes.config",
    # Framework layer (v1): agents, sessions, skills, oracle, events
    "kintsugi.api.routes.fleet",
    "kintsugi.api.routes.sessions",
    "kintsugi.api.routes.skills",
    "kintsugi.api.routes.oracle",
    "kintsugi.api.routes.events",
    "kintsugi.api.routes.consensus",
    "kintsugi.api.routes.oncall",
]

for _mod_path in _route_modules:
    try:
        import importlib

        _mod = importlib.import_module(_mod_path)
        _deps = [] if _mod_path in PUBLIC_ROUTE_MODULES else [Depends(require_principal)]
        app.include_router(_mod.router, dependencies=_deps)
    except (ImportError, AttributeError) as _exc:
        logger.warning("route module %s not loaded: %s", _mod_path, _exc)

# --- Dashboard (htmx, served from the package) ---
if settings.DASHBOARD_ENABLED:
    try:
        from kintsugi.dashboard import router as dashboard_router, static_dir

        app.include_router(dashboard_router, dependencies=[Depends(require_principal)])
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/", include_in_schema=False)
        async def root() -> RedirectResponse:
            return RedirectResponse("/dashboard")

    except Exception as _exc:  # pragma: no cover - packaging error
        logger.warning("dashboard not loaded: %s", _exc)


# --- Exception handlers ---

@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(PermissionError)
async def permission_error_handler(request: Request, exc: PermissionError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def generic_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
