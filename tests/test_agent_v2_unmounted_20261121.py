"""agent_v2 stays unmounted until it is scoped (round 5's verifier, INFO; Vera's review of 0dd8de6, 2026-11-21).

kintsugi.api.routes.agent_v2 is listed in main.py's route modules, but it doesn't import (it asks agent.py for a
_get_llm_client that doesn't exist), so main.py logs it as not loaded and mounts nothing. Vera, on the legacy agent
route: "I didn't check whether agent_v2 does the same", meaning store the caller's whole context, its location
included, and answer for the whole org. Fixing that import would mount the route unchecked, with no test failing.

This test fails the moment agent_v2 is mounted, however it happens. The legacy-route branch, when it scopes agent_v2,
updates this test on purpose, in the same commit; nobody should "fix" the import without doing that.
"""

from __future__ import annotations

import ast
from pathlib import Path

import httpx

import kintsugi
from kintsugi.main import app
from tests.conftest import mint

SOURCE = Path(kintsugi.__file__).resolve().parent / "api" / "routes" / "agent_v2.py"
MODULE = "kintsugi.api.routes.agent_v2"


def _declared_paths() -> list[str]:
    """agent_v2's routes, read from its source, so this doesn't lean on the import failing: the router's prefix plus
    each @router.<method>("path") it declares."""
    tree = ast.parse(SOURCE.read_text())
    prefix, paths = "", []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "APIRouter":
            prefix = next((kw.value.value for kw in node.keywords if kw.arg == "prefix"), "")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for deco in node.decorator_list:
                if isinstance(deco, ast.Call) and ast.unparse(deco.func).startswith("router.") and deco.args:
                    paths.append(deco.args[0].value)
    return [prefix + p for p in paths]


def test_the_check_reads_agent_v2s_routes():
    assert _declared_paths() == ["/api/v2/agent/message"]


def test_agent_v2_is_not_mounted():
    served = {getattr(route, "path", "") for route in app.routes}
    modules = {getattr(getattr(route, "endpoint", None), "__module__", None) for route in app.routes}
    assert MODULE not in modules
    assert not set(_declared_paths()) & served
    assert not [p for p in served if p.startswith("/api/v2/agent")]


async def test_its_route_answers_404_to_a_real_key():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=mint("member", "org-v2")) as c:
        for path in _declared_paths():
            r = await c.post(path, json={"message": "hello", "org_id": "org-v2"})
            assert (r.status_code, r.json()) == (404, {"detail": "Not Found"}), (path, r.status_code, r.text)
