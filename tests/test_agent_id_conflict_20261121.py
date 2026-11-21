"""A chosen agent id that is another org's answers 404, not 409 (batch 9's LOW, mgr:73-74; Vera's review of 0dd8de6,
2026-11-21: "answer 404 when the id isn't in the caller's org").

On 0dd8de6, org B's key spawning with org A's agent id got 409 "agent id 'x' already exists", which confirmed that some
org had an agent by that id. Now the manager raises KeyError for it and the route answers 404 with the body every route
gives an id the caller can't see. Its own org's taken id still answers 409. While building this, a second difference
turned up in the same answer: GET of an id that exists nowhere returned the detail wrapped in extra quotes (str() of a
KeyError), and GET of another org's id did not; both bodies are now the same.

Both directions are tested: B against A's id and A against B's.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from kintsugi.agents.manager import AgentManager, get_agent_manager
from kintsugi.main import app
from tests.conftest import mint


def new_org() -> str:
    return f"org-{uuid.uuid4().hex[:10]}"


@pytest.fixture
async def call():
    spawned: list[str] = []

    async def _call(method: str, path: str, headers: dict, **kw) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            r = await c.request(method, path, **kw)
        if method == "POST" and path == "/api/v1/agents" and r.status_code == 201:
            spawned.append(r.json()["id"])
        return r

    yield _call
    for agent in spawned:
        get_agent_manager().remove(agent)


async def _spawn(call, key: dict, agent_id: str) -> httpx.Response:
    return await call("POST", "/api/v1/agents", key, json={"personality": "default", "agent_id": agent_id})


@pytest.mark.parametrize("direction", ["b-against-a", "a-against-b"])
async def test_another_orgs_agent_id_reads_as_unknown_on_spawn_and_its_own_reads_as_taken(call, direction):
    owner, other = mint("member", new_org()), mint("member", new_org())
    if direction == "a-against-b":
        owner, other = other, owner
    taken = f"agent-{uuid.uuid4().hex[:8]}"
    nowhere = f"agent-{uuid.uuid4().hex[:8]}"
    assert (await _spawn(call, owner, taken)).status_code == 201

    r = await _spawn(call, other, taken)
    assert r.status_code == 404, r.text
    assert "already exists" not in r.text
    unknown = {"detail": f"unknown agent {taken!r}"}
    assert r.json() == unknown
    # The same body as a GET of that id, and the same shape as a GET of an id that exists nowhere
    assert (await call("GET", f"/api/v1/agents/{taken}", other)).json() == unknown
    r = await call("GET", f"/api/v1/agents/{nowhere}", other)
    assert (r.status_code, r.json()) == (404, {"detail": f"unknown agent {nowhere!r}"})

    agent = get_agent_manager().get(taken)                 # the owner's agent is untouched
    assert agent.state.value != "stopped"
    assert (await call("GET", f"/api/v1/agents/{taken}", owner)).status_code == 200

    r = await _spawn(call, owner, taken)                   # its own org's taken id is a conflict, as before
    assert r.status_code == 409 and "already exists" in r.text


async def test_another_orgs_stopped_agent_id_reads_as_unknown_too(call):
    owner, other = mint("member", new_org()), mint("member", new_org())
    taken = f"agent-{uuid.uuid4().hex[:8]}"
    assert (await _spawn(call, owner, taken)).status_code == 201
    assert (await call("DELETE", f"/api/v1/agents/{taken}", owner)).status_code == 200
    r = await _spawn(call, other, taken)
    assert (r.status_code, r.json()) == (404, {"detail": f"unknown agent {taken!r}"})
    assert (await _spawn(call, owner, taken)).status_code == 409


def test_the_manager_says_unknown_for_another_orgs_id_and_taken_for_its_own():
    manager = AgentManager()
    manager.spawn(org_id="org-a", agent_id="shared-id")
    with pytest.raises(KeyError) as unknown:
        manager.spawn(org_id="org-b", agent_id="shared-id")
    assert unknown.value.args == ("unknown agent 'shared-id'",)
    with pytest.raises(ValueError):
        manager.spawn(org_id="org-a", agent_id="shared-id")
    assert manager.get("shared-id").org_id == "org-a" and len(manager.list()) == 1
