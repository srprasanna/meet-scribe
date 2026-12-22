# Privacy policy

Meet Scribe is a desktop app that reads your Microsoft 365 and Google calendars to show your agenda and remind you before a meeting. This policy says what it reads, where that is kept, what leaves your computer and how to remove it. It covers the app in this repository.

In short: your calendar data is kept on your own computer, there is no Meet Scribe server, nothing is written to your calendar, and Meet Scribe collects no telemetry, usage analytics or crash reports.

## What is read

Only from accounts you connect:

- **The account:** its email address and, where the vendor gives one, its name. Microsoft answers this with your basic profile, which can hold more (such as a job title or phone number); only the address and name are used.
- **The calendar list:** the name and identifier of each calendar, and which one is the primary calendar. At first only the primary calendar is watched; you choose the others.
- **Events in watched calendars:** Meet Scribe asks for the events of the next 14 days, and afterwards for what changed. It uses each event's title, time, organiser (name and address), your attendance response, and join link.

Microsoft and Google send each event as a whole, so the reply can also hold details such as the description, location and attendee list. Meet Scribe looks in the location and description only to find a join link, and in the attendee list only for your own response. It does not store the description, location or attendee list.

## Where it is kept

On your device (the one exception, on some Windows work accounts, is noted below). There is no Meet Scribe server, and your calendar data and tokens are never sent to the developer.

- A database in the app's data folder for your user account holds each account's address, name, state and registration choice, the calendar list, and upcoming and recently ended meetings (up to 7 days after they end): title, start and end time, organiser name and address, join link and meeting platform, the event identifiers used to keep it up to date, and your reminder and recording choices. All-day, declined and cancelled events are not kept.
- A reminder rule you create for an organiser or a meeting series stores that organiser's address or the series identifier.
- Sign-in tokens, and the client secret of your own Google registration, are kept in your operating system's credential store (keyring), not in the database, a config file or a log. On Windows, if you sign in with a domain account and your organisation roams credentials, Windows may copy these entries to your other computers.
- The database is **not encrypted** by Meet Scribe. Anyone who can read your user account's files can read it.
- Reminders show the meeting title in your operating system's notifications, which your system may keep in its notification history.
- Logs stay on your computer. A log file is removed about 14 days after it was last written to, or sooner if logs grow too large; the file in use can hold older entries. Meet Scribe is designed to keep tokens, secrets and meeting titles out of them. A diagnostics bundle is a file you choose to save; the app does not send it.

## Nothing is written to a calendar

Nothing is written, changed or deleted in your calendars. Meet Scribe asks only for read access to calendars, and apart from signing in and renewing the sign-in it only sends read requests to Microsoft and Google.

## Permissions

Microsoft (delegated permissions):

- `Calendars.Read`: read your calendars and events.
- `User.Read`: read your name and email address.
- `offline_access`: stay signed in without asking again.

Google (scopes):

- `https://www.googleapis.com/auth/calendar.readonly`: read your calendars and events.
- `openid`: sign you in.
- `email`: read your email address.

## What Microsoft and Google receive

Your computer talks to Microsoft (its sign-in service and Microsoft Graph) and Google (its sign-in service and the Google Calendar API) directly. They receive what signing in and reading need: the app registration's identifiers (for Google, also its client secret), the permissions asked for, sign-in codes and your tokens, which calendar and time range is being read, and, as with any internet request, your IP address. Meet Scribe checks for changes regularly while it is running. What Microsoft and Google do with these requests is covered by their own privacy policies.

Each account signs in with one app registration, which is how the vendor knows which app is asking:

- **Built-in** (the default): Meet Scribe's own registration. Microsoft or Google sees the app as Meet Scribe's. Your calendar data still goes only between your computer and the vendor. The vendor may show the registration's owner information about how the registration is used, such as how many people use it or how many requests it makes.
- **Your own:** a registration you create. Microsoft or Google sees your app, under your control.

## Other connections

- **Update checks.** The app asks GitHub, where releases are published, whether there is a newer version: when it starts and daily unless you turn off **Check for updates automatically** (Settings, Updates), and when you check or install an update yourself. A request can include the app's version and your platform, and GitHub sees your IP address. No calendar or account data is sent.
- **Links you open.** Joining a meeting opens its join link, so the meeting service receives that visit. Sign-in pages, the setup guide and the releases page also open in your browser, where those sites' own policies apply.

## Removing your data and revoking access

- **Remove one account:** in Settings, Calendars, choose **Remove** on the account. This deletes its tokens and client secret from the keyring, and the account, its calendar list and its meetings from the database. A meeting that another connected account also has is kept. Reminder rules you created stay until you delete them.
- **Delete everything:** in Settings, Data, choose **Delete all data**. This deletes the database, files, logs and stored credentials. If something cannot be deleted, the app says what remains.
- **Copies:** backups you save yourself hold your calendar data (not your tokens). Restoring one made before you removed an account brings the account and its meetings back (its tokens stay deleted). **Delete all data** does not touch backups you saved outside the data folder; delete them yourself. Before an upgrade changes the database, the app keeps a copy of it in the data folder, and **Delete all data** removes that copy. If you restore a backup over a damaged database, the damaged one is also kept in the data folder until **Delete all data**.
- **Before uninstalling:** use **Delete all data** first. Uninstalling does not remove the keyring entries and may leave the data folder behind.
- **Revoke access at the vendor:** removing an account deletes Meet Scribe's copy of the sign-in but does not tell Microsoft or Google. To revoke the permission, use:
  - Microsoft personal account: <https://account.live.com/consent/Manage>
  - Microsoft work or school account: <https://myapps.microsoft.com> (if an administrator approved the app, ask them)
  - Google account: <https://myaccount.google.com/permissions>

## Retention

- A meeting is deleted once it ended more than 7 days ago, at the next calendar sync.
- Turning off a calendar deletes the meetings that came only from it.
- Account details and the calendar list are kept until you remove the account; reminder rules until you delete them.
- Removing data deletes it from the app; traces can remain in unused space in the database file or on the disk until overwritten.
- Copies kept in the data folder (before an upgrade, or of a damaged database) stay until you use **Delete all data**.

## Changes and contact

If the permissions Meet Scribe asks for change, this policy changes with them. Its history is in the repository.

Questions or concerns: open an issue at <https://github.com/srprasanna/meet-scribe/issues>. Issues are public, so do not include personal data, tokens or meeting details.
