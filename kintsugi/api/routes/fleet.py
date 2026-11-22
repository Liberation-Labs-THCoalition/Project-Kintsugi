"""Agent fleet endpoints — spawn, inspect, and stop agent instances."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from kintsugi.agents.manager import AGENT_ID_PATTERN, get_agent_manager
from kintsugi.api.auth import Principal, require_admin, require_principal, resolve_org
from kintsugi.agents.personality import get_personality_registry

router = APIRouter(prefix="/api/v1/agents", tags=["agents"])


class SpawnRequest(BaseModel):
    personality: str = "default"
    org_id: str | None = None  # the key decides the org; a different value here is refused
    agent_id: str | None = Field(default=None, pattern=f"^{AGENT_ID_PATTERN}$")  # manager.check_agent_id


class MessageRequest(BaseModel):
    message: str = Field(min_length=1)
    user_id: str = "api"  # recorded as claimed_user only: the acting user is the authenticated key, never this
    context: dict[str, Any] = {}


def own_agent(agent_id: str, principal: Principal):
    """The agent, if it belongs to the caller's org. Another org's agent reads as not found, so ids don't leak: the
    same 404 body as an id that exists nowhere (str() of a KeyError wraps its message in quotes, which told them
    apart until 2026-11-21)."""
    try:
        agent = get_agent_manager().get(agent_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown agent {agent_id!r}")
    if agent.org_id != principal.org_id:
        raise HTTPException(status_code=404, detail=f"unknown agent {agent_id!r}")
    return agent


@router.get("")
async def list_agents(include_stopped: bool = False, principal: Principal = Depends(require_principal)) -> dict:
    manager = get_agent_manager()
    return {"agents": [a.describe() for a in manager.list(include_stopped=include_stopped)
                       if a.org_id == principal.org_id]}


@router.post("", status_code=201)
async def spawn_agent(body: SpawnRequest, principal: Principal = Depends(require_principal)) -> dict:
    manager = get_agent_manager()
    org_id = resolve_org(principal, body.org_id)
    try:
        agent = manager.spawn(
            personality=body.personality, org_id=org_id, agent_id=body.agent_id
        )
    except KeyError as exc:
        # An unknown personality, or a chosen id that's another org's agent: that one reads as unknown, with the
        # body own_agent gives, never as a 409 "already exists" (the manager raises KeyError for it).
        raise HTTPException(status_code=404, detail=exc.args[0] if exc.args else str(exc))
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return agent.describe()


@router.get("/personalities")
async def list_personalities() -> dict:
    registry = get_personality_registry()
    return {"personalities": [p.to_dict() for p in registry.list()]}


@router.post("/personalities/reload", dependencies=[Depends(require_admin)])
async def reload_personalities() -> dict:
    registry = get_personality_registry()
    return {"loaded": registry.reload()}


@router.get("/{agent_id}")
async def get_agent(agent_id: str, principal: Principal = Depends(require_principal)) -> dict:
    agent = own_agent(agent_id, principal)
    detail = agent.describe()
    detail["personality_config"] = agent.personality.to_dict()
    return detail


@router.post("/{agent_id}/messages")
async def message_agent(agent_id: str, body: MessageRequest,
                        principal: Principal = Depends(require_principal)) -> dict:
    """One-shot message to an agent outside any session."""
    agent = own_agent(agent_id, principal)
    try:
        # The acting user is the key: since chips grant on user_id (a need's author can change it), a body value
        # would let one member of an org act as another (Vera's review of 6c87887, 2026-10-18).
        result = await agent.handle_message(
            body.message, user_id=f"key:{principal.key_id}", context=body.context, claimed_user=body.user_id
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return result.to_dict()


@router.delete("/{agent_id}")
async def stop_agent(agent_id: str, principal: Principal = Depends(require_principal)) -> dict:
    own_agent(agent_id, principal)
    try:
        agent = get_agent_manager().stop(agent_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return agent.describe()
