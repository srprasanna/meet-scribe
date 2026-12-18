"""What the HTTP layer needs to serve requests, built once at startup from the environment."""

import contextlib
import logging
import os
import sys
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import get_args

import httpx2

import scribe
from scribe.core.calendar_accounts import CalendarAccountService
from scribe.core.datadir import DataPaths, InstallType
from scribe.core.meetings import MeetingService
from scribe.core.onboarding import Onboarding
from scribe.core.ports import (
    CredentialBackend,
    DataUnavailable,
    FolderOpener,
    NeverRecording,
    NotificationAction,
    NotificationSender,
    RecordingState,
    StoreError,
    UrlOpener,
    Vault,
)
from scribe.core.providers import ProviderService
from scribe.core.registry import ProviderRegistry, VendorDeclaration
from scribe.core.reminder_settings import ReminderSettings
from scribe.core.rules import RuleService
from scribe.core.shell_link import LineWriter, ShellLink
from scribe.core.tray import TrayMenu
from scribe.core.updates import AvailableUpdate, UpdateService, utc_now
from scribe.events.bus import EventBus
from scribe.events.models import JobChanged, UpdateChanged
from scribe.events.notifier import BusNotifier
from scribe.jobs.base import JobKind
from scribe.jobs.kinds import builtin_job_kinds
from scribe.jobs.kinds.update_check import default_client
from scribe.jobs.records import JobRecord
from scribe.jobs.registry import JobRegistry
from scribe.jobs.runner import JobRunner, JobsBusy, UnknownJobKind
from scribe.logs.redact import REDACTOR, Redactor
from scribe.logs.setup import LoggingHandle
from scribe.notifications.categories import BUILTIN_CATEGORIES
from scribe.notifications.service import NotificationService
from scribe.providers import BUILTIN_VENDORS
from scribe.secrets.keyring_backend import KeyringBackend
from scribe.secrets.vault import KeyringVault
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
    """Opens https addresses in the system browser (the setup guide; Task 34 hands it to the
    calendar services too). Tests give a fake."""
    calendar_accounts: CalendarAccountService | None = None
    """None until the app wires the calendar services (Task 34): calendar account routes then
    answer `services_unavailable`. Tests give one built over these services."""
    meetings: MeetingService | None = None
    """None until the app wires the calendar services (Task 34): the agenda and meeting routes
    then answer `services_unavailable`. Tests give one over a store."""
    rules: RuleService | None = None
    """As `meetings`. The app makes one `RuleService`, which the sync uses too."""
    reminder_settings: ReminderSettings | None = None
    """As `meetings`: the reminder lead time routes."""
    updates: UpdateService = field(init=False)
    """Built from the fields above, so a copy made with `replace` follows them."""
    job_store: JobStore = field(init=False)
    jobs: JobRunner = field(init=False)
    """Built like `updates`, and not started: `serve` starts and stops it."""
    notifier: BusNotifier = field(init=False)
    """Turns the core's change areas into events on `events`; calendar services take it."""
    notifications: NotificationService = field(init=False)
    """Built like `updates`; takes over the activation handler of `sender`."""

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
        self.jobs = JobRunner(
            self.job_store,
            JobRegistry(self._make_job_kinds()),
            self.clock,
            on_change=self._job_changed,
        )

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
) -> Services:
    """Never raises for an unusable data folder or database: the core still serves and reports it.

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

    Raises `RestoreRefused`, with nothing deleted. Waits for provider operations, which can wait
    on the user to unlock the credential store, for running jobs to stop (refused if one does not
    stop in time), for a backup and for files being saved; other restores, and other uses of the
    data, wait for this one. Jobs run again on the restored data afterwards.
    """
    paths, files, db = services.paths, services.files, services.db
    if paths is None or files is None:
        raise refused("There is no data folder to restore a backup into.")
    refuse_if_recording(services.recording)  # a recording must not be waited for below
    refuse_if_inside(source, paths.root)  # before anything in there is removed
    with (
        services.providers.paused(),
        _jobs_paused(services.jobs, refused),
        services.onboarding.paused(),
        files.paused(),
        db.locked(),
    ):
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
    # Locks are released: the restored data holds its own choice about update checks.
    services.updates_schedule_sync()
    log.info("Backup restored")


def delete_all(services: Services) -> DeleteResult:
    """Deletes the stored credentials, database, files and logs, and starts afresh.

    Raises `DeleteRefused`, with nothing deleted. Waits for provider operations, which can wait
    on the user to unlock the credential store, for running jobs to stop (refused if one does not
    stop in time), for a backup, a restore and files being saved. What cannot be removed is in
    the result.

    Jobs are paused right after providers and before the credentials are removed, so that a job
    that will not stop refuses the deletion with nothing deleted. A job never waits for the
    credential store while the runner is paused: none is running.
    """
    paths, files, db = services.paths, services.files, services.db
    if paths is None or files is None:
        raise DeleteRefused(_DELETE_NO_FOLDER)
    _refuse_delete_if_recording(services)  # a recording must not be waited for below
    with services.providers.paused(), _jobs_paused(services.jobs, DeleteRefused):
        _refuse_delete_if_recording(services)
        # Before the other locks are taken: the credential store can make this wait without limit,
        # and requests must not be kept waiting for it (only jobs are, which run in the
        # background). No save can put credentials back meanwhile, as providers stay paused until
        # the data is gone too.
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
