"""Server-sent events stream of framework activity for the dashboard."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from kintsugi.agents.events import get_event_bus, visible_to
from kintsugi.api.auth import Principal, require_admin
from kintsugi.org_scope import reader_scope

# Admin-only (step 3), and per org: each event carries the org of its agent or session, and an admin key sees only its
# own org's. Only the operator key (KINTSUGI_OPERATOR_KEYS) sees every org's, and the events that belong to no org
# (batch 8's verifier, O8: an admin of one org read another org's oracle.verdict events here).
router = APIRouter(prefix="/api/v1/events", tags=["events"], dependencies=[Depends(require_admin)])


@router.get("/recent")
async def recent_events(limit: int = 100, type_prefix: str | None = None,
                        principal: Principal = Depends(require_admin)) -> dict:
    bus = get_event_bus()
    events = bus.recent(limit=limit, type_prefix=type_prefix, org_id=principal.console_scope)
    return {"events": [e.to_dict() for e in events]}


@router.get("/stream")
async def stream_events(request: Request, principal: Principal = Depends(require_admin)) -> StreamingResponse:
    """SSE stream: one `data:` frame per framework event the key may see, 15s heartbeats."""
    bus = get_event_bus()
    scope = reader_scope(principal.console_scope)      # a bad scope fails here, before the stream opens

    async def generate():
        subscription = bus.subscribe()
        try:
            while True:
                if await request.is_disconnected():
                    return
                try:
                    event = await asyncio.wait_for(subscription.__anext__(), timeout=15.0)
                    if not visible_to(event, scope):
                        continue
                    yield f"data: {json.dumps(event.to_dict())}\n\n"
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                except StopAsyncIteration:
                    return
        finally:
            await subscription.aclose()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
