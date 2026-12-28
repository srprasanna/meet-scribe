"""What the HTTP layer needs to serve requests, built once at startup from the environment."""

import contextlib
import logging
import os
import sys
import threading
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import get_args

import httpx2

import scribe
from scribe.core.account_locks import ACCOUNT_LOCKS
from scribe.core.builtin_registrations import BuiltinRegistrations
from scribe.core.calendar_accounts import CalendarAccountService
from scribe.core.calendar_sync import CalendarSyncService
from scribe.core.calendar_triggers import SCHEDULE_KEY, SyncTrigger
from scribe.core.datadir import DataPaths, InstallType
from scribe.core.meetings import MeetingService
from scribe.core.onboarding import Onboarding
from scribe.core.ports import (
    ChangeArea,
    CredentialBackend,
    DataUnavailable,
    FolderOpener,
    NetworkWatcher,
    NeverRecording,
    NotificationAction,
    NotificationSender,
    PowerWatcher,
    RecordingState,
    RedirectListener,
    StoreError,
    UrlOpener,
    Vault,
)
from scribe.core.providers import ProviderService
from scribe.core.registry import ProviderRegistry, VendorDeclaration
from scribe.core.reminder_actions import ReminderActions
from scribe.core.reminder_settings import ReminderSettings
from scribe.core.reminders import ReminderScheduler, default_wait
from scribe.core.rules import RuleService
from scribe.core.shell_link import LineWriter, ShellLink
from scribe.core.system_events import ClockGapDetector, SystemEvents
from scribe.core.tray import TrayMenu
from scribe.core.updates import AvailableUpdate, UpdateService, utc_now
from scribe.events.bus import EventBus
from scribe.events.models import JobChanged, UpdateChanged
from scribe.events.notifier import BusNotifier
from scribe.jobs.base import JobKind
from scribe.jobs.kinds import builtin_job_kinds
from scribe.jobs.kinds.calendar_sync import KIND_ID as CALENDAR_SYNC
from scribe.jobs.kinds.update_check import default_client
from scribe.jobs.records import JobRecord
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner, JobsBusy, UnknownJobKind
from scribe.logs.redact import REDACTOR, Redactor
from scribe.logs.setup import LoggingHandle
from scribe.notifications.categories import BUILTIN_CATEGORIES
from scribe.notifications.service import NotificationService
from scribe.providers import BUILTIN_VENDORS
from scribe.providers._common.loopback import LoopbackListener
from scribe.providers.calendar.base import CalendarProvider, provider_for
from scribe.secrets.account_secrets import VaultAccountSecrets
from scribe.secrets.keyring_backend import KeyringBackend
from scribe.secrets.vault import KeyringVault
from scribe.storage.calendar import CalendarStore
from scribe.storage.database import Database, DataState
from scribe.storage.files import FileStore
from scribe.storage.jobs import JobStore
from scribe.storage.restore import (
    NOT_SWAPPED,
    RecoveryFailed,
    finish_earlier_restore,
    recover_restore,
    refuse_if_inside,
    refuse_if_recording,
    refused,
    stage_restore,
    swap_in,
)
from scribe.storage.wipe import DeleteRefused, DeleteResult, remove_data
from scribe.system.events import UnavailableWatcher, default_watchers
from scribe.system.notifications import default_sender
from scribe.system.opener import SystemFolderOpener
from scribe.system.urlopen import SystemUrlOpener

log = logging.getLogger(__name__)

DATA_DIR_ENV = "SCRIBE_DATA_DIR"
INSTALL_TYPE_ENV = "SCRIBE_INSTALL_TYPE"
UPDATE_FEED_ENV = "SCRIBE_UPDATE_FEED"

INSTALL_UPDATE = "install_update"
_UPDATE_TITLE = "Update ready to install"
_UPDATES_PAGE = "/settings/updates"
_DAY_MINUTES = 24 * 60
_DELETE_RECORDING = (
    "Data cannot be deleted while a recording is in progress. Stop the recording, then try again."
)
_DELETE_NO_FOLDER = "There is no data folder, so nothing was deleted."
_CREDENTIALS_KEPT = "The stored credentials could not be removed."
_EVENTS_START_WAIT_S = 12.0
"""How long shutting down waits for the wake and network watchers to finish starting (each may
take about 5 s); a start that ends later stops its own watchers."""
_STARTUP_WAIT_S = 5.0
"""How long shutting down waits for a startup still finishing calendar removals."""
_CALENDAR_AREAS: tuple[ChangeArea, ...] = ("accounts", "agenda", "rules", "reminders")


def _calendar_client() -> httpx2.Client:
    """The one client calendar providers share; they set a timeout on every request."""
    return httpx2.Client(follow_redirects=False)


def _platform_watchers() -> tuple[PowerWatcher, NetworkWatcher]:
    """This platform's wake and network watchers (looked up at call time, so that the tests can
    keep every real one out)."""
    return default_watchers()


def _loopback_listener(timeout_s: float) -> RedirectListener:
    return LoopbackListener(timeout_s=timeout_s)


def _log_show_window(page: str | None) -> None:
    """For a `Services` built without a shell; `build_services` uses `ShellLink.show`."""
    log.debug("Show window requested")


class _UpdateEvents:
    """The one place that turns what `UpdateService` did into an event and a notification."""

    def __init__(self, services: Services) -> None:
        self._services = services

    def changed(self) -> None:
        self._services.events.publish(UpdateChanged())  # looked up late, so tests can replace it

    def announce(self, update: AvailableUpdate) -> None:
        self._services.announce_update(update)


@dataclass
class Services:
    paths: DataPaths | None
    data_problem: str | None
    install_type: InstallType
    tray: TrayMenu
    vault: Vault
    db: Database
    files: FileStore | None
    """None when there is no data folder."""
    recording: RecordingState
    registry: ProviderRegistry
    providers: ProviderService
    onboarding: Onboarding
    logging: LoggingHandle | None = None
    """None until logging is set up."""
    opener: FolderOpener = field(default_factory=SystemFolderOpener)
    redactor: Redactor = REDACTOR
    clock: Callable[[], datetime] = utc_now
    job_kinds: Callable[[JobStore, Callable[[], datetime]], Iterable[JobKind]] | None = None
    """Builds the kinds of job the runner knows; None means the built-in ones. Tests give theirs."""
    update_feed: str | None = None
    """Where the release feed is, from the shell. None: update checks are not set up."""
    http: Callable[[], httpx2.Client] = default_client
    """Makes the client for update checks; tests give one over a mock transport."""
    events: EventBus = field(default_factory=EventBus)
    """Tells open windows what changed. Closed on shutdown so their streams end."""
    sender: NotificationSender | None = None
    """None until `__post_init__` picks the one for this platform; tests give a fake."""
    show_window: Callable[[str | None], None] = field(default=_log_show_window)
    """Asks the shell to show the window, on this page if given."""
    url_opener: UrlOpener = field(default_factory=SystemUrlOpener)
    """Opens https addresses in the system browser: the setup guide, sign-in pages and join
    links (the calendar services get this one). Tests give a fake."""
    builtins: BuiltinRegistrations = field(default_factory=BuiltinRegistrations)
    """Meet Scribe's own app registrations (`build_services` loads them); empty by default."""
    calendar_accounts: CalendarAccountService | None = None
    """Built with `wire_calendar`. Without it (and none given) calendar account routes answer
    `services_unavailable`. Tests may give one built over these services."""
    meetings: MeetingService | None = None
    """As `calendar_accounts`: the agenda and meeting routes. Tests may give one over a
    store."""
    rules: RuleService | None = None
    """As `meetings`. The app makes one `RuleService`, which the sync uses too."""
    reminder_settings: ReminderSettings | None = None
    """As `meetings`: the reminder lead time routes."""
    wire_calendar: bool = False
    """Build the calendar services in `__post_init__` (`build_services` does): then the four
    fields above are built here, over these services, and given values are replaced. Off, they
    stay as given (tests give their own, or none)."""
    calendar_http: Callable[[], httpx2.Client] = _calendar_client
    """Makes the HTTP client calendar providers share (once); tests give one over a mock."""
    listener_factory: Callable[[float], RedirectListener] = _loopback_listener
    """Makes a sign-in's loopback listener, unstarted, with its timeout; tests give a fake."""
    watchers: Callable[[], tuple[PowerWatcher, NetworkWatcher]] = _platform_watchers
    """Makes this platform's wake and network watchers; tests give fakes."""
    reminder_wait: Callable[[float, threading.Event], bool] = default_wait
    """How the reminder thread waits between plans; tests give one they control."""
    updates: UpdateService = field(init=False)
    """Built from the fields above, so a copy made with `replace` follows them."""
    job_store: JobStore = field(init=False)
    jobs: JobRunner = field(init=False)
    """Built like `updates`, and not started: `serve` starts and stops it."""
    notifier: BusNotifier = field(init=False)
    """Turns the core's change areas into events on `events`; calendar services take it."""
    notifications: NotificationService = field(init=False)
    """Built like `updates`; takes over the activation handler of `sender`."""
    calendar_sync: CalendarSyncService | None = field(init=False, default=None)
    """The calendar services built with `wire_calendar` (None without it): the sync the
    `calendar.sync` job runs, the trigger that queues it, the reminder thread and its buttons,
    and the wake and network events. `start_calendar` and `stop_calendar` run them."""
    sync_trigger: SyncTrigger | None = field(init=False, default=None)
    reminders: ReminderScheduler | None = field(init=False, default=None)
    reminder_actions: ReminderActions | None = field(init=False, default=None)
    system_events: SystemEvents | None = field(init=False, default=None)
    _calendar_secrets: VaultAccountSecrets | None = field(init=False, default=None)
    _http_lock: threading.Lock = field(init=False, default_factory=threading.Lock)
    _http_client: httpx2.Client | None = field(init=False, default=None)
    _events_stopping: threading.Event = field(init=False, default_factory=threading.Event)
    _events_starter: threading.Thread | None = field(init=False, default=None)
    _startup_lock: threading.Lock = field(init=False, default_factory=threading.Lock)
    _startup_stopping: bool = field(init=False, default=False)
    _startup: threading.Thread | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.updates = UpdateService(
            self.db,
            self.recording,
            self.install_type,
            self.tray,
            self.clock,
            observer=_UpdateEvents(self),
        )
        self.job_store = JobStore(self.db)
        self.notifier = BusNotifier(self.events)
        if self.sender is None:
            self.sender = default_sender(self.install_type)
        self.notifications = NotificationService(
            self.sender,
            self.db,
            BUILTIN_CATEGORIES,
            lambda event: self.events.publish(event),  # looked up late, so tests can replace it
            lambda page: self.show_window(page),
            redact=lambda text: self.redactor.redact(text, logging.INFO),
        )
        self.notifications.register_action(INSTALL_UPDATE, self._install_update)
        store = CalendarStore(self.db) if self.wire_calendar else None
        if store is not None:
            self._wire_calendar_data(store)  # the sync service, which a job kind needs
        self.jobs = JobRunner(
            self.job_store,
            JobRegistry(self._make_job_kinds()),
            self.clock,
            on_change=self._job_changed,
        )
        if store is not None:
            self._wire_calendar_runtime(store)

    # --- Calendar wiring. ---

    def _wire_calendar_data(self, store: CalendarStore) -> None:
        """The services over the calendar data. One of each: `RuleService`'s lock and the
        account service's gate work only if there is exactly one, and the providers take the
        account service's locks (`ACCOUNT_LOCKS`)."""
        self._calendar_secrets = VaultAccountSecrets(self.vault)
        self.calendar_accounts = CalendarAccountService(
            self.registry,
            store,
            self._calendar_secrets,
            self.vault,
            self.url_opener,
            self.calendar_provider,
            self.notifier,
            self.clock,
            self._request_sync,
            listener_factory=self.listener_factory,
            account_locks=ACCOUNT_LOCKS,
            builtins=self.builtins,
        )
        self.meetings = MeetingService(store, self.notifier, self.clock)
        self.rules = RuleService(store, self.meetings, self.notifier, self.clock)
        self.reminder_settings = ReminderSettings(self.db, self.notifier)
        self.calendar_sync = CalendarSyncService(
            store,
            self.calendar_accounts,
            self.registry,
            self.calendar_provider,
            self.notifier,
            self.clock,
            auto_record=self.rules,
        )

    def _wire_calendar_runtime(self, store: CalendarStore) -> None:
        """What runs: the sync trigger, the reminder thread and its buttons, wake and network."""
        assert self.meetings is not None and self.rules is not None
        assert self.reminder_settings is not None
        self.sync_trigger = SyncTrigger(self.jobs, self.job_store, self.clock)
        # The buttons poke the scheduler and the scheduler asks for the buttons: bound late.
        self.reminder_actions = ReminderActions(
            self.meetings,
            store,
            self.url_opener,
            self.notifications,
            self.clock,
            self.notifier,
            poke=self._poke_reminders,
        )
        self.reminders = ReminderScheduler(
            store,
            self.rules,
            self.reminder_settings,
            self.notifications,
            self.clock,
            self.reminder_wait,
            action_handlers=self.reminder_actions.handlers_for,
        )
        # Any change to the agenda, rules, accounts or lead time can move a reminder.
        self.notifier.listen(lambda _area: self._poke_reminders())
        try:
            power, network = self.watchers()
        except Exception as error:  # the clock-gap fallback still notices a wake
            log.warning("Wake and network watchers are not available: %s", type(error).__name__)
            power, network = UnavailableWatcher(), UnavailableWatcher()
        detector = ClockGapDetector(lambda: None, self.clock)  # SystemEvents takes it over
        self.system_events = SystemEvents(power, network, detector, clock=self.clock)
        self.system_events.on_wake(self._sync_everything)
        self.system_events.on_wake(self._poke_reminders)  # "in progress" reminders after a wake
        self.system_events.on_network(self._sync_everything)

    def calendar_provider(self, vendor: VendorDeclaration) -> CalendarProvider:
        """The provider of a calendar vendor, built per call over the shared client, with the
        account service's locks. Raises `UnknownVendor` for a vendor with no provider class."""
        if self._calendar_secrets is None or self.calendar_accounts is None:
            raise RuntimeError("the calendar services are not wired")
        return provider_for(
            vendor,
            self._shared_http(),
            self._calendar_secrets,
            self.clock,
            account_locks=self.calendar_accounts.locks,
            builtins=self.builtins,
        )

    def _shared_http(self) -> httpx2.Client:
        with self._http_lock:
            if self._http_client is None:
                self._http_client = self.calendar_http()
            return self._http_client

    def _request_sync(self, account_id: str | None) -> None:
        if self.sync_trigger is not None:
            self.sync_trigger(account_id)  # never raises

    def _sync_everything(self) -> None:
        self._request_sync(None)

    def _poke_reminders(self) -> None:
        if self.reminders is not None:
            self.reminders.poke()

    def start_calendar(self) -> None:
        """At startup: starts the reminder thread (which plans at once, so "in progress"
        reminders appear) and the wake and network watchers on a thread of their own (each may
        take seconds; one that fails is logged and the clock-gap fallback stays). Returns at
        once. Does nothing without `wire_calendar`."""
        if self.reminders is None:
            return
        self.reminders.start()
        if self.system_events is not None and self._events_starter is None:
            starter = threading.Thread(
                target=self._start_system_events, name="scribe-system-events-start", daemon=True
            )
            self._events_starter = starter
            starter.start()

    def start_jobs(self) -> None:
        """At startup, on one thread of its own (it can wait for the credential store, and
        requests must be answered meanwhile): finishes the calendar removals the last exit cut
        short, then starts the job runner, so that the first sync never sees them. Returns at
        once; `stop_startup` ends it at shutdown."""
        with self._startup_lock:
            if self._startup is not None or self._startup_stopping:
                return
            thread = threading.Thread(
                target=self._finish_removals_then_start_jobs, name="scribe-startup", daemon=True
            )
            self._startup = thread
            thread.start()

    def _finish_removals_then_start_jobs(self) -> None:
        if self.calendar_accounts is not None and self.calendar_sync is not None:
            self.calendar_accounts.finish_removals()  # never raises
        with self._startup_lock:
            if self._startup_stopping:
                return  # shutting down: the runner must not start after it was stopped
            try:
                self.jobs.start()
            except Exception as error:
                # The type only: the message could carry data. No sync, prune or update check runs.
                log.error("The job runner could not start: %s", type(error).__name__)

    def stop_startup(self) -> None:
        """At shutdown, before the job runner stops: the runner is not started any more, and a
        startup under way is waited for a little (one still finishing removals ends alone)."""
        with self._startup_lock:
            self._startup_stopping = True
            thread = self._startup
        if thread is not None:
            thread.join(timeout=_STARTUP_WAIT_S)

    def _start_system_events(self) -> None:
        if self.system_events is None or self._events_stopping.is_set():
            return
        try:
            self.system_events.start()
        except Exception as error:  # a watcher must never stop the app
            log.warning("Wake and network events could not start: %s", type(error).__name__)

    def stop_calendar(self) -> None:
        """At shutdown, before notifications and jobs stop: the watchers (waiting a little for
        a start under way), the reminder thread, and every waiting sign-in with its listener.
        Every step runs, whatever an earlier one raised."""
        self._events_stopping.set()
        steps: list[tuple[str, Callable[[], None]]] = [
            ("wake and network events", self._stop_system_events),
            ("reminders", self.reminders.stop if self.reminders else lambda: None),
            (
                "calendar sign-ins",
                self.calendar_accounts.close if self.calendar_accounts else lambda: None,
            ),
        ]
        for name, step in steps:
            try:
                step()
            except Exception:
                log.debug("Stopping %s failed", name, exc_info=True)

    def _stop_system_events(self) -> None:
        if self.system_events is None:
            return
        self.system_events.stop()
        starter = self._events_starter
        if starter is not None:
            starter.join(timeout=_EVENTS_START_WAIT_S)
        self.system_events.stop()  # a start that began after the first stop

    def close_calendar_http(self) -> None:
        """After the job runner stopped: no sync uses the client any more."""
        with self._http_lock:
            client, self._http_client = self._http_client, None
        if client is not None:
            client.close()

    def tell_calendar_changed(self) -> None:
        """After the stored data was deleted or replaced: the UI reads everything again, and
        the reminders are planned again."""
        if self.calendar_accounts is None:
            return
        for area in _CALENDAR_AREAS:
            try:
                self.notifier.notify(area)
            except Exception as error:
                log.debug("Telling about %s failed: %s", area, type(error).__name__)

    def announce_update(self, update: AvailableUpdate) -> None:
        """Tells the user an update is ready, once per version (the service sees to that)."""
        self.notifications.notify(
            "updates",
            _UPDATE_TITLE,
            f"Meet Scribe {update.version} is available.",
            actions=[NotificationAction(INSTALL_UPDATE, "Install")],
            page=_UPDATES_PAGE,
            key=f"update-{update.version}",
        )

    def _install_update(self) -> None:
        view = self.updates.view()
        if view.install_allowed:
            self.show_window(_UPDATES_PAGE + "?install=1")
        else:
            self.notifications.notify(
                "updates", "Update not installed", view.blocked_reason or "", key="update-blocked"
            )

    def _make_job_kinds(self) -> Iterable[JobKind]:
        if self.job_kinds is not None:
            return self.job_kinds(self.job_store, self.clock)
        return builtin_job_kinds(
            self.job_store,
            self.clock,
            updates=self.updates,
            feed_url=self.update_feed,
            app_version=scribe.__version__,
            http=lambda: self.http(),  # looked up late, so tests can replace it
            calendar_sync=self.calendar_sync,
            install_type=self.install_type,
        )

    def schedule_jobs(self) -> None:
        """Declares the recurring jobs. The first runs are due at once, as at startup."""
        try:
            self.jobs.schedule_every("jobs.prune", "default", _DAY_MINUTES)
        except UnknownJobKind:
            log.debug("No job cleanup is scheduled: the kind is not known")
        if self.updates_schedule_sync():
            # "At startup and every 24 hours": a stored rhythm must not skip the check at a start.
            self.jobs.make_due("updates.check", "default")
        if self.sync_trigger is not None:
            try:
                self.sync_trigger.ensure_schedule()  # every 5 minutes, the first run now
                self.jobs.enable_schedule(CALENDAR_SYNC, SCHEDULE_KEY)
            except UnknownJobKind:
                log.debug("No calendar sync is scheduled: the kind is not known")

    def updates_schedule_sync(self) -> bool:
        """Makes the update check run every 24 hours if automatic checks are on, else not at all.

        Returns whether the schedule is on.
        """
        try:
            on = self.updates.auto_check()
        except DataUnavailable:
            on = True  # a check then fails soft; turning it off later still works
        try:
            self.jobs.schedule_every("updates.check", "default", _DAY_MINUTES)
            if on:
                self.jobs.enable_schedule("updates.check", "default")
            else:
                self.jobs.disable_schedule("updates.check", "default")
        except UnknownJobKind:
            log.debug("No update check is scheduled: the kind is not known")
            return False
        return on

    def _job_changed(self, job: JobRecord) -> None:
        # Ids and enums only: the error text stays out of events.
        self.events.publish(JobChanged(job_id=job.id, kind=job.kind, status=job.status))


def _print_line(line: str) -> None:
    """stdout is the channel to the shell, which reads it line by line."""
    try:
        print(line, flush=True)
    except OSError:
        # The unsent bytes stay buffered and would fail again at exit, so give them somewhere to go.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        log.warning("Could not write to the shell; further output to stdout is discarded")
        raise


def build_services(
    env: Mapping[str, str],
    emit: Callable[[str], None] = _print_line,
    backend: CredentialBackend | None = None,
    vendors: Iterable[VendorDeclaration] | None = None,
    *,
    wire_calendar: bool = True,
) -> Services:
    """Never raises for an unusable data folder or database: the core still serves and reports it.

    `wire_calendar=False` leaves the calendar services out (tests of other parts).

    The only place a vault, a provider service and the onboarding are built: each has a lock that
    works only if there is exactly one.
    """
    install_type: InstallType = next(
        (name for name in get_args(InstallType) if name == env.get(INSTALL_TYPE_ENV)), "unknown"
    )
    # One writer for every line to the shell, so TRAY and SHOW lines never interleave.
    writer = LineWriter(emit)
    tray = TrayMenu(writer.write)
    shell = ShellLink(writer.write)
    # Neither opens the credential store until it is used.
    vault = KeyringVault(KeyringBackend() if backend is None else backend)
    root = env.get(DATA_DIR_ENV)
    # No fallback folder: data must never end up somewhere the user does not expect.
    paths = DataPaths(Path(root)) if root else None
    db = Database(paths.database if paths else None)
    if paths:
        data_problem = _open_data(paths, db)
    else:
        data_problem = f"No data folder: {DATA_DIR_ENV} is not set"
        db.mark_unwritable(data_problem)
    files = FileStore(db, paths.files) if paths else None
    registry = ProviderRegistry(BUILTIN_VENDORS if vendors is None else vendors)
    return Services(
        paths,
        data_problem,
        install_type,
        tray,
        vault,
        db,
        files,
        NeverRecording(),
        registry,
        ProviderService(registry, vault, db),
        Onboarding(db),
        show_window=shell.show,
        update_feed=env.get(UPDATE_FEED_ENV) or None,
        wire_calendar=wire_calendar,
        builtins=BuiltinRegistrations.load(env),
    )


def _open_data(paths: DataPaths, db: Database) -> str | None:
    """Deals with an interrupted restore, then opens the database. Returns the folder's problem."""
    try:
        recover_restore(paths.root)
    except RecoveryFailed as error:
        # Nothing is made or opened: an empty database could take the place of the user's data.
        with contextlib.suppress(OSError):
            paths.logs.mkdir(parents=True, exist_ok=True)
        db.mark_unwritable(str(error))
        return str(error)
    problem = paths.prepare()
    if problem:
        db.mark_unwritable(problem)
    else:
        db.open()
    return problem


def restore(services: Services, source: Path) -> None:
    """Replaces the database and files with those in the backup `source`.

    Raises `RestoreRefused`, with nothing deleted. Waits for provider operations and calendar
    account operations, which can wait on the user to unlock the credential store, for running
    jobs to stop (refused if one does not stop in time), for a backup and for files being saved;
    other restores, and other uses of the data, wait for this one. Jobs run again on the
    restored data afterwards.

    Calendar accounts that the backup does not hold lose their vault entries, once the database
    lock is released (the credential store may make that wait); accounts it holds keep theirs.
    """
    paths, files, db = services.paths, services.files, services.db
    if paths is None or files is None:
        raise refused("There is no data folder to restore a backup into.")
    refuse_if_recording(services.recording)  # a recording must not be waited for below
    refuse_if_inside(source, paths.root)  # before anything in there is removed
    calendar = services.calendar_accounts
    with (
        services.providers.paused(),
        _calendar_paused(calendar),
        _jobs_paused(services.jobs, refused),
    ):
        previous = _calendar_account_ids(calendar)
        with services.onboarding.paused(), files.paused(), db.locked():
            if db.state is DataState.UNWRITABLE:
                # Look again: it may be readable now, and hold what must not be restored over.
                services.data_problem = _open_data(paths, db)
            state, problem = db.state, db.problem
            db.close()
            swapped = False
            try:
                finish_earlier_restore(paths.root)
                stage_restore(source, paths.root, state, services.recording)
                refuse_if_recording(services.recording)
                try:
                    swap_in(paths.root, keep_damaged=state is not DataState.OK)
                except Exception as error:
                    log.warning("The data could not be replaced: %s", type(error).__name__)
                    log.debug("Why the data could not be replaced", exc_info=True)
                    raise refused(NOT_SWAPPED) from None
                swapped = True
            finally:
                services.data_problem = _open_data(paths, db)
                # Damage found while running may not show when the database is opened again.
                if not swapped and state is DataState.DAMAGED and db.state is DataState.OK:
                    db.mark_damaged(problem or "The database is damaged.")
        if calendar is not None:
            calendar.restored(previous)  # still paused: no account comes or goes meanwhile
    # Locks are released: the restored data holds its own choice about update checks.
    services.updates_schedule_sync()
    services.tell_calendar_changed()
    log.info("Backup restored")


def delete_all(services: Services) -> DeleteResult:
    """Deletes the stored credentials, database, files and logs, and starts afresh.

    Raises `DeleteRefused`, with nothing deleted. Waits for provider operations, which can wait
    on the user to unlock the credential store, for running jobs to stop (refused if one does not
    stop in time), for a backup, a restore and files being saved. What cannot be removed is in
    the result.

    Jobs are paused right after providers and calendar accounts and before the credentials are
    removed, so that a job that will not stop (a calendar sync under way, say) refuses the
    deletion with nothing deleted. A job never waits for the credential store while the runner is
    paused: none is running. Calendar accounts are removed first (their rows and their
    `calendar/*` vault entries, and no token of them is saved again), then every credential.
    """
    paths, files, db = services.paths, services.files, services.db
    if paths is None or files is None:
        raise DeleteRefused(_DELETE_NO_FOLDER)
    _refuse_delete_if_recording(services)  # a recording must not be waited for below
    calendar = services.calendar_accounts
    deleting = False
    try:
        with (
            services.providers.paused(),
            _calendar_paused(calendar),
            _jobs_paused(services.jobs, DeleteRefused),
        ):
            _refuse_delete_if_recording(services)
            deleting = True
            # Before the other locks are taken: the credential store can make this wait without
            # limit, and requests must not be kept waiting for it (only jobs are, which run in
            # the background). No save can put credentials back meanwhile, as providers and
            # calendar accounts stay paused until the data is gone too.
            _remove_calendar_accounts(calendar)
            credentials_problem = _remove_credentials(services.vault)
            with services.onboarding.paused(), files.paused(), db.locked():
                state, problem = db.state, db.problem
                db.close()
                if services.logging:
                    services.logging.close()
                try:
                    remaining = remove_data(paths)
                finally:
                    _start_afresh(services, paths, state, problem)
        # Locks are released: fresh data has the default choice about update checks.
        services.updates_schedule_sync()
    finally:
        if deleting:
            # Also when a step failed part way: what was deleted must be read again.
            services.tell_calendar_changed()
    # Counts only: the names of what remains say what meetings were.
    if remaining:
        log.warning("Delete all: %d items could not be removed", len(remaining))
    if credentials_problem:
        log.warning("Delete all: %s", credentials_problem)
    return DeleteResult(
        ok=not remaining and credentials_problem is None,
        remaining=remaining,
        credentials_remain=credentials_problem is not None,
        credentials_problem=credentials_problem,
    )


@contextmanager
def _jobs_paused(jobs: JobRunner, refusal: Callable[[str], Exception]) -> Generator[None]:
    """`JobRunner.paused`, raising `refusal` if a job does not stop in time."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(jobs.paused())
        except JobsBusy as busy:
            raise refusal(str(busy)) from None
        yield


def _calendar_paused(
    calendar: CalendarAccountService | None,
) -> contextlib.AbstractContextManager[None]:
    """`CalendarAccountService.paused`: right after `ProviderService.paused` (see there)."""
    return calendar.paused() if calendar is not None else contextlib.nullcontext()


def _calendar_account_ids(calendar: CalendarAccountService | None) -> list[str]:
    """The ids of the stored accounts, or none if they cannot be read."""
    if calendar is None:
        return []
    try:
        return [account.id for account in calendar.accounts()]
    except Exception as error:
        log.warning("Calendar accounts could not be read: %s", type(error).__name__)
        return []


def _remove_calendar_accounts(calendar: CalendarAccountService | None) -> None:
    """Inside `CalendarAccountService.paused`. What fails is logged by type: the vault and the
    data are removed next anyway."""
    if calendar is None:
        return
    try:
        calendar.remove_all()
    except Exception as error:
        log.warning(
            "Delete all: calendar accounts were not removed one by one: %s", type(error).__name__
        )


def _refuse_delete_if_recording(services: Services) -> None:
    if services.recording.is_recording():
        raise DeleteRefused(_DELETE_RECORDING)


def _remove_credentials(vault: Vault) -> str | None:
    """Why some stored credentials may remain, safe to show, or None."""
    try:
        vault.remove_all()
    except StoreError as error:
        return str(error)
    except Exception as error:  # the rest must still be deleted
        log.debug("Why the credentials could not be removed: %s", type(error).__name__)
        return _CREDENTIALS_KEPT
    return None


def _start_afresh(
    services: Services, paths: DataPaths, state: DataState, problem: str | None
) -> None:
    """Brings the log and database back after a deletion, complete or not."""
    services.updates.reset()
    db = services.db
    kept = os.path.lexists(paths.database)  # it could not be removed, so is not replaced
    services.data_problem = paths.prepare()
    if services.logging:
        services.logging.reopen()
    # Even if a folder is unusable: files left with no database would later read as lost data.
    db.open(after_deletion=True)
    if services.data_problem:
        db.mark_unwritable(services.data_problem)
    elif kept and state is DataState.DAMAGED and db.state is DataState.OK:
        db.mark_damaged(problem or "The database is damaged.")
