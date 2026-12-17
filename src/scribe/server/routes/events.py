"""The stream of events that tell the open window something changed.

Server-sent events over the same authenticated HTTP as every other request (the middleware covers
this route). Events only say what changed; the UI reads the data again. See `scribe.events`.
"""

import asyncio
from collections.abc import AsyncGenerator
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from scribe.events.bus import EventBus
from scribe.events.models import CoreEvent, EventEnvelope
from scribe.server.errors import ERROR_RESPONSES, require_services
from scribe.server.services import Services

router = APIRouter(responses=ERROR_RESPONSES)

Running = Annotated[Services, Depends(require_services)]

HEARTBEAT_S = 15.0
"""Idle time after which a comment line is sent, so the UI can tell a dead connection from a quiet
one. Module level so tests can shorten it."""

_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

_EVENTS_RESPONSE: dict[int | str, dict[str, Any]] = {
    200: {
        "description": (
            "A stream of server-sent events. Each has `event: <type>` and a `data:` line holding "
            "the JSON payload, an EventEnvelope. A line starting with `:` is a heartbeat."
        ),
        "model": EventEnvelope,
        "content": {
            "text/event-stream": {"schema": {"$ref": "#/components/schemas/EventEnvelope"}}
        },
    }
}


def _frame(event: CoreEvent) -> str:
    return f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"


async def _stream(bus: EventBus) -> AsyncGenerator[str]:
    sub = bus.subscribe(asyncio.get_running_loop())
    try:
        while True:
            event = await sub.get(HEARTBEAT_S)
            if event is not None:
                yield _frame(event)
            elif sub.closed:
                return
            else:
                yield ": heartbeat\n\n"
    finally:
        # A client that goes away and a core that shuts down both end up here.
        sub.unsubscribe()


@router.get("/events", operation_id="events", responses=_EVENTS_RESPONSE)
async def events(services: Running) -> StreamingResponse:
    return StreamingResponse(
        _stream(services.events), media_type="text/event-stream", headers=_HEADERS
    )
