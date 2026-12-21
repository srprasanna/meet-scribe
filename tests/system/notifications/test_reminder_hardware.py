"""One four-button reminder through the real sender on this desktop. Skipped by default.

    uv run pytest -m hardware tests/system/notifications/test_reminder_hardware.py -s

Shows a notification shaped like a meeting reminder (Record, Join & record, Snooze, Skip). The
text holds no link and no token. The test passes once the sender accepts it; what the tester
sees (how many buttons, what a click does) is recorded by hand, see the reminder section of
docs/notifications-manual-test.md. The test waits up to 60 s for a click and prints which
action id came back; it does not fail if nothing is clicked.
"""

import sys
import threading

import pytest

from scribe.core.ports import Notification, NotificationAction
from scribe.system.notifications import default_sender

pytestmark = pytest.mark.hardware

WAIT_S = 60.0

ACTIONS = (
    NotificationAction("record", "Record"),
    NotificationAction("join-record", "Join & record"),
    NotificationAction("snooze", "Snooze"),
    NotificationAction("skip", "Skip"),
)


def test_four_action_reminder_through_the_real_sender(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sender = default_sender("nsis" if sys.platform == "win32" else "unknown")
    try:
        caps = sender.capabilities()
        if not caps.available:
            pytest.skip(f"No native notifications here: {caps.reason}")
        if not caps.actions:
            pytest.skip(
                "The notification server reports no action support (the app shows a banner)"
            )

        clicked: list[tuple[str, str | None]] = []
        seen = threading.Event()

        def on_activation(notification_id: str, action_id: str | None) -> None:
            clicked.append((notification_id, action_id))
            seen.set()

        sender.set_activation_handler(on_activation)
        reminder = Notification("hw-reminder-1", "Weekly sync", "Starts in 2 minutes", ACTIONS)
        result = sender.send(reminder)

        with capsys.disabled():
            print(
                "\n[Reminder] A notification titled 'Weekly sync' should be showing. Count its "
                "buttons (expected: Record, Join & record, Snooze, Skip), then click one or "
                f"the body. Waiting up to {WAIT_S:.0f} s...",
                flush=True,
            )
            seen.wait(WAIT_S)
            if clicked:
                print(f"[Reminder] Activation received: {clicked[0][1] or 'body click'}")
            else:
                print("[Reminder] No click within the time limit (fine).")
        assert result == "sent"
    finally:
        sender.close()
