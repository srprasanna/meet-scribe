"""The calendar end to end through the app's own wiring (Task 34, tasks.md 9.2, 7.7, 2.4).

Everything is the real core, built by `build_services` with `wire_calendar=True`, except what
would leave the computer or need a desktop: the vendor (a fake one, over a mock HTTP transport),
the sign-in loopback listener, the browser, the notification sender, the wake and network
watchers, the clock, and the wait between reminder plans. No test opens a connection beyond
this computer (`tests.server.test_no_network`'s guard).
"""

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient

from scribe.core.account_locks import ACCOUNT_LOCKS
from scribe.jobs.kinds.calendar_sync import KIND_ID as CALENDAR_SYNC
from scribe.jobs.records import JobStatus
from scribe.secrets.account_secrets import secret_names
from scribe.server import run
from scribe.server.app import create_app
from scribe.server.services import DATA_DIR_ENV, Services, build_services, delete_all, restore
from scribe.storage.calendar import CalendarStore
from scribe.storage.wipe import DeleteRefused
from tests.core.test_calendar_accounts_signin import FakeListener
from tests.fakes.calendar_vendor import FAKE_JOIN_URL, fake_calendar_declaration
from tests.fakes.credentials import FakeBackend
from tests.fakes.notifier import FakeNotifier
from tests.fakes.openers import FakeUrlOpener
from tests.fakes.watchers import FakeNetworkWatcher, FakePowerWatcher
from tests.server.conftest import TOKEN, ClientWith
from tests.server.test_no_network import _guard  # pyright: ignore[reportPrivateUsage]

FAKE = "fake-calendar"
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
STANDUP_START = NOW + 30 * MINUTE
TITLE = "SECRET-title-Standup"
UID = "SECRET-uid-standup"
WAIT_S = 5.0
THREADS = ("scribe-reminders", "scribe-clock-gap", "scribe-system-events-start")


class Clock:
    """The app's clock: it moves only when the test moves it."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Waits:
    """The reminder thread's wait: it ignores the timeout and ends only on a poke or a stop, so
    a reminder appears only when something pokes the scheduler. Counts finished plans."""

    def __init__(self) -> None:
        self.calls = 0
        self._cond = threading.Condition()

    def __call__(self, timeout: float, event: threading.Event) -> bool:
        with self._cond:
            self.calls += 1
            self._cond.notify_all()
        return event.wait(30)

    def reach(self, calls: int) -> None:
        with self._cond:
            assert self._cond.wait_for(lambda: self.calls >= calls, WAIT_S), self.calls


def meeting(key: str, start: datetime, title: str, *, join: bool = True) -> dict[str, Any]:
    event: dict[str, Any] = {
        "key": key,
        "start": start.isoformat(),
        "end": (start + 30 * MINUTE).isoformat(),
        "title": title,
        "ical_uid": key,
        "series_key": key,
        "organiser_address": "SECRET-organiser@example.com",
    }
    if join:
        event["join_url"] = FAKE_JOIN_URL
    return event


class Vendor:
    """A fake vendor whose every account's primary calendar holds `meetings` (so two accounts
    supply the same meetings). Who an account is comes from its code and then its token."""

    def __init__(self) -> None:
        self.meetings: list[dict[str, Any]] = [meeting(UID, STANDUP_START, TITLE)]
        self.requests: list[str] = []
        self.block: threading.Event | None = None
        self.entered = threading.Event()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        self.requests.append(path)
        if path == "/token":
            form = parse_qs(request.content.decode())
            who = (form.get("code") or form.get("refresh_token") or ["?"])[0].split("-")[-1]
            body = {
                "access_token": f"SECRET-access-{who}",
                "refresh_token": f"SECRET-refresh-{who}",
                "expires_in": 3600,
            }
            return httpx2.Response(200, json=body)
        who = request.headers.get("authorization", "").rsplit("-", 1)[-1]
        if path == "/me":
            return httpx2.Response(200, json={"address": f"{who}@example.com", "name": who})
        if path == "/calendars":
            calendars = [{"id": f"primary-{who}", "name": "Calendar", "primary": True}]
            return httpx2.Response(200, json={"value": calendars})
        if path.endswith("/events"):
            self.entered.set()
            if self.block is not None:
                self.block.wait(WAIT_S)
            items = [{**m, "id": f"{who}-{m['key']}"} for m in self.meetings]
            return httpx2.Response(200, json={"items": items, "position": None})
        return httpx2.Response(404, json={"error": "not_found"})


class World:
    def __init__(self, client: TestClient, services: Services, root: Path) -> None:
        self.client = client
        self.services = services
        self.root = root

    @property
    def sender(self) -> FakeNotifier:
        return cast(FakeNotifier, self.services.sender)

    @property
    def opener(self) -> FakeUrlOpener:
        return cast(FakeUrlOpener, self.services.url_opener)

    @property
    def backend(self) -> FakeBackend:
        return self.services.vault._backend  # pyright: ignore

    @property
    def store(self) -> CalendarStore:
        return CalendarStore(self.services.db)

    def connect(self, who: str) -> str:
        """Sign in through the routes; the fake loopback listener delivers the code."""
        started = self.client.post(
            "/calendar/sign-ins",
            json={"vendor_id": FAKE, "values": {"client_id": "app"}, "use_own_registration": True},
        )
        assert started.status_code == 200, started.text
        session = started.json()
        state = parse_qs(urlsplit(session["url"]).query)["state"][0]
        assert LISTENERS[-1].callback(state, code=f"SECRET-code-{who}")
        deadline = time.monotonic() + WAIT_S
        while True:
            status = self.client.get(f"/calendar/sign-ins/{session['id']}").json()
            if status["state"] != "waiting" or time.monotonic() > deadline:
                break
            time.sleep(0.01)
        assert status["state"] == "done", status
        account_id = status["account_id"]
        calendars = self.client.get(f"/calendar/accounts/{account_id}/calendars")
        assert calendars.json()["calendars"][0]["watched"] is True  # the primary one
        return account_id

    def agenda(self) -> list[dict[str, Any]]:
        params = {"from": NOW.isoformat(), "to": (NOW + timedelta(days=14)).isoformat()}
        response = self.client.get("/calendar/agenda", params=params)
        assert response.status_code == 200, response.text
        return response.json()["items"]

    def sync(self) -> None:
        assert self.services.calendar_sync is not None
        report = self.services.calendar_sync.sync_all()
        assert report.accounts_failed == 0, report

    def sent_after(self, count: int) -> None:
        deadline = time.monotonic() + WAIT_S
        while len(self.sender.sent) <= count and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(self.sender.sent) > count, self.sender.sent

    def calendar_names(self) -> list[str]:
        """Vault entries (or index values) that name a calendar account."""
        items = self.backend.items.items()
        return [name for name, value in items if "calendar/" in name or "calendar/" in value]


LISTENERS: list[FakeListener] = []


def _listener(timeout_s: float) -> FakeListener:
    made = FakeListener(timeout_s)
    LISTENERS.append(made)
    return made


@pytest.fixture
def clock() -> Clock:
    return Clock(NOW)


@pytest.fixture
def vendor() -> Vendor:
    return Vendor()


@pytest.fixture
def waits() -> Waits:
    return Waits()


@pytest.fixture
def watchers() -> tuple[FakePowerWatcher, FakeNetworkWatcher]:
    return FakePowerWatcher(), FakeNetworkWatcher()


@pytest.fixture
def make_world(
    client_with: ClientWith,
    tmp_path: Path,
    clock: Clock,
    vendor: Vendor,
    waits: Waits,
    watchers: tuple[FakePowerWatcher, FakeNetworkWatcher],
) -> Iterator[Callable[..., World]]:
    worlds: list[World] = []

    def make(**overrides: Any) -> World:
        root = tmp_path / f"data{len(worlds)}"
        settings: dict[str, Any] = {
            "vendors": [fake_calendar_declaration()],
            "wire_calendar": True,
            "clock": clock,
            "calendar_http": lambda: httpx2.Client(transport=httpx2.MockTransport(vendor)),
            "listener_factory": _listener,
            "watchers": lambda: watchers,
            "reminder_wait": waits,
        }
        client, services = client_with(root, **{**settings, **overrides})
        world = World(client, services, root)
        worlds.append(world)
        return world

    yield make
    for world in worlds:
        world.services.stop_calendar()
        world.services.stop_startup()
        world.services.jobs.stop()
        world.services.close_calendar_http()
    LISTENERS.clear()


@pytest.fixture
def world(make_world: Callable[..., World]) -> World:
    return make_world()


def _assert_private_logs(caplog: pytest.LogCaptureFixture) -> None:
    secrets = ("SECRET-", "@example.com", FAKE_JOIN_URL)
    for record in caplog.records:
        if record.levelno >= logging.INFO:
            text = record.getMessage()
            assert not any(secret in text for secret in secrets), text


# --- The whole way through (9.2). ---


def test_two_accounts_one_meeting_one_reminder_join_record_wake_remove_delete_all(
    world: World,
    clock: Clock,
    vendor: Vendor,
    waits: Waits,
    watchers: tuple[FakePowerWatcher, FakeNetworkWatcher],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    services = world.services
    with _guard():
        # Two accounts, each supplying the same meeting: the agenda lists it once.
        alice = world.connect("alice")
        bob = world.connect("bob")
        world.sync()
        (standup,) = world.agenda()
        assert standup["title"] == TITLE
        assert sorted(standup["account_addresses"]) == ["alice@example.com", "bob@example.com"]

        # The reminder is shown at the lead time (2 minutes), once.
        assert services.reminders is not None
        clock.now = STANDUP_START - 2 * MINUTE - timedelta(seconds=1)
        assert services.reminders.run_once() == 0
        clock.now = STANDUP_START - 2 * MINUTE
        assert services.reminders.run_once() == 1
        assert services.reminders.run_once() == 0
        (reminder,) = world.sender.sent
        assert reminder.title == TITLE
        assert [a.id for a in reminder.actions] == ["record", "join-record", "snooze", "skip"]
        assert FAKE_JOIN_URL not in reminder.body

        # Join & record, through the notification's own handler: marked, and the link opens.
        world.sender.activate(reminder.id, "join-record")
        assert world.opener.urls[-1] == FAKE_JOIN_URL
        assert world.agenda()[0]["marked_for_recording"] is True

        # A meeting whose reminder time passes while the computer sleeps: "in progress" on wake.
        later = STANDUP_START + 10 * MINUTE
        vendor.meetings.append(meeting("SECRET-uid-review", later, "SECRET-title-Review"))
        world.sync()
        services.start_calendar()
        waits.reach(1)  # the plan at start: nothing is due
        assert len(world.sender.sent) == 1
        power, _ = watchers
        deadline = time.monotonic() + WAIT_S
        while power.starts == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        for job in services.job_store.list(CALENDAR_SYNC, JobStatus.PENDING):
            services.jobs.cancel(job.id)  # the syncs the connects asked for
        clock.now = later + 4 * MINUTE  # asleep through the lead time
        power.fire()
        world.sent_after(1)
        woken = world.sender.sent[-1]
        assert woken.title == "SECRET-title-Review"
        assert woken.body.startswith("In progress")
        assert "snooze" not in [a.id for a in woken.actions]
        # The wake also asked for a sync of every account.
        pending = services.job_store.list(CALENDAR_SYNC, JobStatus.PENDING)
        assert [job.payload for job in pending] == [{}]

        # Removing one account keeps the meeting the other one supplies.
        assert world.client.delete(f"/calendar/accounts/{alice}").status_code == 204
        items = world.agenda()
        assert len(items) == 2
        assert all(item["account_addresses"] == ["bob@example.com"] for item in items)
        assert all(world.services.vault.read(name) is None for name in secret_names(alice))
        assert world.services.vault.read(secret_names(bob)[1]) == "SECRET-refresh-bob"

        # Delete all: no account, meeting, rule or calendar vault name remains.
        rule = {"scope": "series", "key": UID, "action": "never"}
        assert world.client.post("/calendar/rules", json=rule).status_code == 201
        deleted = world.client.post("/data/delete", json={"confirm": True})
        assert deleted.json()["ok"] is True, deleted.text
        assert world.calendar_names() == []
        assert world.store.list_accounts() == []
        assert world.store.list_meetings(NOW - timedelta(days=30), NOW + timedelta(days=30)) == []
        assert world.store.list_rules() == []
        assert world.client.get("/calendar/accounts").json() == {"accounts": []}
        assert ACCOUNT_LOCKS.is_retired(bob)
    _assert_private_logs(caplog)


# --- A rule made from an agenda item (Task 38b): the server resolves the key. ---


def test_a_rule_made_from_a_synced_meeting_is_listed_labelled_shown_on_the_agenda_and_deleted(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with _guard():
        world.connect("alice")
        world.sync()
        (item,) = world.agenda()
        assert item["rule"] is None
        assert "series_key" not in item and "organiser_address" not in item

        created = world.client.post(
            f"/calendar/meetings/{item['id']}/rules", json={"scope": "series", "action": "never"}
        )
        assert created.status_code == 201, created.text
        rule = created.json()
        assert (rule["scope"], rule["key"], rule["action"]) == ("series", UID, "never")
        assert rule["label"] == TITLE

        listed = world.client.get("/calendar/rules").json()["rules"]
        assert listed == [rule]
        assert [i["rule"] for i in world.agenda()] == ["never"]

        organiser = world.client.post(
            f"/calendar/meetings/{item['id']}/rules",
            json={"scope": "organiser", "action": "always"},
        ).json()
        assert organiser["key"] == organiser["label"] == "secret-organiser@example.com"
        assert [i["rule"] for i in world.agenda()] == ["never"]  # the series rule comes first

        assert world.client.delete(f"/calendar/rules/{rule['id']}").status_code == 204
        assert [i["rule"] for i in world.agenda()] == ["always"]
        assert world.client.delete(f"/calendar/rules/{organiser['id']}").status_code == 204
        assert world.client.get("/calendar/rules").json() == {"rules": []}
        assert world.agenda()[0]["rule"] is None
    _assert_private_logs(caplog)


# --- Reminders move when the lead time changes (7.7). ---


def test_reminders_move_when_the_lead_time_changes(
    world: World, clock: Clock, waits: Waits
) -> None:
    world.connect("alice")
    world.sync()
    clock.now = STANDUP_START - 5 * MINUTE
    world.services.start_calendar()
    waits.reach(1)
    assert world.sender.sent == []  # 5 minutes before: the default lead is 2
    response = world.client.put("/settings/reminders", json={"lead_minutes": 5})
    assert response.status_code == 200, response.text
    world.sent_after(0)  # the change pokes the scheduler, which plans again at once
    assert world.sender.sent[0].title == TITLE


def test_a_sync_that_brings_a_due_meeting_pokes_the_scheduler(
    world: World, clock: Clock, vendor: Vendor, waits: Waits
) -> None:
    world.connect("alice")
    clock.now = STANDUP_START - MINUTE
    world.services.start_calendar()
    waits.reach(1)
    assert world.sender.sent == []
    world.sync()  # the agenda changed
    world.sent_after(0)


# --- Delete all and restore (2.4). ---


def test_delete_all_waits_for_a_running_sync_then_leaves_nothing(
    world: World, vendor: Vendor
) -> None:
    world.connect("alice")
    vendor.block = threading.Event()
    vendor.entered.clear()
    services = world.services
    services.jobs.start()
    assert services.sync_trigger is not None
    services.sync_trigger.request(None)
    assert vendor.entered.wait(WAIT_S)  # a sync is reading the calendar
    results: list[object] = []
    deleting = threading.Thread(target=lambda: results.append(delete_all(services)))
    deleting.start()
    deleting.join(0.3)
    assert deleting.is_alive()  # waiting for the sync to stop
    vendor.block.set()
    deleting.join(WAIT_S)
    assert not deleting.is_alive()
    (result,) = results
    assert getattr(result, "ok", False) is True
    assert world.calendar_names() == []
    assert world.store.list_accounts() == []
    assert world.store.list_meetings(NOW - timedelta(days=30), NOW + timedelta(days=30)) == []


def test_a_sync_that_does_not_stop_in_time_refuses_delete_all_with_nothing_deleted(
    world: World, vendor: Vendor
) -> None:
    alice = world.connect("alice")
    vendor.block = threading.Event()
    services = world.services
    services.jobs._pause_timeout_s = 0.2  # pyright: ignore[reportPrivateUsage]
    services.jobs.start()
    assert services.sync_trigger is not None
    services.sync_trigger.request(None)
    assert vendor.entered.wait(WAIT_S)
    try:
        with pytest.raises(DeleteRefused):
            delete_all(services)
    finally:
        vendor.block.set()
    assert [a.id for a in world.store.list_accounts()] == [alice]
    assert world.services.vault.read(secret_names(alice)[1]) == "SECRET-refresh-alice"
    # Nothing is kept out afterwards: the account service works again.
    assert world.client.get("/calendar/accounts").status_code == 200
    world.connect("bob")


def test_restore_keeps_the_backups_accounts_and_drops_the_vault_entries_of_others(
    world: World, tmp_path: Path
) -> None:
    alice = world.connect("alice")
    world.sync()
    backup = tmp_path / "backup.zip"
    made = world.client.post("/data/backup", json={"destination": str(backup)})
    assert made.json()["ok"] is True, made.text
    bob = world.connect("bob")
    restored = world.client.post("/data/restore", json={"source": str(backup)})
    assert restored.json() == {"ok": True, "error": None}
    assert [a.id for a in world.store.list_accounts()] == [alice]
    assert world.services.vault.read(secret_names(alice)[1]) == "SECRET-refresh-alice"
    assert all(world.services.vault.read(name) is None for name in secret_names(bob))
    assert len(world.agenda()) == 1


# --- Wiring. ---


def test_the_calendar_services_are_wired_once_over_the_shared_pieces(world: World) -> None:
    services = world.services
    accounts, sync = services.calendar_accounts, services.calendar_sync
    rules, reminders, actions = services.rules, services.reminders, services.reminder_actions
    assert accounts is not None and sync is not None and rules is not None
    assert reminders is not None and actions is not None
    assert services.meetings is not None and services.reminder_settings is not None
    assert services.sync_trigger is not None and services.system_events is not None
    # One set of account locks, for the account service and every provider it builds.
    assert accounts.locks is ACCOUNT_LOCKS
    provider = services.calendar_provider(fake_calendar_declaration())
    assert provider.account_locks is accounts.locks
    # Built-in values are looked up in the services' holder.
    assert provider._CalendarProvider__builtins is services.builtins  # type: ignore[attr-defined]
    # One RuleService: the routes', the sync's auto-record and the scheduler's.
    assert sync._auto_record is rules  # pyright: ignore[reportPrivateUsage]
    assert reminders._rules is rules  # pyright: ignore[reportPrivateUsage]
    # The scheduler asks the actions for each reminder's handlers.
    assert reminders._action_handlers == actions.handlers_for  # pyright: ignore[reportPrivateUsage]
    # One change notifier everywhere: the services' bus notifier.
    for service in (accounts, sync, rules, services.meetings, services.reminder_settings, actions):
        assert service._notifier is services.notifier  # type: ignore[attr-defined]
    # The sync job is known to the runner and the vendors come from the registry.
    assert services.jobs._registry.get(CALENDAR_SYNC) is not None  # pyright: ignore[reportPrivateUsage]


def test_the_sync_runs_every_five_minutes_once_jobs_are_scheduled(world: World) -> None:
    world.services.schedule_jobs()
    schedules = {s.kind: s for s in world.services.job_store.list_schedules()}
    sync = schedules[CALENDAR_SYNC]
    assert sync.enabled and sync.every_minutes == 5 and sync.next_run_at == NOW


def test_reminder_buttons_poke_the_scheduler(world: World, waits: Waits, clock: Clock) -> None:
    world.connect("alice")
    world.sync()
    world.services.start_calendar()
    waits.reach(1)
    (meeting_row,) = world.store.list_meetings(NOW, NOW + timedelta(days=1))
    assert world.services.reminder_actions is not None
    handlers = world.services.reminder_actions.handlers_for("reminder:x:1", meeting_row.id)
    handlers["skip"]()
    waits.reach(2)  # planned again after the click


def test_a_network_return_asks_for_a_sync_of_every_account(
    world: World, watchers: tuple[FakePowerWatcher, FakeNetworkWatcher]
) -> None:
    world.services.start_calendar()
    _, network = watchers
    deadline = time.monotonic() + WAIT_S
    while network.starts == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    network.fire()
    pending = world.services.job_store.list(CALENDAR_SYNC, JobStatus.PENDING)
    assert [job.payload for job in pending] == [{}]


# --- Startup and shutdown. ---


def test_startup_finishes_removals_before_the_first_sync(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = world.services
    alice = world.connect("alice")
    world.store.set_removing(alice)  # the last run stopped while removing it
    for job in services.job_store.list(CALENDAR_SYNC, JobStatus.PENDING):
        services.jobs.cancel(job.id)
    order: list[str] = []
    accounts, sync = services.calendar_accounts, services.calendar_sync
    assert accounts is not None and sync is not None
    finish, sync_all = accounts.finish_removals, sync.sync_all
    monkeypatch.setattr(accounts, "finish_removals", lambda: (order.append("finish"), finish())[1])

    def recorded_sync_all(cancelled: threading.Event | None = None) -> Any:
        order.append("sync")
        return sync_all(cancelled)

    monkeypatch.setattr(sync, "sync_all", recorded_sync_all)
    run.start_background(services)
    deadline = time.monotonic() + WAIT_S
    while "sync" not in order and time.monotonic() < deadline:
        time.sleep(0.01)
    assert order[:2] == ["finish", "sync"]
    assert world.store.list_accounts() == []
    assert all(world.services.vault.read(name) is None for name in secret_names(alice))


def test_startup_waits_for_removals_off_the_request_path_and_syncs_only_after(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = world.services
    accounts, sync = services.calendar_accounts, services.calendar_sync
    assert accounts is not None and sync is not None
    release = threading.Event()
    finishing = threading.Event()
    finish, sync_all = accounts.finish_removals, sync.sync_all
    synced: list[float] = []

    def slow_finish() -> None:
        finishing.set()
        release.wait(WAIT_S)  # the credential store waits to be unlocked
        finish()

    def recorded_sync_all(cancelled: threading.Event | None = None) -> Any:
        synced.append(time.monotonic())
        return sync_all(cancelled)

    monkeypatch.setattr(accounts, "finish_removals", slow_finish)
    monkeypatch.setattr(sync, "sync_all", recorded_sync_all)
    began = time.monotonic()
    run.start_background(services)
    assert time.monotonic() - began < 0.5
    assert finishing.wait(WAIT_S)
    assert world.client.get("/health").status_code == 200  # requests are answered meanwhile
    assert world.client.get("/calendar/accounts").status_code == 200
    time.sleep(1.5)  # more than a scheduler tick: the due sync would have run by now
    assert synced == []
    released = time.monotonic()
    release.set()
    deadline = time.monotonic() + WAIT_S
    while not synced and time.monotonic() < deadline:
        time.sleep(0.01)
    assert synced and synced[0] >= released


def test_a_shutdown_during_startup_never_starts_the_runner(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = world.services
    accounts = services.calendar_accounts
    assert accounts is not None
    release = threading.Event()
    finishing = threading.Event()

    def slow_finish() -> None:
        finishing.set()
        release.wait(WAIT_S)

    monkeypatch.setattr(accounts, "finish_removals", slow_finish)
    services.start_jobs()
    assert finishing.wait(WAIT_S)
    stopping = threading.Thread(target=services.stop_startup)
    stopping.start()
    time.sleep(0.1)
    release.set()
    stopping.join(WAIT_S)
    startup = services._startup  # pyright: ignore[reportPrivateUsage]
    assert startup is not None and not startup.is_alive()
    assert services.jobs._started is False  # pyright: ignore[reportPrivateUsage]


class _BlockingPower(FakePowerWatcher):
    def __init__(self, release: threading.Event) -> None:
        super().__init__()
        self.release = release

    def start(self, on_event: Callable[[], None]) -> None:
        self.release.wait(WAIT_S)  # as a D-Bus watcher may, for seconds
        super().start(on_event)


def test_a_slow_watcher_does_not_hold_up_startup(
    make_world: Callable[..., World], waits: Waits
) -> None:
    release = threading.Event()
    power = _BlockingPower(release)
    world = make_world(watchers=lambda: (power, FakeNetworkWatcher()))
    began = time.monotonic()
    world.services.start_calendar()
    assert time.monotonic() - began < 0.5
    waits.reach(1)
    assert world.services.reminders is not None and world.services.reminders.running
    release.set()


def test_a_stored_disabled_sync_schedule_is_enabled_again(world: World) -> None:
    services = world.services
    services.jobs.schedule_every(CALENDAR_SYNC, "all", 5)
    services.jobs.disable_schedule(CALENDAR_SYNC, "all")
    assert not {s.kind: s for s in services.job_store.list_schedules()}[CALENDAR_SYNC].enabled
    services.schedule_jobs()
    assert {s.kind: s for s in services.job_store.list_schedules()}[CALENDAR_SYNC].enabled


def _events_after(world: World, action: Callable[[], None]) -> list[str]:
    """The types of the events a subscriber sees while `action` runs (settings by area)."""

    async def collect() -> list[str]:
        subscription = world.services.events.subscribe(asyncio.get_running_loop())
        await asyncio.to_thread(action)
        seen: list[str] = []
        while (event := await subscription.get(timeout=0.2)) is not None:
            area = getattr(event, "area", None)
            seen.append(f"{event.type}:{area}" if area else event.type)
        return seen

    return asyncio.run(collect())


CALENDAR_EVENTS = [
    "calendar.accounts.changed",
    "calendar.agenda.changed",
    "calendar.rules.changed",
    "settings.changed:reminders",
]


def test_delete_all_tells_every_calendar_area_once(world: World) -> None:
    world.connect("alice")
    world.sync()

    def delete() -> None:
        assert world.client.post("/data/delete", json={"confirm": True}).json()["ok"]

    seen = [e for e in _events_after(world, delete) if e in CALENDAR_EVENTS]
    assert seen == CALENDAR_EVENTS


def test_restore_tells_every_calendar_area_once(world: World, tmp_path: Path) -> None:
    world.connect("alice")
    backup = tmp_path / "backup.zip"
    assert world.client.post("/data/backup", json={"destination": str(backup)}).json()["ok"]
    world.connect("bob")

    def restore_it() -> None:
        body = {"source": str(backup)}
        assert world.client.post("/data/restore", json=body).json()["ok"]

    seen = [e for e in _events_after(world, restore_it) if e in CALENDAR_EVENTS]
    assert seen == CALENDAR_EVENTS


def test_the_app_wires_the_calendar_by_default(tmp_path: Path) -> None:
    services = build_services(
        {DATA_DIR_ENV: str(tmp_path / "data")},
        emit=lambda line: None,
        backend=FakeBackend(),
        vendors=[fake_calendar_declaration()],
    )
    try:
        assert services.calendar_sync is not None
        assert services.reminders is not None
        assert services.system_events is not None
        client = TestClient(
            create_app(TOKEN, services), headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert client.get("/calendar/accounts").status_code == 200
    finally:
        services.db.close()


def test_a_watcher_that_fails_to_start_does_not_stop_startup(
    make_world: Callable[..., World], waits: Waits, caplog: pytest.LogCaptureFixture
) -> None:
    power = FakePowerWatcher(start_error=RuntimeError("SECRET-watcher-text"))
    network = FakeNetworkWatcher(start_error=OSError("no bus"))
    world = make_world(watchers=lambda: (power, network))
    world.services.start_calendar()
    waits.reach(1)
    deadline = time.monotonic() + WAIT_S
    while network.starts == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert world.services.reminders is not None and world.services.reminders.running
    assert "power watcher could not start: RuntimeError" in caplog.text
    assert "SECRET-watcher-text" not in caplog.text


def test_watchers_that_cannot_be_made_leave_the_clock_gap_fallback(
    make_world: Callable[..., World], caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> tuple[FakePowerWatcher, FakeNetworkWatcher]:
        raise RuntimeError("SECRET-no-watchers")

    world = make_world(watchers=broken)
    assert world.services.system_events is not None
    world.services.start_calendar()
    assert "Wake and network watchers are not available: RuntimeError" in caplog.text
    assert "SECRET-no-watchers" not in caplog.text


def test_shutdown_stops_every_calendar_thread_listener_and_client(
    world: World, watchers: tuple[FakePowerWatcher, FakeNetworkWatcher], waits: Waits
) -> None:
    services = world.services
    started = world.client.post(
        "/calendar/sign-ins",
        json={"vendor_id": FAKE, "values": {"client_id": "app"}, "use_own_registration": True},
    )
    assert started.status_code == 200
    waiting = LISTENERS[-1]
    services.calendar_provider(fake_calendar_declaration())  # makes the shared client
    client = services._http_client  # pyright: ignore[reportPrivateUsage]
    assert client is not None
    services.start_calendar()
    waits.reach(1)
    power, network = watchers
    deadline = time.monotonic() + WAIT_S
    while network.starts == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    services.stop_calendar()
    services.jobs.stop()
    services.close_calendar_http()
    assert waiting.closed
    assert power.stops == 1 and network.stops == 1
    assert client.is_closed
    assert services.reminders is not None and not services.reminders.running
    alive = [t.name for t in threading.enumerate() if t.name in THREADS and t.is_alive()]
    assert alive == []


def test_without_wiring_nothing_calendar_runs(client_with: ClientWith, tmp_path: Path) -> None:
    _, services = client_with(tmp_path)
    assert services.calendar_sync is None and services.reminders is None
    services.start_calendar()
    services.stop_calendar()
    services.close_calendar_http()


def _record_pauses(services: Services, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Records entering and leaving the pauses delete-all and restore take, in order."""
    order: list[str] = []
    accounts = services.calendar_accounts
    assert accounts is not None
    for name, owner in (
        ("providers", services.providers),
        ("calendar", accounts),
        ("jobs", services.jobs),
    ):
        real = owner.paused

        @contextlib.contextmanager
        def paused(name: str = name, real: Any = real) -> Iterator[None]:
            with real():
                order.append(f"+{name}")
                yield
                order.append(f"-{name}")

        monkeypatch.setattr(owner, "paused", paused)
    return order


def test_delete_all_pauses_calendar_accounts_between_providers_and_jobs(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.connect("alice")
    order = _record_pauses(world.services, monkeypatch)
    assert delete_all(world.services).ok
    assert order == ["+providers", "+calendar", "+jobs", "-jobs", "-calendar", "-providers"]


def test_restore_pauses_calendar_accounts_between_providers_and_jobs(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world.connect("alice")
    backup = tmp_path / "backup.zip"
    assert world.client.post("/data/backup", json={"destination": str(backup)}).json()["ok"]
    order = _record_pauses(world.services, monkeypatch)
    restore(world.services, backup)
    assert order == ["+providers", "+calendar", "+jobs", "-jobs", "-calendar", "-providers"]


def test_services_built_in_tests_never_get_real_watchers(tmp_path: Path) -> None:
    services = build_services({}, emit=lambda line: None, backend=FakeBackend())
    try:
        assert services.system_events is not None
        power = services.system_events._power  # pyright: ignore[reportPrivateUsage]
        network = services.system_events._network  # pyright: ignore[reportPrivateUsage]
        assert isinstance(power, FakePowerWatcher) and isinstance(network, FakeNetworkWatcher)
    finally:
        services.db.close()


def test_delete_all_tells_the_calendar_areas_even_when_removing_data_fails(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.connect("alice")
    told: list[str] = []
    real = world.services.tell_calendar_changed

    def tell() -> None:
        told.append("told")
        real()

    def broken(_paths: object) -> list[str]:
        raise OSError("the data folder could not be read")

    monkeypatch.setattr(world.services, "tell_calendar_changed", tell)
    monkeypatch.setattr("scribe.server.services.remove_data", broken)

    with pytest.raises(OSError):
        delete_all(world.services)

    assert told == ["told"]  # the accounts are gone already: the UI must read them again
    assert world.store.list_accounts() == []


def test_a_job_runner_that_cannot_start_is_an_error_by_type_only(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    services = world.services

    def broken() -> None:
        raise RuntimeError("SECRET-detail of why")

    monkeypatch.setattr(services.jobs, "start", broken)
    caplog.set_level(logging.DEBUG)
    # The app's startup thread already ran (the client started the app): run its work again.
    services._finish_removals_then_start_jobs()  # pyright: ignore[reportPrivateUsage]

    mine = [r for r in caplog.records if "job runner" in r.getMessage()]
    assert [(r.levelno, r.getMessage()) for r in mine] == [
        (logging.ERROR, "The job runner could not start: RuntimeError")
    ]
    assert "SECRET-detail" not in caplog.text
    assert all(r.exc_info is None for r in mine)
