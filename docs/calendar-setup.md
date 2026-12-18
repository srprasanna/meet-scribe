# How to set up an app registration

Meet Scribe reads your Microsoft 365 and Google calendars so it can show your agenda and remind you before a meeting. It signs in with an app registration that you create in your own Microsoft or Google account (there is no shared key). This guide shows how, and what to do when a sign-in fails.

You need a registration only for the vendors you use. Microsoft needs a client ID (and optionally an authority). Google needs a client ID and a client secret. Both vendors' consoles change their layout from time to time. Where a label below may have moved, the guide says what to look for.

## What leaves the machine

Only requests to Microsoft (sign-in endpoints and Microsoft Graph) and to Google (sign-in endpoints and the Google Calendar API), made by your own computer under your own accounts and your own app registrations. There is no Meet Scribe server and no shared key. The requests carry your OAuth tokens and ask for calendar events (title, time, organiser, attendees' response, join link) and the signed-in account's name and email. Event data is stored only in the local database.

- Nothing is ever written to a calendar. The requested permissions are read-only (Microsoft `Calendars.Read`, `User.Read`, `offline_access`; Google `calendar.readonly`, `openid`, `email`).
- Tokens stay in the operating system's keyring (the credential vault). They are never written to the database, a config file or a log.
- The Google client secret is typed once, in the sign-in form, and stored in the keyring. The app shows it only masked afterwards. A Microsoft registration has no secret.

You control this by choosing which accounts to connect and which calendars are watched. Removing an account deletes its tokens from the keyring and its meetings from the local agenda.

## Microsoft: register an app in Microsoft Entra

You can do this with a work, school or personal Microsoft account. Some organisations do not let users register apps (see [Admin consent needed](#admin-consent-needed-administrator-approval-needed)).

1. Open the Microsoft Entra admin center (`entra.microsoft.com`) and sign in. Go to **Identity**, then **Applications**, then **App registrations** (older consoles list **App registrations** directly under Azure Active Directory).
2. Choose **New registration**. Give it a name you will recognise, for example "Meet Scribe (mine)".
3. Under **Supported account types**, choose the option that matches the accounts you will connect:
   - only your organisation (single tenant), or
   - accounts in any organisational directory (multitenant), or
   - accounts in any organisational directory and personal Microsoft accounts.
4. Leave the redirect address empty for now and choose **Register**.
5. Open **Authentication** (it may be called **Authentication (Preview)** in newer consoles). Choose **Add a platform** (or **Add a redirect URI**), then **Mobile and desktop applications**. Add the redirect address `http://127.0.0.1` and save. Meet Scribe signs in on `127.0.0.1` with a random port; Microsoft accepts any port for this address, so you do not list one. If the page offers **Allow public client flows**, set it to **Yes**.
6. Open **API permissions**, choose **Add a permission**, then **Microsoft Graph**, then **Delegated permissions**. Add exactly these three, which are all read-only:
   - `Calendars.Read`
   - `User.Read`
   - `offline_access`

   `User.Read` is usually listed already. Add no other permission, and no application permission.
7. You do not need a client secret. Do not create one for Meet Scribe.
8. Open **Overview**. Copy the **Application (client) ID**. Also note the **Directory (tenant) ID** and your tenant's domain if you will connect an organisation account.

In Meet Scribe, paste the client ID into **Client ID**. In the field **Authority (common, or a tenant)**, enter one of:

| Authority | Use it when |
|---|---|
| `common` | the registration accepts work, school and personal accounts (the default if you leave it empty) |
| `organizations` | the registration accepts work and school accounts from any organisation |
| `consumers` | the registration accepts personal Microsoft accounts only |
| your tenant ID, or your tenant's domain (shown on **Overview**) | the registration is single tenant; `common` does not work for a single-tenant registration |

Then choose to sign in. Your browser opens Microsoft's sign-in page. After you approve, the page tells you to return to Meet Scribe.

## Admin consent needed (Administrator approval needed)

In Meet Scribe this is shown as **Administrator approval needed**. Microsoft reports it as `AADSTS65001` or `AADSTS90094`.

It means your organisation does not let users approve apps on their own, so an administrator must approve this app before it can read your calendar. Retrying does not help. The app asks only for `Calendars.Read`, `User.Read` and `offline_access`: delegated, read-only permissions that act as you and cannot write anything.

If your organisation also stops you from registering an app, the administrator can register it, or you can connect a personal Microsoft account instead.

### A note you can send to your administrator

Copy this, replace the placeholders, and send it:

> Subject: Please approve a read-only calendar app registration
>
> Hello,
>
> I use Meet Scribe, a desktop app on my own computer, to see my meetings and get a reminder before each one. It signs in with an app registration that I created myself in our tenant, named "<app name>", with application (client) ID `<your client ID>`. It is my own registration: there is no outside company's server or shared key in between, and Meet Scribe talks to Microsoft Graph directly from my computer.
>
> Sign-in stops with "Administrator approval needed" (AADSTS65001 or AADSTS90094). I am asking for admin consent for these three delegated permissions on Microsoft Graph, all read-only:
>
> - Calendars.Read: read my calendar events
> - User.Read: read my name and email
> - offline_access: stay signed in without asking again
>
> The app cannot create, change or delete anything in a calendar, and it asks for no application (app-only) permissions.
>
> Thank you.

### How an administrator grants consent

An administrator (for example Cloud Application Administrator or Global Administrator) can do either of these in the Microsoft Entra admin center:

- Go to **App registrations**, open the app, choose **API permissions**, then choose **Grant admin consent for** your organisation's name and confirm. All three permissions should then show a green "Granted" status.
- Or go to **Enterprise applications**, open the app, then **Permissions** (under **Security**), and choose **Grant admin consent**.

The consent applies to the whole tenant. Afterwards you do not need to change anything in Meet Scribe: choose **Reconnect** on the account (see [Reconnecting an account](#reconnecting-an-account)).

## Blocked by Conditional Access

In Meet Scribe this is shown as **Blocked by Conditional Access**. Microsoft reports it as `AADSTS53003`.

It means your organisation's Conditional Access policy blocks this sign-in, for example because the app, the device or the location does not meet a rule. This is not a fault in the registration, and retrying or registering again will not change it. Ask your administrator whether this sign-in can be allowed (or, for example, whether it must come from a managed device), and tell them it is your own read-only registration with the three permissions in the note above.

## Google: Cloud project, Calendar API and a Desktop app client

Use any Google account. The steps are in the Google Cloud console (`console.cloud.google.com`).

1. Create a project, or choose an existing one of yours, using the project picker at the top of the page. A name such as "Meet Scribe" is fine.
2. Enable the calendar API: go to **APIs & Services**, then **Library**, search for **Google Calendar API**, open it and choose **Enable**.
3. Set up the OAuth consent screen. In newer consoles this is **Google Auth Platform** (with pages **Branding**, **Audience**, **Data Access** and **Clients**); in older ones it is **APIs & Services**, then **OAuth consent screen**.
   - Choose the user type **External** (use **Internal** only if the account belongs to a Google Workspace organisation and you will connect only that organisation's accounts).
   - Fill in the app name, a support address and a contact address. They are shown only to you.
   - Add the scopes `calendar.readonly` (shown in full as `https://www.googleapis.com/auth/calendar.readonly`), `openid` and `email`. In newer consoles this is under **Data Access**, then **Add or remove scopes**. Add no other scope.
   - While the app is in Testing, add your own Google address as a test user (see the next section).
4. Create the client: go to **Credentials** (or **Clients** in newer consoles), choose **Create credentials** (or **Create client**), then **OAuth client ID**, and pick the application type **Desktop app**. Name it and create it. A Desktop app client accepts a loopback redirect on any port, so there is no redirect address to list.
5. Copy the **Client ID** and the **Client secret** shown for the client. If the secret is not shown at creation, open the client and look for it on its details page.

In Meet Scribe, paste the client ID into **Client ID** and the secret into **Client secret**, then sign in. The secret is stored in the keyring and is not shown again.

## Testing vs In production

A new Google consent screen has the publishing status **Testing**. In Testing:

- Google ends the sign-in (it revokes the refresh token) after 7 days, so every week Meet Scribe shows **Reconnect needed**. Google reports this as `invalid_grant`; Meet Scribe shows Reconnect needed.
- Only the test users you list can sign in.

To avoid the weekly reconnect, set the publishing status to **In production**. In the console look for **Publishing status** on the consent screen (or **Audience** in newer consoles) and choose **Publish app**, then confirm.

An unverified app shows a warning screen when you sign in ("Google hasn't verified this app"). For your own account on your own registration that is expected and you do not need to submit the app for verification. Choose **Advanced**, then the link to continue to the app, and approve the read-only calendar permission. Verification matters only if you want other people to use your registration.

## Reconnecting an account

In Meet Scribe an account shows **Reconnect needed** when access was revoked, or the sign-in expired. For a Google app left in Testing mode, Google ends sign-ins after 7 days (see the section above). It also appears if you removed the app's access in your Microsoft or Google account.

1. Open the account in Meet Scribe settings and choose **Reconnect**.
2. Your browser opens the vendor's sign-in page. Sign in with the same account and approve.
3. The account returns to working and the agenda refreshes. Reconnecting keeps the account's watched calendars and rules.

Reconnecting must use the same account. If you sign in with a different one, Meet Scribe refuses it and leaves the account as it was.

After an administrator grants consent (**Administrator approval needed**) the steps are the same: choose **Reconnect**.

If the sign-in page does not open, or you wait more than 10 minutes, the sign-in ends on its own; start it again.

## Could not reach the vendor

In Meet Scribe an account shows **Could not reach the vendor** when Microsoft or Google cannot be reached or answers with an error the app does not explain, for example when the network is down. Try again in a moment. Meet Scribe keeps the account's sign-in and tries again on its own every 5 minutes and when the network returns, so you do not need to reconnect.
