"""A read of every org is said out loud (Vera's review of 0dd8de6, question 1, 2026-11-21).

On 0dd8de6, OracleLoopMonitor.recent_verdicts and EventBus.recent took ``org_id=None`` by default, and None meant every
org: a caller that forgot the argument, or passed a key's missing org, read every org's records. Now org_id is a
keyword with no default, None raises TypeError, and the operator's unscoped read is the sentinel ALL_ORGS
(kintsugi.org_scope), which only Principal.console_scope produces, for the operator key.

"A forgotten argument should read nothing": here it raises, so it can't read anything, and the mistake is loud.
"""

from __future__ import annotations

import ast
import copy
import pickle
from pathlib import Path

import pytest

import kintsugi
from kintsugi.agents.events import EventBus, FrameworkEvent, visible_to
from kintsugi.api.auth import Principal
from kintsugi.api.routes.events import stream_events
from kintsugi.config.settings import settings
from kintsugi.dashboard.routes import _in_scope
from kintsugi.oracle.hooks import AgentTurn
from kintsugi.oracle.monitor import OracleLoopMonitor
from kintsugi.org_scope import ALL_ORGS, _AllOrgs, in_scope, reader_scope
from kintsugi.security.api_keys import get_key_store

PACKAGE = Path(kintsugi.__file__).resolve().parent


def _turn(agent: str, org=None) -> AgentTurn:
    metadata = {"personality": "default"} | ({"org_id": org} if org is not None else {})
    return AgentTurn(agent_id=agent, session_id=None, user_input="hi", response="hello", metadata=metadata)


async def _monitor() -> OracleLoopMonitor:
    monitor = OracleLoopMonitor(mode="observe")
    for agent, org in (("a-1", "org-a"), ("b-1", "org-b"), ("none-1", None), ("lit-1", "ALL_ORGS"), ("star-1", "*")):
        await monitor.review(_turn(agent, org))
    return monitor


def _bus() -> EventBus:
    bus = EventBus()
    for org in ("org-a", "org-b", None, "ALL_ORGS", "*"):
        bus.publish("x.event", {"org": org}, agent_id=f"agent-{org}", org_id=org)
    return bus


# --- a forgotten argument raises -----------------------------------------------------------------------------------

async def test_recent_verdicts_without_an_org_raises():
    for monitor in (OracleLoopMonitor(), await _monitor()):
        with pytest.raises(TypeError):
            monitor.recent_verdicts()
        with pytest.raises(TypeError):
            monitor.recent_verdicts(limit=50)
        with pytest.raises(TypeError):
            monitor.recent_verdicts(50, "org-a")              # keyword only: a positional org is refused too


def test_event_bus_recent_without_an_org_raises():
    for bus in (EventBus(), _bus()):
        with pytest.raises(TypeError):
            bus.recent()
        with pytest.raises(TypeError):
            bus.recent(limit=100, type_prefix="x")
        with pytest.raises(TypeError):
            bus.recent(100, None, "org-a")


# --- None raises, on an empty store as on a full one ---------------------------------------------------------------

async def test_none_raises_in_both_stores_even_when_they_are_empty():
    for monitor in (OracleLoopMonitor(), await _monitor()):
        with pytest.raises(TypeError):
            monitor.recent_verdicts(limit=50, org_id=None)
    for bus in (EventBus(), _bus()):
        with pytest.raises(TypeError):
            bus.recent(limit=100, org_id=None)


def test_none_raises_in_every_scope_check():
    event = FrameworkEvent(type="x", org_id="org-a")
    for check in (lambda: visible_to(event, None), lambda: in_scope("org-a", None), lambda: reader_scope(None),
                  lambda: _in_scope("org-a", None), lambda: reader_scope(0), lambda: reader_scope(["org-a"])):
        with pytest.raises(TypeError):
            check()


async def test_the_stream_refuses_a_none_scope_before_it_opens():
    class _Request:
        async def is_disconnected(self) -> bool:
            return False

    with pytest.raises(TypeError):
        await stream_events(_Request(), Principal(org_id=None, key_id="k", role="admin"))  # type: ignore[arg-type]


# --- what each scope reads -----------------------------------------------------------------------------------------

async def test_all_orgs_reads_every_org_and_the_records_of_none_and_an_org_reads_only_its_own():
    monitor, bus = await _monitor(), _bus()
    assert [v["agent_id"] for v in monitor.recent_verdicts(org_id=ALL_ORGS)] == ["a-1", "b-1", "none-1", "lit-1",
                                                                                 "star-1"]
    assert [e.org_id for e in bus.recent(org_id=ALL_ORGS)] == ["org-a", "org-b", None, "ALL_ORGS", "*"]
    assert [v["agent_id"] for v in monitor.recent_verdicts(org_id="org-a")] == ["a-1"]
    assert [e.org_id for e in bus.recent(org_id="org-b")] == ["org-b"]
    for blank in ("", ):
        assert monitor.recent_verdicts(org_id=blank) == [] and bus.recent(org_id=blank) == []


async def test_an_org_spelled_like_the_sentinel_is_just_an_org():
    monitor, bus = await _monitor(), _bus()
    assert [v["agent_id"] for v in monitor.recent_verdicts(org_id="ALL_ORGS")] == ["lit-1"]
    assert [v["agent_id"] for v in monitor.recent_verdicts(org_id="*")] == ["star-1"]
    assert [e.org_id for e in bus.recent(org_id="ALL_ORGS")] == ["ALL_ORGS"]
    assert monitor.recent_verdicts(org_id="None") == [] and bus.recent(org_id="None") == []


def test_the_sentinel_is_one_object_and_no_string():
    assert _AllOrgs() is ALL_ORGS and copy.deepcopy(ALL_ORGS) is ALL_ORGS
    assert pickle.loads(pickle.dumps(ALL_ORGS)) is ALL_ORGS
    assert not isinstance(ALL_ORGS, str) and ALL_ORGS != "ALL_ORGS"


# --- ALL_ORGS comes only from the operator path --------------------------------------------------------------------

@pytest.mark.parametrize("listed", [False, True])
def test_console_scope_is_all_orgs_only_for_a_listed_admin_key(listed, monkeypatch):
    op, _ = get_key_store().create("org-op", "admin", "operator")
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", op.id if listed else "")
    for org in ("org-op", "org-x", ""):
        for key_id in (op.id, "k"):
            for role in ("member", "admin"):
                scope = Principal(org_id=org, key_id=key_id, role=role).console_scope
                if listed and key_id == op.id and role == "admin":
                    assert scope is ALL_ORGS
                else:
                    assert scope == org and scope is not ALL_ORGS, (org, key_id, role)


def _names(tree: ast.AST):
    """Every use of ALL_ORGS or _AllOrgs in a module (a name, an attribute, an import, or a string naming one), with
    the function it sits in ('' at module level). Docstrings that mention it are not uses."""
    def walk(node, where):
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else where
            if isinstance(child, ast.Name) and child.id in ("ALL_ORGS", "_AllOrgs"):
                yield child.id, where
            elif isinstance(child, ast.Attribute) and child.attr in ("ALL_ORGS", "_AllOrgs"):
                yield child.attr, where
            elif isinstance(child, ast.Constant) and child.value in ("ALL_ORGS", "_AllOrgs"):
                yield f"string {child.value}", where       # getattr(module, "ALL_ORGS") is the same thing
            elif isinstance(child, ast.ImportFrom):
                for alias in child.names:
                    star = alias.name == "*" and "org_scope" in (child.module or "")
                    if alias.name in ("ALL_ORGS", "_AllOrgs") or star:
                        yield f"import {alias.name}", where
            yield from walk(child, inner)
    yield from walk(tree, "")


def test_all_orgs_appears_only_in_its_module_and_in_console_scope():
    uses = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        rel = path.relative_to(PACKAGE).as_posix()
        if rel == "org_scope.py":
            continue
        found = list(_names(ast.parse(path.read_text(), filename=rel)))
        if found:
            uses[rel] = found
    assert uses == {"api/auth.py": [("import ALL_ORGS", ""), ("ALL_ORGS", "console_scope")]}, uses
