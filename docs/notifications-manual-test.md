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
