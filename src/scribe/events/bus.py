"""In-process event bus with bounded per-subscriber queues.

`publish` may be called from any thread and never blocks or raises. Each
subscriber is bound to an asyncio loop; a subscriber whose queue is full is
dropped (its client reconnects and refetches).
"""

import asyncio
import contextlib
import threading

from scribe.events.models import CoreEvent


class Subscription:
    def __init__(self, bus: EventBus, loop: asyncio.AbstractEventLoop, queue_size: int) -> None:
        self._bus = bus
        self._loop = loop
        self._queue: asyncio.Queue[CoreEvent] = asyncio.Queue(maxsize=queue_size)
        self._closed_event = asyncio.Event()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def unsubscribe(self) -> None:
        self._bus.remove(self)
        self._mark_closed()

    def _mark_closed(self) -> None:
        self._closed = True
        with contextlib.suppress(RuntimeError):  # loop already closed: nobody is waiting
            self._loop.call_soon_threadsafe(self._closed_event.set)

    def _post(self, event: CoreEvent) -> None:
        """Runs on the subscriber's loop."""
        if self._closed:
            return
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self._bus.remove(self)
            self._closed = True
            self._closed_event.set()

    def _enqueue_from_any_thread(self, event: CoreEvent) -> bool:
        try:
            self._loop.call_soon_threadsafe(self._post, event)
        except RuntimeError:  # loop closed
            return False
        return True

    async def get(self, timeout: float) -> CoreEvent | None:
        """Next event, or None on timeout or once the subscription is closed."""
        if self._closed:
            return None
        getter = asyncio.ensure_future(self._queue.get())
        closer = asyncio.ensure_future(self._closed_event.wait())
        try:
            await asyncio.wait(
                {getter, closer}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if self._closed:
                return None
            if getter.done():
                return getter.result()
            return None
        finally:
            getter.cancel()
            closer.cancel()


class EventBus:
    def __init__(self, queue_size: int = 64) -> None:
        self._queue_size = queue_size
        self._lock = threading.Lock()
        self._subs: list[Subscription] = []

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> Subscription:
        sub = Subscription(self, loop, self._queue_size)
        with self._lock:
            self._subs.append(sub)
        return sub

    def remove(self, sub: Subscription) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    def publish(self, event: CoreEvent) -> None:
        with self._lock:
            subs = list(self._subs)
        for sub in subs:
            if not sub._enqueue_from_any_thread(event):  # pyright: ignore[reportPrivateUsage]
                self.remove(sub)

    def close(self) -> None:
        with self._lock:
            subs, self._subs = self._subs, []
        for sub in subs:
            sub._mark_closed()  # pyright: ignore[reportPrivateUsage]
