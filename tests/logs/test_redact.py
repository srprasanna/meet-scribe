import base64
import json
import logging
import re
import urllib.parse
from collections.abc import Iterator
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from scribe.logs.redact import REDACTOR, Redactor, private
from scribe.logs.setup import setup_logging

SECRET = 'k3y"with\\odd/chars+=='


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    level, raise_exceptions = root.level, logging.raiseExceptions
    yield
    root.setLevel(level)
    logging.raiseExceptions = raise_exceptions


@pytest.mark.parametrize(
    "form", [SECRET, repr(SECRET), json.dumps(SECRET), urllib.parse.quote(SECRET, safe="")]
)
def test_registered_secret_removed_in_any_form(form: str) -> None:  # Review Focus 4
    r = Redactor()
    r.add_secret(SECRET)
    out = r.redact(f"vendor said {form} is bad", logging.DEBUG)
    assert "k3y" not in out
    assert out.startswith("vendor said ") and out.endswith(" is bad")


@pytest.mark.parametrize(
    "form",
    [
        repr(repr(SECRET)),
        json.dumps({"error": json.dumps({"key": SECRET})}),
        repr(json.dumps(SECRET)),
        repr(SECRET.encode()),
        repr(SECRET + "'"),  # both kinds of quote: repr escapes the single one
        json.dumps(SECRET).replace("/", "\\/"),
        urllib.parse.quote(SECRET),
        urllib.parse.quote_plus(SECRET),
        re.sub("%..", lambda m: m[0].lower(), urllib.parse.quote(SECRET, safe="")),
        urllib.parse.quote(urllib.parse.quote(SECRET, safe=""), safe=""),
    ],
)
def test_registered_secret_removed_when_escaped_again(form: str) -> None:
    r = Redactor()
    r.add_secret(SECRET)
    assert "k3y" not in r.redact(f"vendor said {form} is bad", logging.DEBUG)


def test_each_line_of_a_multi_line_secret_is_removed() -> None:
    r = Redactor()
    r.add_secret("-----BEGIN KEY-----\nMIIEvQIBADANBgkq\nhkiG9w0BAQEFAASC\n-----END KEY-----\n")
    out = r.redact("bad line: hkiG9w0BAQEFAASC", logging.DEBUG)
    assert "hkiG9w0BAQEFAASC" not in out


def test_a_longer_secret_is_removed_whole_when_a_shorter_one_is_part_of_it() -> None:
    r = Redactor()
    r.add_secret("abcd1234")
    r.add_secret("abcd1234-the-rest")
    assert "the-rest" not in r.redact("got abcd1234-the-rest", logging.DEBUG)


def test_very_short_secrets_are_ignored() -> None:
    r = Redactor()
    r.add_secret("abc")
    r.add_secret("")
    assert r.redact("abc stays", logging.DEBUG) == "abc stays"


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer abcdef123456",
        "api_key=abcdef123456",
        "sk-abcdef123456",
        "{'Authorization': 'Bearer abcdef123456'}",
        "[(b'authorization', b'Bearer abcdef123456')]",
        "Authorization: Basic abcdef123456",
        "Authorization: abcdef123456",
        '{"api_key": "abcdef123456"}',
        '{\\"api_key\\": \\"abcdef123456\\"}',
        "xi-api-key: abcdef123456",
        "GET https://vendor.test/v1?key=abcdef123456&x=1",
        "access_token=abcdef123456",
        "'refresh_token': 'abcdef123456'",
        "client_secret=abcdef123456",
        "password: abcdef123456",
        "Incorrect API key provided: sk-proj-abcdef123456",
        "bad\\nsk-abcdef123456",
        "q=%3Dsk-abcdef123456",
        "AIzaabcdef123456abcdef123456",
        "ya29.abcdef123456",
        "eyJhbGciOiJIUzI1NiJ9.abcdef123456.sig",
        "ghp_abcdef123456abcdef123456",
    ],
)
def test_key_patterns(text: str) -> None:
    assert "abcdef123456" not in Redactor().redact(text, logging.DEBUG)


def test_the_visible_tail_of_a_vendor_masked_key_is_removed() -> None:
    out = Redactor().redact("provided: sk-proj-abcd********wxyz.", logging.DEBUG)
    assert "wxyz" not in out


@pytest.mark.parametrize(
    "text",
    ["task-scheduler-started", "Authorization failed for the provider", "max_tokens=4096"],
)
def test_ordinary_messages_are_left_alone(text: str) -> None:
    assert Redactor().redact(text, logging.INFO) == text


def test_meeting_paths_hidden_at_info_only(tmp_path: Path) -> None:
    r = Redactor()
    r.set_private_root(tmp_path / "files")
    msg = f"failed: {tmp_path / 'files' / 'standup.flac'}"
    assert "standup" not in r.redact(msg, logging.INFO)
    assert "standup" in r.redact(msg, logging.DEBUG)


@pytest.mark.parametrize(
    "root",
    [
        PureWindowsPath(r"C:\Users\Jos\u00e9 O'Neil\Meet Scribe\files"),
        PurePosixPath("/home/jos\u00e9 o'neil/meet scribe/files"),
    ],
)
@pytest.mark.parametrize("name", ["Weekly standup.flac", "Bob's standup.flac", "q3/standup.flac"])
def test_meeting_paths_are_hidden_however_they_are_written(
    root: PureWindowsPath | PurePosixPath, name: str
) -> None:
    r = Redactor()
    r.set_private_root(Path(str(root)))
    path = f"{root}{'\\' if isinstance(root, PureWindowsPath) else '/'}{name}"
    forms = [
        path,
        path.replace("\\", "/"),
        path.replace("/", "\\"),
        path.replace("\\", "\\\\"),
        repr(path),
        repr(repr(path)),
        json.dumps(path),
        urllib.parse.quote(path, safe=""),
        urllib.parse.quote(path.replace("\\", "/")),
        str(FileNotFoundError(2, "No such file", path)),
        path.upper() if isinstance(root, PureWindowsPath) else path,
    ]
    for form in forms:
        out = r.redact(f"could not open {form}", logging.WARNING)
        assert "standup" not in out.lower(), form
        assert out.startswith("could not open ")


def test_text_around_a_quoted_path_and_on_other_lines_is_kept(tmp_path: Path) -> None:
    r = Redactor()
    r.set_private_root(tmp_path / "files")
    path = str(tmp_path / "files" / "a b.flac")
    out = r.redact(f"open {path!r} was refused\nretrying", logging.ERROR)
    assert out == "open '<meeting file>' was refused\nretrying"


def test_a_cut_off_quoted_path_does_not_end_at_an_apostrophe(tmp_path: Path) -> None:
    r = Redactor()
    r.set_private_root(tmp_path / "files")
    out = r.redact(f"open '{tmp_path / 'files' / "Bob's standup"}", logging.ERROR)
    assert out == "open '<meeting file>"


def test_the_files_folder_itself_and_its_neighbours_are_not_meeting_paths(tmp_path: Path) -> None:
    r = Redactor()
    r.set_private_root(tmp_path / "files")
    msg = f"using {tmp_path / 'files'} and {tmp_path / 'files-readme.txt'}"
    assert r.redact(msg, logging.INFO) == msg


def _logged(tmp_path: Path) -> str:
    return (tmp_path / "core.log").read_text("utf-8")


@pytest.mark.parametrize(
    "level", [logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL]
)
def test_no_secret_is_written_at_any_level(tmp_path: Path, level: int) -> None:
    r = Redactor()
    r.add_secret(SECRET)
    h = setup_logging(tmp_path, r)
    logging.getLogger().setLevel(logging.DEBUG)
    logging.getLogger(f"t.{SECRET}").log(level, "%s %r %s", SECRET, {"k": SECRET}, "end")
    h.close()
    text = _logged(tmp_path)
    assert "end" in text and "k3y" not in text


def test_traceback_is_redacted(tmp_path: Path) -> None:
    r = Redactor()
    r.add_secret("topsecretvalue")
    r.set_private_root(tmp_path / "files")
    h = setup_logging(tmp_path, r)
    # Built here so that the source lines the traceback quotes do not hold the name.
    meeting = tmp_path / "files" / "-".join(["weekly", "sync.flac"])
    try:
        try:
            open(meeting)  # noqa: SIM115
        except OSError as error:
            raise RuntimeError("bad key topsecretvalue") from error
    except RuntimeError:
        logging.getLogger("t").exception("boom", stack_info=True)
    h.close()
    text = _logged(tmp_path)
    assert "RuntimeError: bad key" in text and "FileNotFoundError" in text
    assert "topsecretvalue" not in text and "weekly-sync" not in text


def test_a_traceback_already_formatted_by_another_handler_is_redacted(tmp_path: Path) -> None:
    r = Redactor()
    r.add_secret("topsecretvalue")
    h = setup_logging(tmp_path, r)
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "boom", None, None)
    record.exc_text = "RuntimeError: topsecretvalue"
    logging.getLogger().handle(record)
    h.close()
    assert "RuntimeError" in _logged(tmp_path) and "topsecretvalue" not in _logged(tmp_path)


def test_reopened_log_is_still_redacted(tmp_path: Path) -> None:
    r = Redactor()
    r.add_secret("topsecretvalue")
    h = setup_logging(tmp_path, r)
    h.reopen()
    logging.getLogger("t").warning("topsecretvalue")
    h.close()
    assert "topsecretvalue" not in _logged(tmp_path)


def test_the_shared_redactor_is_the_default(tmp_path: Path) -> None:
    secret = base64.b64encode(b"only-for-the-default-test").decode()
    REDACTOR.add_secret(secret)
    h = setup_logging(tmp_path)
    logging.getLogger("t").warning("value %s", secret)
    h.close()
    assert secret not in _logged(tmp_path)


def test_private_values_never_print() -> None:
    value = private("we should ship friday")
    assert f"{value}" == "<private>"
    assert str(value) == repr(value) == "<private>"
    assert f"{value!r} {value:>12}" == "<private>    <private>"
    assert "%s %r" % (value, [value]) == "<private> [<private>]"  # noqa: UP031
    assert not hasattr(value, "__dict__")
