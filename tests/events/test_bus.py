import asyncio
import threading

from scribe.events.bus import EventBus
from scribe.events.models import CoreEvent, JobChanged, NoticesChanged
from scribe.jobs.records import JobStatus


def _job(i: int) -> JobChanged:
    return JobChanged(job_id=i, kind="k", status=JobStatus.RUNNING)


def test_publish_from_thread_reaches_subscriber() -> None:
    async def run() -> CoreEvent | None:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        t = threading.Thread(target=bus.publish, args=(_job(7),))
        t.start()
        t.join()
        return await sub.get(timeout=2)

    assert asyncio.run(run()) == _job(7)


def test_get_times_out_with_none() -> None:
    async def run() -> CoreEvent | None:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        return await sub.get(timeout=0.01)

    assert asyncio.run(run()) is None


def test_slow_subscriber_is_dropped_and_others_unaffected() -> None:
    async def run() -> tuple[bool, bool, list[int]]:
        bus = EventBus(queue_size=64)
        loop = asyncio.get_running_loop()
        slow = bus.subscribe(loop)
        fast = bus.subscribe(loop)
        got: list[int] = []
        for i in range(65):
            bus.publish(_job(i))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            ev = await fast.get(timeout=1)
            assert isinstance(ev, JobChanged)
            got.append(ev.job_id)
        return slow.closed, fast.closed, got

    slow_closed, fast_closed, got = asyncio.run(run())
    assert slow_closed
    assert not fast_closed
    assert got == list(range(65))


def test_close_ends_get_with_none_and_closed_true() -> None:
    async def run() -> tuple[CoreEvent | None, bool]:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        waiter = asyncio.create_task(sub.get(timeout=30))
        await asyncio.sleep(0)
        bus.close()
        return await asyncio.wait_for(waiter, 2), sub.closed

    assert asyncio.run(run()) == (None, True)


def test_unsubscribe_removes_it() -> None:
    async def run() -> tuple[int, bool]:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        sub.unsubscribe()
        bus.publish(NoticesChanged())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return sub._queue.qsize(), sub.closed  # pyright: ignore[reportPrivateUsage]

    assert asyncio.run(run()) == (0, True)


def test_publish_to_closed_loop_never_raises() -> None:
    loop = asyncio.new_event_loop()
    bus = EventBus()
    bus.subscribe(loop)
    loop.close()
    bus.publish(NoticesChanged())


def test_close_drains_published_events_then_ends() -> None:
    async def run() -> tuple[list[CoreEvent | None], bool]:
        bus = EventBus()
        sub = bus.subscribe(asyncio.get_running_loop())
        for i in range(3):
            bus.publish(_job(i))
        bus.close()
        out = [await sub.get(timeout=1) for _ in range(4)]
        return out, sub.closed

    out, closed = asyncio.run(run())
    assert out == [_job(0), _job(1), _job(2), None]
    assert closed


def test_subscribe_after_close_is_already_closed() -> None:
    async def run() -> tuple[CoreEvent | None, bool]:
        bus = EventBus()
        bus.close()
        sub = bus.subscribe(asyncio.get_running_loop())
        return await asyncio.wait_for(sub.get(timeout=30), 2), sub.closed

    assert asyncio.run(run()) == (None, True)
