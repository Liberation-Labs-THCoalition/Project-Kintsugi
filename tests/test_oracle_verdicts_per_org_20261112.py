"""Oracle verdicts are per org (O8; Vera's L5 on the October org-scoping branch, carried to main 2026-11-12).

On c69386c ``GET /api/v1/oracle/verdicts`` sat behind the principal check only, and returned every org's verdicts: any
org's member key read every other org's agent ids, session ids and skills. Each verdict now records the org of the agent
whose turn it reviewed, and the route and ``OracleLoopMonitor.recent_verdicts`` return only the caller's org's. These go
through the real HTTP app with two orgs' keys, both directions, and pin the monitor's filter on its own.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from kintsugi.main import app
from kintsugi.oracle.hooks import AgentTurn
from kintsugi.oracle.monitor import OracleLoopMonitor
from kintsugi.org_scope import ALL_ORGS
from tests.conftest import mint


def new_org() -> str:
    return f"org-{uuid.uuid4().hex[:10]}"


@pytest.fixture
async def call():
    """One request through the real app; every agent a test spawns is stopped afterwards (the manager is shared)."""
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


async def _agent_with_a_verdict(call, headers: dict) -> str:
    """Spawn an agent with this key and send it one message, so the Oracle records one verdict for it."""
    r = await call("POST", "/api/v1/agents", headers, json={"personality": "default"})
    assert r.status_code == 201, r.text
    agent = r.json()["id"]
    r = await call("POST", f"/api/v1/agents/{agent}/messages", headers, json={"message": "hello"})
    assert r.status_code == 200, r.text
    return agent


async def _verdict_agents(call, headers: dict) -> set[str]:
    r = await call("GET", "/api/v1/oracle/verdicts?limit=200", headers)
    assert r.status_code == 200, r.text
    return {v["agent_id"] for v in r.json()["verdicts"]}


async def test_a_member_key_reads_only_its_own_orgs_verdicts_both_directions(call):
    org_a, org_b = new_org(), new_org()
    member_a, member_b = mint("member", org_a), mint("member", org_b)
    agent_a = await _agent_with_a_verdict(call, member_a)
    agent_b = await _agent_with_a_verdict(call, member_b)

    seen_by_a = await _verdict_agents(call, member_a)
    seen_by_b = await _verdict_agents(call, member_b)
    assert agent_a in seen_by_a and agent_b not in seen_by_a
    assert agent_b in seen_by_b and agent_a not in seen_by_b
    # Nothing from any other org either: every verdict a key reads is its own org's
    for headers, org in ((member_a, org_a), (member_b, org_b)):
        r = await call("GET", "/api/v1/oracle/verdicts?limit=200", headers)
        assert {v["org_id"] for v in r.json()["verdicts"]} == {org}


async def test_an_admin_key_of_another_org_reads_none_of_them_either(call):
    org_a, org_b = new_org(), new_org()
    agent_a = await _agent_with_a_verdict(call, mint("member", org_a))
    agent_b = await _agent_with_a_verdict(call, mint("member", org_b))
    assert agent_a not in await _verdict_agents(call, mint("admin", org_b))
    assert agent_b not in await _verdict_agents(call, mint("admin", org_a))


async def test_orgs_differing_by_case_or_prefix_are_different_orgs(call):
    base = new_org()
    names = [base, base + "b", base.upper(), base[:-1]]
    agents = {name: await _agent_with_a_verdict(call, mint("member", name)) for name in names}
    for name in names:
        seen = await _verdict_agents(call, mint("member", name))
        assert [n for n in names if agents[n] in seen] == [name], name


def _turn(agent: str, org: object = "missing") -> AgentTurn:
    metadata = {"personality": "default"}
    if org != "missing":
        metadata["org_id"] = org
    return AgentTurn(agent_id=agent, session_id=None, user_input="hi", response="hello", metadata=metadata)


async def test_the_monitor_filters_by_org_before_the_limit():
    monitor = OracleLoopMonitor(mode="observe")
    await monitor.review(_turn("a-1", "org-a"))
    for i in range(5):                                   # org B's later burst
        await monitor.review(_turn(f"b-{i}", "org-b"))
    assert [v["agent_id"] for v in monitor.recent_verdicts(limit=1, org_id="org-a")] == ["a-1"]
    assert [v["agent_id"] for v in monitor.recent_verdicts(limit=2, org_id="org-b")] == ["b-3", "b-4"]
    assert monitor.recent_verdicts(limit=50, org_id="org-c") == []
    # Each record carries its turn's org
    assert {v["org_id"] for v in monitor.recent_verdicts(limit=50, org_id=ALL_ORGS)} == {"org-a", "org-b"}


async def test_a_verdict_with_no_org_is_shown_to_no_org():
    monitor = OracleLoopMonitor(mode="observe")
    await monitor.review(_turn("no-org"))                # no org in the turn's metadata
    await monitor.review(_turn("none-org", None))
    await monitor.review(_turn("blank-org", ""))
    for org in ("default", "", "None", "org-a"):
        assert monitor.recent_verdicts(limit=50, org_id=org) == [], org
    assert [v["org_id"] for v in monitor.recent_verdicts(limit=50, org_id=ALL_ORGS)] == [None, None, None]


async def test_a_blank_org_reads_nothing_even_a_record_stored_with_a_blank_org():
    """review() never stores a blank org, so this pins the reader's own guard: a record written some other way with
    org_id "" is still not served to a caller whose org is blank."""
    monitor = OracleLoopMonitor(mode="observe")
    await monitor.review(_turn("a-1", "org-a"))
    monitor._verdicts.append({"agent_id": "stored-blank", "org_id": ""})
    assert monitor.recent_verdicts(limit=50, org_id="") == []
    assert [v["agent_id"] for v in monitor.recent_verdicts(limit=50, org_id="org-a")] == ["a-1"]
