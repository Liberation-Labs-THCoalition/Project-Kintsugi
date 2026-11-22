"""The admin console is per org, and a chosen agent id can't steer a dashboard action (batch 8's verifier, round 3).

Two MEDIUM findings on fix/org-scope-20261112 at efe93fb:

- O8, the rest of it: an admin key of org B read org A's verdicts through GET /dashboard/partials/oracle and
  /api/v1/events/recent (oracle.verdict events carried no org). CC's call: the dashboard and the events feed are
  per org for an org's admin key; only an operator key, an admin key named by id in settings.KINTSUGI_OPERATOR_KEYS
  (unset by default; until 2026-11-21 it was every admin key of one org), sees every org's, and the events that belong
  to no org.
- A member chose the agent id 'x/../../oracle-mode' (201), and the admin's agents partial rendered it into
  hx-post="/dashboard/actions/stop/x/../../oracle-mode", which a browser resolves to /dashboard/actions/oracle-mode.
  Ids are now checked when an agent is made, and the template encodes the id as one path segment.

Each test goes through the real app with real keys, except where it says why not.
"""

from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest

from kintsugi.agents.events import FrameworkEvent, get_event_bus, visible_to
from kintsugi.agents.manager import AgentManager, check_agent_id, get_agent_manager
from kintsugi.api.auth import Principal
from kintsugi.api.routes.events import stream_events
from kintsugi.config.settings import settings
from kintsugi.dashboard.routes import templates
from kintsugi.main import app
from kintsugi.org_scope import ALL_ORGS
from kintsugi.security.api_keys import get_key_store
from tests.conftest import mint


def new_org() -> str:
    return f"org-{uuid.uuid4().hex[:10]}"


@pytest.fixture(autouse=True)
def _no_operator(monkeypatch):
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", "")


@pytest.fixture
async def call():
    """One request through the real app; every agent a test spawns over the API is stopped afterwards."""
    spawned: list[tuple[str, dict]] = []

    async def _call(method: str, path: str, headers: dict, **kw) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            r = await c.request(method, path, **kw)
        if method == "POST" and path == "/api/v1/agents" and r.status_code == 201:
            spawned.append((r.json()["id"], headers))
        return r

    yield _call
    for agent, headers in spawned:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            await c.delete(f"/api/v1/agents/{agent}")


async def busy_agent(call, headers: dict) -> tuple[str, str]:
    """An agent of this key's org with one session and one turn, so one verdict and its events: (agent, session)."""
    r = await call("POST", "/api/v1/agents", headers, json={"personality": "default"})
    assert r.status_code == 201, r.text
    agent = r.json()["id"]
    r = await call("POST", f"/api/v1/agents/{agent}/messages", headers, json={"message": "hello"})
    assert r.status_code == 200, r.text
    r = await call("POST", "/api/v1/sessions", headers, json={"agent_id": agent})
    assert r.status_code == 201, r.text
    return agent, r.json()["id"]


async def console(call, headers: dict) -> dict[str, str]:
    """Everything the admin console shows a key: each partial's markup and the events feed's JSON."""
    out = {}
    for name in ("oracle", "agents", "sessions"):
        r = await call("GET", f"/dashboard/partials/{name}", headers)
        assert r.status_code == 200, r.text
        out[name] = r.text
    r = await call("GET", "/dashboard", headers)
    assert r.status_code == 200, r.text
    out["index"] = r.text
    r = await call("GET", "/api/v1/events/recent?limit=500", headers)
    assert r.status_code == 200, r.text
    out["events"] = r.text
    return out


async def test_an_org_admin_sees_only_its_own_orgs_agents_verdicts_sessions_and_events(call):
    org_a, org_b = new_org(), new_org()
    admin_a, admin_b = mint("admin", org_a), mint("admin", org_b)
    agent_a, session_a = await busy_agent(call, mint("member", org_a))
    agent_b, session_b = await busy_agent(call, mint("member", org_b))

    seen_by_b = await console(call, admin_b)
    for name, text in seen_by_b.items():
        assert agent_a not in text, name
        assert session_a not in text, name
    assert agent_b in seen_by_b["oracle"] and agent_b in seen_by_b["agents"] and agent_b in seen_by_b["events"]
    assert session_b in seen_by_b["sessions"]

    seen_by_a = await console(call, admin_a)
    for name, text in seen_by_a.items():
        assert agent_b not in text, name
    assert agent_a in seen_by_a["oracle"] and agent_a in seen_by_a["agents"] and agent_a in seen_by_a["events"]

    r = await call("GET", "/api/v1/events/recent?limit=500", admin_b)
    events = r.json()["events"]
    assert {e["org_id"] for e in events} == {org_b}          # every event it reads is its org's, none org-less
    assert {"agent.spawned", "message.received", "oracle.verdict", "session.created"} <= {e["type"] for e in events}


async def test_the_events_feed_filters_before_the_limit(call):
    org_a, org_b = new_org(), new_org()
    agent_b, _ = await busy_agent(call, mint("member", org_b))
    await busy_agent(call, mint("member", org_a))            # org A's events are the newest
    r = await call("GET", "/api/v1/events/recent?limit=1&type_prefix=oracle", mint("admin", org_b))
    assert [e["agent_id"] for e in r.json()["events"]] == [agent_b]


async def test_a_closed_session_s_event_is_its_orgs(call):
    """Round 3's verifier (V13): session.closed published with no org survived every test. An org-less event fails
    closed (only the operator sees it), so the org's own admin would lose its session closes. Closing goes through the
    real route; the session is not closed in busy_agent, since the sessions partial shows only open ones."""
    org_a, org_b = new_org(), new_org()
    member_b = mint("member", org_b)
    _, session_b = await busy_agent(call, member_b)
    r = await call("DELETE", f"/api/v1/sessions/{session_b}", member_b)
    assert r.status_code == 200, r.text

    async def closes_seen_by(admin: dict) -> list:
        r = await call("GET", "/api/v1/events/recent?limit=500&type_prefix=session.closed", admin)
        assert r.status_code == 200, r.text
        return [e["org_id"] for e in r.json()["events"] if e["session_id"] == session_b]

    assert await closes_seen_by(mint("admin", org_b)) == [org_b]
    assert await closes_seen_by(mint("admin", org_a)) == []


async def test_only_the_operator_key_sees_every_org_and_the_events_of_none(call, monkeypatch):
    org_a, org_b, org_op = new_org(), new_org(), new_org()
    agent_a, _ = await busy_agent(call, mint("member", org_a))
    agent_b, _ = await busy_agent(call, mint("member", org_b))
    orgless = get_event_bus().publish("test.orgless", {"marker": uuid.uuid4().hex})
    marker = orgless.data["marker"]

    op, op_key = get_key_store().create(org_op, "admin", "operator")
    admin_op, member_op = {"Authorization": f"Bearer {op_key}"}, mint("member", org_op)
    before = await console(call, admin_op)                   # no operator key named: just another org's admin
    assert agent_a not in before["oracle"] and agent_b not in before["oracle"] and marker not in before["events"]

    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", op.id)
    seen = await console(call, admin_op)
    for agent in (agent_a, agent_b):
        assert agent in seen["oracle"] and agent in seen["agents"] and agent in seen["events"]
    assert marker in seen["events"]
    # Another admin key of the same org is not an operator, nor is the org's member key (here, and as a principal
    # anywhere else that asks), and other orgs' admins stay scoped
    seen_by_peer = await console(call, mint("admin", org_op))
    assert agent_a not in seen_by_peer["oracle"] and marker not in seen_by_peer["events"]
    assert (await call("GET", "/api/v1/events/recent", member_op)).status_code == 403
    assert not Principal(org_id=org_op, key_id=op.id, role="member").is_operator
    assert not Principal(org_id=org_op, key_id="k", role="admin").is_operator
    assert Principal(org_id=org_op, key_id=op.id, role="admin").is_operator
    seen_by_a = await console(call, mint("admin", org_a))
    assert agent_b not in seen_by_a["oracle"] and marker not in seen_by_a["events"]


def test_a_blank_scope_sees_nothing_and_an_orgless_event_belongs_to_no_org():
    orgless, of_a = FrameworkEvent(type="x"), FrameworkEvent(type="x", org_id="org-a")
    assert visible_to(orgless, ALL_ORGS) and visible_to(of_a, ALL_ORGS)    # the operator's unscoped view
    assert not visible_to(orgless, "org-a") and visible_to(of_a, "org-a") and not visible_to(of_a, "org-b")
    assert not visible_to(FrameworkEvent(type="x", org_id=""), "") and not visible_to(orgless, "")
    assert Principal(org_id="", key_id="k", role="admin").console_scope == ""   # blank: not the operator's ALL_ORGS


async def test_the_live_stream_sends_an_admin_only_its_own_orgs_events():
    """The SSE stream never ends, so this drives the route's generator directly: org A's event is published first,
    then org B's, and the first frame org B's admin gets must be B's."""
    class _Request:
        async def is_disconnected(self) -> bool:
            return False

    org_a, org_b = new_org(), new_org()
    response = await stream_events(_Request(), Principal(org_id=org_b, key_id="k-b", role="admin"))
    frames = response.body_iterator
    first = asyncio.ensure_future(frames.__anext__())
    for _ in range(20):
        await asyncio.sleep(0)
        if get_event_bus().subscriber_count:
            break
    bus = get_event_bus()
    a_marker, b_marker = uuid.uuid4().hex, uuid.uuid4().hex
    bus.publish("oracle.verdict", {"marker": a_marker}, agent_id="agent-a", org_id=org_a)
    bus.publish("test.orgless", {"marker": uuid.uuid4().hex})
    bus.publish("oracle.verdict", {"marker": b_marker}, agent_id="agent-b", org_id=org_b)
    # The bound is a hang guard, not a measurement: the events are already queued, so the frame comes at once; a
    # filter that drops B's event too would otherwise wait out the route's 15 s heartbeat and send ": heartbeat".
    frame = await asyncio.wait_for(first, timeout=30)
    await frames.aclose()
    assert b_marker in frame and a_marker not in frame


async def test_the_dashboard_stops_and_spawns_only_in_the_admins_org(call):
    org_a, org_b = new_org(), new_org()
    agent_a, _ = await busy_agent(call, mint("member", org_a))
    admin_b = mint("admin", org_b)
    r = await call("POST", f"/dashboard/actions/stop/{agent_a}", admin_b)
    assert r.status_code == 200
    assert get_agent_manager().get(agent_a).state.value != "stopped"     # another org's agent reads as unknown

    manager = get_agent_manager()
    before = {a.id for a in manager.list()}
    r = await call("POST", "/dashboard/actions/spawn", admin_b, data={"personality": "default"})
    assert r.status_code == 200
    [new] = [a for a in manager.list() if a.id not in before]
    try:
        assert new.org_id == org_b
    finally:
        manager.stop(new.id)

    r = await call("POST", f"/dashboard/actions/stop/{agent_a}", mint("admin", org_a))
    assert get_agent_manager().get(agent_a).state.value == "stopped"     # its own org's admin can


BAD_IDS = ["x/../../oracle-mode", "..", ".", "a/b", "a\\b", "a%2Fb", "%2e%2e", "a?b", "a#b", " a", "", "-a",
           ".hidden", "a" * 129, "agent\n1"]
GOOD_IDS = ["agent-x", "a", "Stored.blank_1", "a" * 128, "agent-1a2b3c4d"]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_an_agent_id_that_could_steer_a_url_is_refused_when_the_agent_is_made(bad):
    with pytest.raises(ValueError):
        check_agent_id(bad)
    manager = AgentManager()
    with pytest.raises(ValueError):
        manager.spawn(agent_id=bad)
    assert manager.list() == []


@pytest.mark.parametrize("good", GOOD_IDS)
def test_a_plain_agent_id_is_kept(good):
    manager = AgentManager()
    assert manager.spawn(agent_id=good).id == good
    manager.stop(good)


async def test_the_api_refuses_a_member_chosen_traversal_id_and_the_admin_sees_no_steered_url(call):
    org = new_org()
    member, admin = mint("member", org), mint("admin", org)
    for bad in ("x/../../oracle-mode", "..", "a%2Fb"):
        r = await call("POST", "/api/v1/agents", member, json={"personality": "default", "agent_id": bad})
        assert r.status_code == 422, (bad, r.status_code)
    r = await call("GET", "/dashboard/partials/agents", admin)
    assert "oracle-mode" not in r.text


def test_the_agents_partial_encodes_the_id_as_one_path_segment():
    """A second layer, for an id made before the check: rendered straight from the template with such an id."""
    agent = {"id": "x/../../oracle-mode", "display_name": "d", "state": "idle", "oracle_mode": "observe",
             "stats": {"messages": 0, "skills_executed": 0, "security_blocks": 0, "oracle_blocks": 0}}
    html = templates.get_template("partials/agents.html").render(agents=[agent], personalities=[])
    assert 'hx-post="/dashboard/actions/stop/x%2F..%2F..%2Foracle-mode"' in html
    assert "/dashboard/actions/stop/x/" not in html
