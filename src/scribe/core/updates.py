"""The user's choice about automatic update checks, which the update policy will build on."""

from scribe.core.ports import SettingsStore

_KEY = "updates.auto_check"


class UpdateSettings:
    def __init__(self, settings: SettingsStore) -> None:
        self._settings = settings

    @property
    def auto_check(self) -> bool:
        """On unless the user turned it off. Raises `DataUnavailable`."""
        return self._settings.get(_KEY) is not False

    def set_auto_check(self, enabled: bool) -> None:
        self._settings.set(_KEY, enabled)
