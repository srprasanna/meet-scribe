# Notifications: manual test checklist

Automated tests use fakes and never show a real notification. These checks need a real
desktop, so a person runs them before a release that touches notifications. Fill in the
record table at the end; leave a row empty until it has been run.

The `hardware`-marked tests of the real notifiers can be run on the same machines:

    uv run pytest -m hardware tests/system/notifications

They send one real notification each and need a desktop session.

To get a notification to appear, find an update: set `SCRIBE_UPDATE_FEED` to a feed that
offers a newer version than the running build (or use any other notification source the
build has), then wait for the scheduled check or open Settings > Updates.

## Checks

| Id | Setup | Steps | Expected result |
| --- | --- | --- | --- |
| a | Installed NSIS build on Windows 11, notifications allowed | Trigger a notification. Click the Install button. Trigger another and click its body. | A toast appears under the name "Meet Scribe". Install brings the window forward on the Updates page. A body click brings the window forward. |
| b | Windows 11 with notifications turned off for the app (Settings > System > Notifications) | Trigger a notification. | No toast. The in-app notice banner appears with the same message. |
| c | `pnpm dev` build on Windows (not installed) | Trigger a notification. | No toast and no error in the core log. The in-app banner appears with the notification's own title and text. The core log, at debug level, says notifications need the installed app. |
| d | Linux desktop with PipeWire and a notification daemon that supports actions | Trigger a notification. Click Install, then trigger another and click the body. | A notification with an Install button appears. The button and the body each bring the window forward. |
| e | Linux with a daemon that reports no `actions` capability | Trigger a notification that has an action. | No native notification. The in-app banner appears. |
| f | Linux with no notification service running | Trigger a notification. | No native notification and no error. The in-app banner appears. |
| g | Linux: restart the notification daemon while the app runs | Trigger a notification after the restart. | The notification still arrives natively, or the in-app banner appears. It is never lost silently. |

## Reminder notifications (Windows 11, GNOME, KDE)

Meeting reminders (change `add-calendar-and-reminders`, design D7) carry up to four actions:
Record, Join & record, Snooze, Skip. Join & record exists only for a meeting that has a join
link. An "in progress" reminder (meeting started within the last 10 minutes, not ended) has no
Snooze. These checks have not been run on hardware yet; fill in the record table as you go.

Run the marked test on each desktop first, from a desktop session:

    uv run pytest -m hardware tests/system/notifications/test_reminder_hardware.py -s

It sends one four-action reminder-shaped notification titled "Weekly sync" through the real
sender and prints a prompt. It waits 60 s for a click and prints which action came back. It
skips, saying why, when no native sender is available or the server reports no `actions`.
The text holds no link and no token.

For the checks below you need a connected calendar account (or a test calendar) with these
meetings: A has a join link and starts in about 5 minutes; B has no join link, same timing;
C has a join link and started 3 minutes ago and has not ended. Set the lead time (reminder settings,
under Settings) to 2 minutes, or use the lead that fits your timing. Use a build whose default
browser is set. The Join & record button marks the meeting and opens the default browser; no
recording starts anywhere in this version, so "nothing records" is part of every result.

| Id | Setup | Steps | Expected result |
| --- | --- | --- | --- |
| R1 | Windows 11, installed build, notifications allowed | Wait for the reminder for meeting A. | A toast under "Meet Scribe" shows four buttons: Record, Join & record, Snooze, Skip. |
| R2 | GNOME, notification daemon with actions | As R1. | Four buttons are visible. If fewer show, see R12. |
| R3 | KDE Plasma, as R2 | As R1. | Four buttons are visible. If fewer show, see R12. |
| R4 | Any of the above | Wait for the reminder for meeting B (no join link). | Three buttons: Record, Snooze, Skip. No Join & record. |
| R5 | Any of the above | Wait for the reminder for meeting C (in progress). | Three buttons: Record, Join & record, Skip. No Snooze. For an in-progress meeting without a join link: two buttons, Record and Skip. |
| R6 | Any of the above, meeting A | Click Skip. Wait past the start time and a few minutes after. Open the agenda. | No further reminder for A, not even an "in progress" one. The agenda shows A as skipped. |
| R7 | Any of the above, meeting A with the start more than 2 minutes away when the reminder shows | Click Snooze. Note the time. | The reminder shows again about 1 minute later. If the start is less than 1 minute away, it shows again at the start time, never later than it. |
| R8 | Any of the above, meeting A | Click Record. Check the agenda and the system (task manager or `ps`, and the browser). | The agenda marks A "marked for recording". Nothing records, no audio device is opened, and no browser or window opens. |
| R9 | Any of the above, meeting A with a join link | Click Join & record. | The agenda marks A for recording and the default browser opens the meeting link. The app window does not need to come forward. Nothing records. |
| R10 | Any of the above, with the default browser made unlaunchable (Windows: set a default app that no longer exists or block it by policy; Linux: put a failing `xdg-open` first on `PATH`, for example a script that exits 1) | Click Join & record. | The meeting is still marked. The in-app notice "The link did not open" appears in the app. No native toast carries this message. Revert the browser setting afterwards. |
| R11 | Any of the above, meeting A | Click the body of the reminder (not a button). | The app window comes forward on the Agenda page (`/agenda`). Nothing is marked, snoozed or skipped. |
| R12 | GNOME or KDE, where the server advertises `actions` but shows fewer than four buttons | Run R2 or R3 and count the buttons. | Known gap (design D7): record the shell and version, which buttons show, and how the rest are reached (often a menu or only the default click). The in-app banner for the same reminder carries all four actions: confirm that by looking at it in the app (turn native notifications off, or use a server without `actions`, as check e above). |
| R13 | Any of the above | Read the title and body of every reminder, and the in-app banner. | The text is the meeting title and the start time (plus "in progress" where it applies). It holds no link (no `http`, no domain) and no token or long random string. |
| R14 | Any of the above | Turn the "reminders" category off in the notification settings. Wait for a meeting that would be due. | No reminder: no toast and no banner. Turn the category on again afterwards. |

### Record (reminders)

| Check | Who | When | App version | OS, desktop and daemon | Buttons seen | Result and notes |
| --- | --- | --- | --- | --- | --- | --- |
| Marked test | | | | | | |
| R1 | | | | | | |
| R2 | | | | | | |
| R3 | | | | | | |
| R4 | | | | | | |
| R5 | | | | | | |
| R6 | | | | | | |
| R7 | | | | | | |
| R8 | | | | | | |
| R9 | | | | | | |
| R10 | | | | | | |
| R11 | | | | | | |
| R12 | | | | | | |
| R13 | | | | | | |
| R14 | | | | | | |

## Record

| Check | Who | When | App version | OS and daemon | Result and notes |
| --- | --- | --- | --- | --- | --- |
| a | | | | | |
| b | | | | | |
| c | | | | | |
| d | | | | | |
| e | | | | | |
| f | | | | | |
| g | | | | | |
