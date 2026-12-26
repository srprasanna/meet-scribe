"""GET /events: authentication, framing, heartbeat, and no leaked listeners."""

import asyncio
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scribe.events.bus import EventBus
from scribe.events.models import JobChanged, UpdateChanged
from scribe.jobs.records import JobStatus
from scribe.server import app as app_module
from scribe.server.app import create_app
from scribe.server.routes import events as events_route
from tests.server.conftest import ClientWith

WAIT_S = 5.0


def subscribers(bus: EventBus) -> int:
    return len(bus._subs)  # pyright: ignore[reportPrivateUsage]


def after_subscribed(bus: EventBus, then: list[JobChanged | UpdateChanged]) -> threading.Thread:
    """Publishes `then` and closes the bus once a stream has subscribed (the test client cannot
    read a stream that never ends, so the stream is ended from outside)."""

    def run() -> None:
        deadline = time.monotonic() + WAIT_S
        while subscribers(bus) == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        for event in then:
            bus.publish(event)
        bus.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_events_requires_token(client_with: ClientWith, tmp_path: Path) -> None:
    _, services = client_with(tmp_path)
    anonymous = TestClient(create_app("test-token", services))
    services.events.publish(UpdateChanged())
    response = anonymous.get("/events")
    assert response.status_code == 401
    assert "event:" not in response.text
    assert subscribers(services.events) == 0


def test_events_streams_published_events_then_ends_on_close(
    client_with: ClientWith, tmp_path: Path
) -> None:
    client, services = client_with(tmp_path)
    thread = after_subscribed(
        services.events, [JobChanged(job_id=7, kind="fake", status=JobStatus.FAILED)]
    )
    with client.stream("GET", "/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        text = "".join(response.iter_text())
    thread.join(WAIT_S)
    assert "event: job.changed\n" in text
    assert 'data: {"type":"job.changed","job_id":7,"kind":"fake","status":"failed"}\n\n' in text
    assert "error" not in text
    assert subscribers(services.events) == 0


def test_heartbeat_is_sent_when_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events_route, "HEARTBEAT_S", 0.01)

    async def scenario() -> None:
        # Read the stream itself: through the client it has to be ended after some fixed time, and
        # on a busy computer that can be before the client has connected.
        stream = events_route._stream(EventBus())  # pyright: ignore[reportPrivateUsage]
        assert await asyncio.wait_for(anext(stream), WAIT_S) == ": heartbeat\n\n"
        await stream.aclose()

    asyncio.run(scenario())


def test_disconnect_unsubscribes() -> None:
    bus = EventBus()

    async def scenario() -> None:
        stream = events_route._stream(bus)  # pyright: ignore[reportPrivateUsage]
        first = asyncio.ensure_future(anext(stream))
        while subscribers(bus) == 0:
            await asyncio.sleep(0.005)
        bus.publish(UpdateChanged())
        assert "event: update.changed" in await first
        assert subscribers(bus) == 1
        await stream.aclose()  # what the server does when the client goes away
        assert subscribers(bus) == 0

    asyncio.run(scenario())


def test_cancelled_stream_unsubscribes() -> None:
    bus = EventBus()

    async def scenario() -> None:
        stream = events_route._stream(bus)  # pyright: ignore[reportPrivateUsage]
        pending = asyncio.ensure_future(anext(stream))
        while subscribers(bus) == 0:
            await asyncio.sleep(0.005)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await stream.aclose()
        assert subscribers(bus) == 0

    asyncio.run(scenario())


def test_shutdown_ends_stream(client_with: ClientWith, tmp_path: Path) -> None:
    client, services = client_with(tmp_path)
    finished = threading.Event()

    def read() -> None:
        with client.stream("GET", "/events") as response:
            for _ in response.iter_text():
                pass
        finished.set()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + WAIT_S
    while subscribers(services.events) == 0 and time.monotonic() < deadline:
        time.sleep(0.005)
    assert subscribers(services.events) == 1
    services.events.close()
    assert finished.wait(2)
    assert subscribers(services.events) == 0


def test_openapi_documents_every_event(client_with: ClientWith, tmp_path: Path) -> None:
    client, _ = client_with(tmp_path)
    spec = client.get("/openapi.json").json()
    for name in (
        "EventEnvelope",
        "JobChanged",
        "SettingsChanged",
        "UpdateChanged",
        "NoticesChanged",
    ):
        assert name in spec["components"]["schemas"]
    ok = spec["paths"]["/events"]["get"]["responses"]["200"]
    assert "text/event-stream" in ok["content"]
    assert ok["content"]["text/event-stream"]["schema"] == {
        "$ref": "#/components/schemas/EventEnvelope"
    }


def test_app_module_has_no_other_stream() -> None:
    assert (
        app_module.create_app("t").openapi()["paths"]["/events"]["get"]["operationId"] == "events"
    )
