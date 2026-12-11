"""The diagnostics bundle: recent logs and system facts, for sending to a developer.

Nothing secret or revealing may be in it, so every line is redacted again, entries below INFO are
left out, and the home folder and data folder paths are replaced. Nothing here uses the network.
"""

import contextlib
import json
import logging
import os
import re
import stat
import zipfile
from collections.abc import Mapping
from pathlib import Path

from scribe.logs.redact import Redactor, _forms, _longest_first  # pyright: ignore[reportPrivateUsage]
from scribe.storage.backup import _create_partial, is_inside  # pyright: ignore[reportPrivateUsage]

HOME = "<home>"
DATA = "<data>"
MAX_FILE_BYTES = 5_000_000  # the end of a longer file is kept
MAX_TOTAL_BYTES = 20_000_000
MAX_FILES = 30
MAX_INFO_VALUE = 500

# "x.log", and the core's rotated "core.log.1".
_LOG_NAME = re.compile(r"\.log(\.\d+)?$")
_KEPT_LEVELS = frozenset({"INFO", "WARN", "WARNING", "ERROR", "CRITICAL", "FATAL"})
# Core: `2026-12-10 09:00:00,123 INFO name message`
_CORE_LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[,.]\d+ (\S+) ")
# Shell: `[2026-12-10][09:00:00][target][INFO] message`
_SHELL_LINE = re.compile(r"^\[\d{4}-\d\d-\d\d\]\[\d\d:\d\d:\d\d\]\[[^\]\r\n]*\]\[([^\]\r\n]*)\]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SEPARATOR = r"(?:[\\/]|%2[fF]|%5[cC])+"


def _folder_pattern(folder: Path) -> re.Pattern[str] | None:
    """Matches the folder however it is written: separators, letter case, URL, JSON and HTML
    escapes. Hiding too much is better than hiding too little. None for a folder with no name.
    """
    text = str(folder)
    names = [part for part in re.split(r"[\\/]+", text) if part]
    if not folder.is_absolute() or not names:
        return None
    parts = ["(?:" + "|".join(map(re.escape, _longest_first(_forms(part)))) + ")" for part in names]
    lead = _SEPARATOR if text.startswith(("/", "\\")) else ""
    # Not followed by more of a name, so that "/home/ab" is not found in "/home/abc".
    return re.compile(f"{lead}{_SEPARATOR.join(parts)}(?!\\w)", re.IGNORECASE)


class _Scrubber:
    def __init__(self, redactor: Redactor, home: Path, data_dir: Path | None) -> None:
        self._redactor = redactor
        # The data folder first: it is usually inside the home folder.
        folders = [(data_dir, DATA)] if data_dir else []
        folders.append((home, HOME))
        self._folders = [
            (pattern, placeholder)
            for folder, placeholder in folders
            if (pattern := _folder_pattern(folder))
        ]

    def __call__(self, text: str) -> str:
        # The redactor first: it finds meeting folders by their full paths.
        text = self._redactor.redact(text, logging.INFO)
        for pattern, placeholder in self._folders:
            text = pattern.sub(placeholder, text)
        return text


def _keep_entries(text: str, scrub: _Scrubber) -> str:
    """Entries of INFO and above, redacted. A line without a level belongs to the entry before it
    (a traceback), and one before any entry (the cut start of a long file) is dropped: it cannot be
    known to be safe.
    """
    kept: list[str] = []
    keeping = False
    for line in text.split("\n"):
        line = line.removesuffix("\r")
        header = _CORE_LINE.match(line) or _SHELL_LINE.match(line)
        if header:
            keeping = header.group(1) in _KEPT_LEVELS
        if keeping:
            kept.append(scrub(line))
    return "".join(line + "\n" for line in kept)


def _read_tail(path: Path, limit: int) -> bytes | None:
    """The end of a regular file inside the logs folder, None for anything else (a link)."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as file:
        size = os.fstat(file.fileno()).st_size  # the live log may have grown since lstat
        file.seek(max(0, size - limit))
        return file.read(limit)


def _log_files(logs_dir: Path) -> list[Path]:
    found: list[tuple[float, Path]] = []
    for path in logs_dir.iterdir():
        if not _LOG_NAME.search(path.name):
            continue
        with contextlib.suppress(OSError):
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                found.append((info.st_mtime, path))
    found.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    return [path for _, path in found[:MAX_FILES]]


def _info_json(info: Mapping[str, str], scrub: _Scrubber) -> str:
    clean = {
        key: scrub(_CONTROL.sub(" ", str(value))[:MAX_INFO_VALUE]) for key, value in info.items()
    }
    return json.dumps(clean, indent=2, ensure_ascii=True) + "\n"


def _check_destination(logs_dir: Path, destination: Path, data_dir: Path | None) -> None:
    if "\0" in str(destination) or not destination.is_absolute():
        raise OSError("The destination must be a full path.")
    # By what the file system says, so that links and letter case do not get past it.
    folders = [logs_dir] + ([data_dir] if data_dir else [])
    if is_inside((destination,), folders):
        raise OSError("The bundle cannot be saved in the data folder.")


def export_bundle(
    logs_dir: Path,
    destination: Path,
    info: Mapping[str, str],
    redactor: Redactor,
    home: Path,
    data_dir: Path | None = None,
) -> None:
    """Writes a zip holding `info.json` and the INFO-and-above entries of the logs to `destination`.

    Raises `OSError`; then neither `destination` nor a partial file is left.
    """
    _check_destination(logs_dir, destination, data_dir)
    scrub = _Scrubber(redactor, home, data_dir)
    partial, out = _create_partial(destination)  # never one that is already there
    try:
        with out, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("info.json", _info_json(info, scrub))
            budget = MAX_TOTAL_BYTES
            for path in _log_files(logs_dir):
                try:
                    raw = _read_tail(path, min(MAX_FILE_BYTES, budget))
                except OSError:
                    continue  # one unreadable log is not a reason to export nothing
                if raw is None:
                    continue
                budget -= len(raw)
                text = _keep_entries(raw.decode("utf-8", errors="replace"), scrub)
                bundle.writestr(f"logs/{path.name}", text)
                if budget <= 0:
                    break
        os.replace(partial, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
