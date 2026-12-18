"""The recordings hold no real data, and the sanitiser/scanner the recorder relies on work.

Everything here is synthetic: the "real-looking" values are made up for the negative controls.
"""

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from tests.providers.calendar.recording_hygiene import (
    RECORDINGS_ROOT,
    RecordingRefused,
    Sanitiser,
    scan_recordings,
    scan_text,
    write_recordings,
)

FAKE_ADDRESS = "jane.roe@corp-fake.test"
FAKE_TOKEN = "Zk9qQm1xV3JkTnB4U2hZdEx2MEFjRGVGZ0hpSmtMbU5vUHFSc1R1"
FAKE_HEX = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def _b64(value: dict[str, Any]) -> str:
    raw = json.dumps(value).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


FAKE_JWT = f"{_b64({'alg': 'RS256'})}.{_b64({'email': FAKE_ADDRESS})}.c2lnbmF0dXJlLWJ5dGVz"


def _kinds(text: str) -> set[str]:
    return {finding.kind for finding in scan_text(text)}


# --- The recordings themselves (Step 3) ---


def test_recordings_hold_no_real_data() -> None:
    files = sorted(RECORDINGS_ROOT.glob("*/*.json"))
    assert len(files) >= 30, "the scan found too few recordings; is the folder right?"
    assert scan_recordings(RECORDINGS_ROOT) == []


# --- The scanner: negative controls ---


def test_scanner_flags_a_real_looking_address() -> None:
    assert _kinds(f'{{"mail": "{FAKE_ADDRESS}"}}') == {"address"}


@pytest.mark.parametrize(
    "address",
    [
        "someone@example.org",
        "someone@gmail.com",
        "someone@sub.example.com",
        "k3j4h5k3j4h5@google.com",
        "someone@evil-example.com",
    ],
)
def test_scanner_keeps_the_address_rule_tight(address: str) -> None:
    assert _kinds(address) == {"address"}


@pytest.mark.parametrize(
    "address",
    [
        "person@example.com",
        "x@example.invalid",
        "team@group.calendar.example.invalid",
        "person@example.onmicrosoft.com",
        "keepevent1@google.com",
        "synthetic-ical-3@google.com",
    ],
)
def test_scanner_allows_the_synthetic_addresses(address: str) -> None:
    assert scan_text(address) == []


def test_scanner_flags_a_jwt() -> None:
    assert "jwt" in _kinds(f'{{"id_token": "{FAKE_JWT}"}}')


def test_scanner_flags_a_jwt_even_when_its_payload_is_clean() -> None:
    clean = f"{_b64({'alg': 'RS256'})}.{_b64({'sub': 'x'})}.c2lnbmF0dXJlLWJ5dGVz"
    assert "jwt" in _kinds(clean)


def test_scanner_allows_the_synthetic_jwt_only() -> None:
    assert scan_text(Sanitiser().id_token()) == []
    dirty = Sanitiser().id_token().rsplit(".", 1)[0] + ".c2lnbmF0dXJlLWJ5dGVz"
    assert "jwt" in _kinds(dirty)
    leaky_payload = f"{_b64({'alg': 'none'})}.{_b64({'email': FAKE_ADDRESS})}.synthetic-signature"
    assert "jwt" in _kinds(leaky_payload)


@pytest.mark.parametrize("token", [FAKE_TOKEN, FAKE_HEX, "AAMkAGI2NGVhZTVl" * 4 + "="])
def test_scanner_flags_a_long_token(token: str) -> None:
    assert _kinds(f'{{"access_token": "{token}"}}') == {"token"}


def test_scanner_flags_a_real_looking_guid_but_not_the_placeholders() -> None:
    assert _kinds("3f2504e0-4f89-41d3-9a0c-0305e82c3301") == {"token"}
    assert scan_text("00000000-0000-4000-8000-000000000002") == []


def test_scanner_allows_the_placeholders() -> None:
    assert scan_text("synthetic-opaque-1 synthetic-refresh-token-for-the-sign-in-case-12") == []
    assert scan_text("ms-vendor-text-that-must-not-surface") == []


def test_scanner_findings_never_hold_the_value() -> None:
    findings = scan_text(f"{FAKE_ADDRESS} {FAKE_TOKEN} {FAKE_JWT}")
    assert {f.kind for f in findings} == {"address", "token", "jwt"}
    assert FAKE_ADDRESS not in repr(findings)
    assert FAKE_TOKEN not in repr(findings)


def test_scan_recordings_reports_file_and_kind_without_the_value(tmp_path: Path) -> None:
    (tmp_path / "google").mkdir()
    (tmp_path / "google" / "bad.json").write_text(json.dumps({"mail": FAKE_ADDRESS}))
    (tmp_path / "google" / "ok.json").write_text(json.dumps({"mail": "person@example.com"}))
    problems = scan_recordings(tmp_path)
    assert len(problems) == 1
    assert problems[0].startswith("google/bad.json: address")
    assert FAKE_ADDRESS not in problems[0]


# --- The sanitiser ---

DIRTY_MS: dict[str, Any] = {
    "@odata.context": "https://graph.microsoft.com/v1.0/$metadata#Collection(event)",
    "value": [
        {
            "@odata.etag": 'W/"' + FAKE_TOKEN + '"',
            "id": FAKE_TOKEN,
            "subject": "Quarterly numbers with Jane",
            "iCalUId": "040000008200E00074C5B7101A82E008" + FAKE_HEX,
            "organizer": {"emailAddress": {"name": "Jane Roe", "address": FAKE_ADDRESS}},
            "attendees": [
                {"emailAddress": {"name": "Bob Fake", "address": "bob@corp-fake.test"}},
            ],
            "location": {"displayName": "Room 12, 3 Fake Street"},
            "body": {"contentType": "html", "content": f"<p>Call {FAKE_ADDRESS}</p>"},
            "onlineMeeting": {
                "joinUrl": "https://teams.microsoft.com/l/meetup-join/19%3a" + FAKE_TOKEN
            },
            "tenant": "3f2504e0-4f89-41d3-9a0c-0305e82c3301",
        }
    ],
    "@odata.nextLink": (
        "https://graph.microsoft.com/v1.0/me/calendars/" + FAKE_TOKEN + "="
        "/calendarView/delta?$skiptoken=" + FAKE_HEX
    ),
    "@odata.deltaLink": (
        "https://graph.microsoft.com/v1.0/me/calendars/" + FAKE_TOKEN + "="
        "/calendarView/delta?$deltatoken=" + FAKE_HEX
    ),
}

DIRTY_GOOGLE: dict[str, Any] = {
    "kind": "calendar#events",
    "summary": "Jane's private calendar",
    "items": [
        {
            "id": FAKE_TOKEN[:26].lower(),
            "iCalUID": FAKE_TOKEN[:26].lower() + "@google.com",
            "summary": "Salary review",
            "htmlLink": "https://www.google.com/calendar/event?eid=" + FAKE_TOKEN,
            "hangoutLink": "https://meet.google.com/xyz-wxyz-xyz",
            "creator": {"email": FAKE_ADDRESS, "displayName": "Jane Roe"},
            "conferenceData": {
                "entryPoints": [
                    {"entryPointType": "video", "uri": "https://meet.google.com/xyz-wxyz-xyz"},
                    {"entryPointType": "phone", "uri": "tel:+15551234567", "pin": "1234567"},
                ]
            },
        }
    ],
    "nextPageToken": FAKE_TOKEN,
    "nextSyncToken": FAKE_HEX,
}

DIRTY_TOKEN: dict[str, Any] = {
    "access_token": FAKE_JWT,
    "refresh_token": FAKE_TOKEN,
    "id_token": FAKE_JWT,
    "expires_in": 3599,
    "token_type": "Bearer",
}


@pytest.mark.parametrize("dirty", [DIRTY_MS, DIRTY_GOOGLE, DIRTY_TOKEN], ids=["ms", "g", "token"])
def test_sanitised_output_passes_the_scan(dirty: dict[str, Any]) -> None:
    clean = Sanitiser().sanitise(dirty)
    text = json.dumps(clean)
    assert scan_text(text) == []
    for real in (FAKE_ADDRESS, FAKE_TOKEN, FAKE_HEX, "Jane", "Salary", "corp-fake", "Fake Street"):
        assert real not in text


def test_sanitiser_replaces_addresses_names_and_titles() -> None:
    clean = Sanitiser().sanitise(DIRTY_MS)
    event = clean["value"][0]
    assert event["organizer"]["emailAddress"]["address"].endswith("@example.com")
    assert event["attendees"][0]["emailAddress"]["address"].endswith("@example.com")
    assert (
        event["organizer"]["emailAddress"]["address"]
        != (event["attendees"][0]["emailAddress"]["address"])
    )
    assert event["subject"].startswith("Synthetic")
    assert event["organizer"]["emailAddress"]["name"].startswith("Example")
    assert event["body"]["content"] == "Synthetic description"
    assert event["tenant"].startswith("00000000-0000-4000-8000-")


def test_sanitiser_replaces_tokens_and_position_links() -> None:
    clean = Sanitiser().sanitise(DIRTY_GOOGLE)
    assert clean["nextPageToken"].startswith("synthetic-page-")
    assert clean["nextSyncToken"].startswith("synthetic-sync-")
    ms = Sanitiser().sanitise(DIRTY_MS)
    assert ms["@odata.deltaLink"].startswith("https://graph.microsoft.com/v1.0/me/calendars/")
    assert "/calendarView/delta?$deltatoken=synthetic-token-" in ms["@odata.deltaLink"]
    assert "$skiptoken=synthetic-page-" in ms["@odata.nextLink"]
    token = Sanitiser().sanitise(DIRTY_TOKEN)
    assert token["refresh_token"].startswith("synthetic-refresh-")
    assert token["access_token"].startswith("synthetic-access-")
    assert token["id_token"] == Sanitiser().id_token()
    assert token["expires_in"] == 3599


def test_sanitiser_keeps_the_platform_of_a_join_link_and_drops_its_secrets() -> None:
    google = Sanitiser().sanitise(DIRTY_GOOGLE)["items"][0]
    assert google["hangoutLink"].startswith("https://meet.google.com/")
    assert "xyz-wxyz-xyz" not in json.dumps(google)
    assert google["conferenceData"]["entryPoints"][1]["uri"] == "tel:+10000000000"
    assert google["conferenceData"]["entryPoints"][1]["pin"].startswith("synthetic-")
    assert google["htmlLink"].startswith("https://links.example.invalid/")
    teams = Sanitiser().sanitise(DIRTY_MS)["value"][0]["onlineMeeting"]["joinUrl"]
    assert teams.startswith("https://teams.microsoft.com/")
    assert FAKE_TOKEN not in teams


def test_sanitiser_is_stable_and_distinguishes_values() -> None:
    sanitiser = Sanitiser()
    first = sanitiser.sanitise({"a": FAKE_ADDRESS, "b": "other@corp-fake.test", "c": FAKE_ADDRESS})
    assert first["a"] == first["c"]
    assert first["a"] != first["b"]
    assert Sanitiser().sanitise({"a": FAKE_ADDRESS}) == {"a": first["a"]}


def test_sanitiser_leaves_already_synthetic_recordings_alone() -> None:
    for path in sorted(RECORDINGS_ROOT.glob("*/*.json")):
        body = json.loads(path.read_text())["body"]
        assert scan_text(json.dumps(Sanitiser().sanitise(body))) == [], path.name


def test_sanitiser_does_not_mutate_its_input() -> None:
    before = json.dumps(DIRTY_MS)
    Sanitiser().sanitise(DIRTY_MS)
    assert json.dumps(DIRTY_MS) == before


# --- Writing ---


def _recording(body: dict[str, Any]) -> dict[str, Any]:
    return {"status": 200, "headers": {}, "body": body}


def test_write_recordings_writes_the_same_format(tmp_path: Path) -> None:
    written = write_recordings(tmp_path, "google", {"calendars": _recording({"items": []})})
    assert written == [tmp_path / "google" / "calendars.json"]
    assert json.loads(written[0].read_text()) == _recording({"items": []})


def test_write_recordings_refuses_dirty_data_and_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(RecordingRefused) as refused:
        write_recordings(
            tmp_path,
            "google",
            {"clean": _recording({"a": 1}), "dirty": _recording({"mail": FAKE_ADDRESS})},
        )
    assert FAKE_ADDRESS not in str(refused.value)
    assert list(tmp_path.rglob("*.json")) == []


@pytest.mark.parametrize("name", ["../escape", "a/b", "", "Upper", "x.json", ".."])
def test_write_recordings_never_leaves_the_recordings_folder(tmp_path: Path, name: str) -> None:
    root = tmp_path / "recordings"
    with pytest.raises(RecordingRefused):
        write_recordings(root, "google", {name: _recording({})})
    assert list(tmp_path.rglob("*.json")) == []


def test_write_recordings_refuses_an_unknown_vendor(tmp_path: Path) -> None:
    with pytest.raises(RecordingRefused):
        write_recordings(tmp_path, "../elsewhere", {"x": _recording({})})
    assert list(tmp_path.rglob("*.json")) == []
