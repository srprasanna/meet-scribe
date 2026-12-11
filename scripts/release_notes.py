"""Print the CHANGELOG.md section for a release version.

Usage: python scripts/release_notes.py <version> [--file CHANGELOG.md]

The release workflow passes the tag without its leading "v". Exits 1 with a message on stderr
when the section is missing or empty.

Heading forms that match version 0.1.0 (the version must be followed by the end of the line,
"]" or " - <date or text>"):
    ## 0.1.0
    ## 0.1.0 - 2026-12-11
    ## [0.1.0]
    ## [0.1.0] - 2026-12-11
"""

import argparse
import re
import sys
from pathlib import Path

DEFAULT_FILE = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def release_notes(changelog: str, version: str) -> str:
    """Return the body under the `## <version>` heading, up to the next `## ` heading."""
    heading = re.compile(rf"##[ \t]+\[?{re.escape(version)}\]?(?:[ \t]*|[ \t]+-.*)")
    lines = changelog.splitlines()  # also handles CRLF
    start = next((i for i, line in enumerate(lines) if heading.fullmatch(line.rstrip())), None)
    if start is None:
        raise ValueError(f"CHANGELOG.md has no section for version {version}")
    body: list[str] = []
    for line in lines[start + 1 :]:
        if re.match(r"##[ \t]", line):
            break
        body.append(line)
    text = "\n".join(body).strip()
    if not text:
        raise ValueError(f"The CHANGELOG.md section for version {version} is empty")
    return text


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Print the CHANGELOG.md section for a release version."
    )
    parser.add_argument("version", help="version without the leading v, e.g. 0.1.0")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    args = parser.parse_args(argv)
    try:
        notes = release_notes(args.file.read_text(encoding="utf-8"), args.version)
    except (OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write((notes + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
