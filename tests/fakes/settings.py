"""In-memory `SettingsStore`. Values go through JSON, as they do in the database."""

import json
from typing import Any


class FakeSettings:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, key: str) -> Any | None:
        value = self.items.get(key)
        return None if value is None else json.loads(value)

    def set(self, key: str, value: Any) -> None:
        self.items[key] = json.dumps(value, allow_nan=False)

    def delete(self, key: str) -> None:
        self.items.pop(key, None)
