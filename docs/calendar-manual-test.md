# Calendar: manual test checklist (wake and network)

Automated tests use fakes. These checks use the real operating system, so a person runs them
before a release that touches the wake or network watchers (`src/scribe/system/events/`). Fill
in the record table at the end; leave a row empty until it has been run.

What the app promises (calendar-sync spec): a sync runs within one minute after the device
wakes from sleep or hibernation, and within one minute after the network comes back. Where wake
cannot be reported, a late tick counts as a wake (the clock-gap detector).

## How to run the marked tests

    uv run pytest -m hardware tests/system/test_events_hardware.py -s

`-s` is needed: the tests print prompts to you. There are two tests, one for wake and one for
network. Each starts the platform's real watcher, prints what to do, then waits up to 120 s for
one event. They are skipped by default (`uv run pytest -q`) and skip, saying why, where the
watcher is unavailable. They never print event contents.

Expected output for a pass:

    [Wake] Now put this machine to sleep (suspend), wait about 10 s, then wake it.
    [Wake] Waiting up to 120 s for the event...
    [Wake] Event received.
    .
    [Network] Now turn the network off (Wi-Fi off or unplug the cable), wait about 10 s, ...
    [Network] Waiting up to 120 s for the event...
    [Network] Event received.

Failure is `no wake event within 120 s` (or `no network event ...`). A skip reads
`Wake watcher unavailable here: ...`; on a supported desktop that is a failure of the check, not
a pass: investigate it and record it.

Run the two tests one at a time (`-k power` or `-k network`) when it is easier to suspend the
machine without the second prompt waiting. Over SSH or a remote desktop the session may drop
on suspend; run on the console.

## Gate: Windows sleep and resume

This check **gates the Windows wake claim**. The design (design.md, "Wake and network" and
decision D10) listens for `WM_POWERBROADCAST` / `PBT_APMRESUMEAUTOMATIC` on a hidden
message-only window. Confidence that a message-only window (with no Chromium window involved)
receives that broadcast is about 70%; it has not been seen on real hardware.

- Run W1 and W2 on a real Windows 11 machine (not a VM without S3/modern standby support).
- **If sleep/resume does not fire**, the fallback is `RegisterSuspendResumeNotification` with
  `DEVICE_NOTIFY_CALLBACK` in place of the message-only window. Raise it as a change before
  claiming wake support on Windows.
- Until then, the clock-gap detector still covers wake on Windows: a tick later than
  expected by more than 60 s counts as a wake, so a sync still runs after resume, at worst
  after the next tick instead of at the event. Check W5 to confirm it.

## Checks

| Id | Setup | Steps | Expected result |
| --- | --- | --- | --- |
| W1 | Windows 11, real hardware, signed in on the console | Run the wake test. When prompted, sleep the machine (Start > Power > Sleep), wait 10 s, wake it. | The test prints `Event received.` and passes within 120 s of waking. |
| W2 | As W1 | Run the wake test. When prompted, hibernate (`shutdown /h`), then power on and sign in. | `Event received.` after resume. (The session survives hibernation; if the test process does not, record that.) |
| W3 | Windows 11 with Wi-Fi | Run the network test. When prompted, turn Wi-Fi off, wait 10 s, turn it on. | `Event received.` after the network is back, within 120 s. |
| W4 | Windows 11 with Ethernet or Wi-Fi | Run the network test. When prompted, disable and enable the adapter (Settings > Network & internet > Advanced network settings > Network adapter > Disable/Enable), or unplug and replug the cable. | `Event received.`. Several quick changes give one event, not a flood. |
| W5 | Windows 11, the app installed, signed in to a calendar account | Sleep the machine, wake it. Watch the app's agenda (change an event in the web calendar before waking). | The agenda shows the change within about one minute of waking. If W1 failed, within one tick after waking (clock-gap fallback). |
| W6 | Windows 11 | Run both tests when the machine has no network and no sleep happens (do nothing). | Both fail after 120 s with the no-event message and leave no stray process or thread (the run ends). |
| L1 | Linux, GNOME (Wayland or X11), PipeWire, systemd with `systemd-logind` | Run the wake test. When prompted, suspend (system menu > Suspend, or `systemctl suspend`), wait 10 s, wake it. | `Event received.` after waking. This is `org.freedesktop.login1.Manager.PrepareForSleep(false)`. |
| L2 | Linux, KDE Plasma, PipeWire, systemd-logind | As L1. | As L1. |
| L3 | Linux GNOME or KDE with NetworkManager | Run the network test. When prompted, turn the network off (system menu, or `nmcli networking off`), wait 10 s, turn it on (`nmcli networking on`). | `Event received.` once NetworkManager reports connected (state 60 or higher). |
| L4 | Linux with systemd-networkd and no NetworkManager (a server image with a desktop, or stop NetworkManager and enable `systemd-networkd`) | Run the network test. When prompted, `sudo ip link set <iface> down`, wait 10 s, then `up`. | `Event received.` once `OperationalState` is `routable` or `online`. |
| L5 | Linux with no login manager (for example a container or a minimal window manager with no `systemd-logind`, so the system bus has no `login1`) | Run the wake test. Then start the app and suspend it (or `kill -STOP` the core for 3 minutes, then `kill -CONT`). | The test skips or times out (no `PrepareForSleep`). In the app, the clock-gap detector triggers a sync within a tick after the late tick: the run counts as a wake. |
| L6 | Linux, no system D-Bus reachable (unset `DBUS_SYSTEM_BUS_ADDRESS` in a sandbox without `/run/dbus`) | Run both tests. | Both skip with a reason naming the unavailable watcher. The app logs a WARNING and keeps running. |

## Calendar accounts end to end (needs real accounts)

Only what the change already specifies; no new requirements. These need a real Microsoft 365
or Google account, which the automated tests never use. Do not put tokens or event titles in
the record.

1. **Marked live tests** (task 4.4). Set the environment variables listed in
   `tests/providers/calendar/fixtures/README.md` for the vendor, then:

       uv run pytest -m live tests/providers/calendar/test_live.py

   Expected: each vendor present in the environment does a full read and an incremental read,
   passes, and prints no token, title, address or link. Vendors without variables skip, naming
   the missing variables.
2. **Wake and network trigger a sync** (the calendar-sync scenarios). With an account
   connected, change an event in the web calendar while the machine sleeps (W5/L1/L2), or while
   the network is off (W3/L3). Expected: the app's agenda shows the change within one minute
   of waking or of the network returning.

## Record

| Check | Who | When | App version | OS, desktop, kernel or build | Result and notes |
| --- | --- | --- | --- | --- | --- |
| W1 | | | | | |
| W2 | | | | | |
| W3 | | | | | |
| W4 | | | | | |
| W5 | | | | | |
| W6 | | | | | |
| L1 | | | | | |
| L2 | | | | | |
| L3 | | | | | |
| L4 | | | | | |
| L5 | | | | | |
| L6 | | | | | |
| Live tests | | | | | |
| Sync after wake / network | | | | | |

If W1 or W2 fails, also record: Windows build, whether the machine uses modern standby (S0)
or S3 (`powercfg /a`), and whether W5 still passed through the clock-gap fallback.
