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
    """One listener. A drop (full queue) or `unsubscribe` ends the stream at
    once; `EventBus.close` lets what was already published drain first."""

    def __init__(self, bus: EventBus, loop: asyncio.AbstractEventLoop, queue_size: int) -> None:
        self._bus = bus
        self._loop = loop
        self._queue: asyncio.Queue[CoreEvent] = asyncio.Queue(maxsize=queue_size)
        self._wake = asyncio.Event()
        self._dropped = False
        self._finished = False

    @property
    def closed(self) -> bool:
        """True once the stream has ended: dropped, unsubscribed, or closed and drained."""
        return self._dropped or (self._finished and self._queue.empty())

    def unsubscribe(self) -> None:
        self._bus.remove(self)
        self._dropped = True
        self._wake_from_any_thread()

    def _wake_from_any_thread(self) -> None:
        with contextlib.suppress(RuntimeError):  # loop already closed: nobody is waiting
            self._loop.call_soon_threadsafe(self._wake.set)

    def _post(self, event: CoreEvent) -> None:
        """Runs on the subscriber's loop."""
        if self._dropped:
            return
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self._bus.remove(self)
            self._dropped = True
        self._wake.set()

    def _finish(self) -> None:
        """Runs on the subscriber's loop, after every `_post` scheduled before it."""
        self._finished = True
        self._wake.set()

    def _enqueue_from_any_thread(self, event: CoreEvent) -> bool:
        try:
            self._loop.call_soon_threadsafe(self._post, event)
        except RuntimeError:  # loop closed
            return False
        return True

    def _finish_from_any_thread(self) -> None:
        try:
            self._loop.call_soon_threadsafe(self._finish)
        except RuntimeError:  # loop closed: nobody is waiting
            self._finished = True

    async def get(self, timeout: float) -> CoreEvent | None:
        """Next event, or None on timeout or when the stream has ended."""
        deadline = self._loop.time() + timeout
        while True:
            if self._dropped:
                return None
            if not self._queue.empty():
                return self._queue.get_nowait()
            if self._finished:
                return None
            remaining = deadline - self._loop.time()
            if remaining <= 0:
                return None
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), remaining)


class EventBus:
    def __init__(self, queue_size: int = 64) -> None:
        self._queue_size = queue_size
        self._lock = threading.Lock()
        self._subs: list[Subscription] = []
        self._closed = False

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> Subscription:
        sub = Subscription(self, loop, self._queue_size)
        with self._lock:
            if self._closed:
                sub._finished = True  # pyright: ignore[reportPrivateUsage]
            else:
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
        """End all subscriptions after they have delivered what was published."""
        with self._lock:
            self._closed = True
            subs, self._subs = self._subs, []
        for sub in subs:
            sub._finish_from_any_thread()  # pyright: ignore[reportPrivateUsage]
