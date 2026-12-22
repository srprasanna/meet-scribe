"""No built-in registration value reaches a diagnostics bundle (spec: values stay confidential).

A built-in Google account signs in and has its token refreshed, against a fake Google, with
everything logged at DEBUG. The records become `core.log`, with one more entry that holds the
secret, so that the export itself has to remove it.
"""

import base64
import json
import logging
import re
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs

import httpx2
import pytest

from scribe.core.calendar_accounts import CalendarAccountService
from scribe.core.registry import ProviderRegistry, VendorDeclaration
from scribe.diagnostics.export import export_bundle
from scribe.logs.redact import REDACTED, Redactor
from scribe.logs.setup import FORMAT
from scribe.providers.calendar.base import CalendarProvider
from scribe.providers.calendar.google import GOOGLE, GoogleCalendar
from scribe.storage.database import Database
from tests.core.test_calendar_accounts_signin import Harness, state_of
from tests.fakes.builtins import (
    FAKE_GOOGLE_CLIENT_ID,
    FAKE_GOOGLE_SECRET,
    FAKE_MS_CLIENT_ID,
    fake_builtins,
)
from tests.storage.helpers import opened


class GoogleHarness(Harness):
    """The sign-in harness with the real Google vendor and a fake Google behind it."""

    def __init__(self, db: Database, redactor: Redactor) -> None:
        super().__init__(db, builtins=fake_builtins(redactor=redactor))
        self.token_forms: list[dict[str, list[str]]] = []

    def _google(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/token":
            self.token_forms.append(parse_qs(request.content.decode()))
            claims = json.dumps({"email": "person@example.com"}).encode()
            body = {
                "access_token": "access-token-value",
                "refresh_token": "refresh-token-value",
                "expires_in": 3600,
                "id_token": f"e30.{base64.urlsafe_b64encode(claims).decode()}.sig",
            }
            return httpx2.Response(200, json=body)
        return httpx2.Response(200, json={"items": [{"id": "primary", "primary": True}]})

    def make_provider(self, vendor: VendorDeclaration) -> CalendarProvider:
        client = httpx2.Client(transport=httpx2.MockTransport(self._google))
        return GoogleCalendar(
            client,
            self.secrets,
            lambda: self.now,
            sleep=lambda _s: None,
            builtins=self.builtins,
        )

    def service(self) -> CalendarAccountService:
        return CalendarAccountService(
            ProviderRegistry([GOOGLE]),
            self.store,
            self.secrets,
            self.vault,
            self.opener,
            self.make_provider,
            self.notifier,
            lambda: self.now,
            self.trigger,
            listener_factory=self.listener_factory,
            start_worker=self.start_worker,
            builtins=self.builtins,
        )


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = opened(tmp_path)
    yield database
    database.close()


def test_a_bundle_after_a_builtin_sign_in_and_refresh_holds_no_builtin_value(
    tmp_path: Path, db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="httpx2")  # logging set up elsewhere quietens it
    redactor = Redactor()
    h = GoogleHarness(db, redactor)
    service = h.service()

    session = service.begin_sign_in("google", {}, use_own_registration=False)
    assert h.listeners[-1].callback(state_of(session.url), code="the-code")
    h.run()
    account = service.sign_in_status(session.id).account
    assert account is not None
    h.now += timedelta(hours=2)
    service.calendars(account.id)

    assert [f["grant_type"] for f in h.token_forms] == [["authorization_code"], ["refresh_token"]]
    assert all(f["client_secret"] == [FAKE_GOOGLE_SECRET] for f in h.token_forms)
    logging.getLogger("scribe.test").info("sent %s to Google", FAKE_GOOGLE_SECRET)

    logs = tmp_path / "logs"
    logs.mkdir()
    formatter = logging.Formatter(FORMAT)  # not redacting: that is left to the export
    lines = [formatter.format(record) for record in caplog.records]
    (logs / "core.log").write_text("\n".join(lines) + "\n", "utf-8")
    bundle = tmp_path / "bundle.zip"
    export_bundle(logs, bundle, {"version": "0.0.0"}, redactor, tmp_path / "home")

    with zipfile.ZipFile(bundle) as archive:
        members = {name: archive.read(name).decode() for name in archive.namelist()}
    # The flow's own entry got through the export, so the checks below look at real log lines.
    flow_entry = r" INFO scribe\.core\.calendar_sign_in Calendar sign-in \S+ ended: done\."
    assert re.search(flow_entry, members["logs/core.log"])
    for value in (FAKE_MS_CLIENT_ID, FAKE_GOOGLE_CLIENT_ID, FAKE_GOOGLE_SECRET):
        assert not [name for name, text in members.items() if value in text]
    assert REDACTED in members["logs/core.log"]
