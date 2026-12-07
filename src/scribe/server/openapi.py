"""Writes the sidecar's OpenAPI schema; the UI generates its TS types from it (pnpm gen:api)."""

import json
import sys
from pathlib import Path

from scribe.server.app import create_app


def main(out: str = "build/openapi.json") -> None:
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(create_app(token="unused").openapi(), indent=2) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
