"""The kinds of notification the user can turn off one by one."""

from dataclasses import dataclass


@dataclass(frozen=True)
class NotificationCategory:
    id: str
    label: str
    default: bool = True


BUILTIN_CATEGORIES = (
    NotificationCategory("updates", "Updates"),
    NotificationCategory("reminders", "Reminders"),
)
