import createClient from 'openapi-fetch'
import type { CoreClient } from '../api/client'
import type { components, paths } from '../api/schema'
import { account, google, microsoft } from './test-helpers'

type Account = components['schemas']['AccountInfo']
type Calendar = components['schemas']['CalendarInfo']
type SignInStatus = components['schemas']['SignInStatusInfo']

export const SIGN_IN_URL = 'https://login.example.test/authorize?state=SECRET-STATE'
export const CLIENT_SECRET = 'hunter2-client-secret'

export type Call = { method: string; path: string; body: unknown }

/** A fake core over a real client for the calendar routes: what the onboarding steps and the settings use. */
export function fakeCalendarCore() {
  const core = {
    accounts: [] as Account[],
    vendors: [microsoft, google],
    calendars: [
      { id: 'c-primary', name: 'Calendar', primary: true, watched: false },
      { id: 'c-team', name: 'Team', primary: false, watched: false },
    ] as Calendar[],
    /** What a started sign-in reports, and the account it adds when it is `done`. */
    signIn: { state: 'waiting', code: null, detail: null, account_id: null } as SignInStatus,
    signInOpened: false,
    startFails: false,
    leadMinutes: 2,
    leadFails: false,
    guideFails: false,
    /** When set, the setup guide's answer waits for it. */
    guideGate: undefined as Promise<void> | undefined,
    calls: [] as Call[],
    client: undefined as unknown as CoreClient,
    fetch: undefined as unknown as (request: Request) => Promise<Response>,
    /** The calls with this method and path, in order. */
    made: (method: string, path: string) => core.calls.filter((c) => c.method === method && c.path === path),
    connect: (over: Partial<Account> = {}) => core.accounts.push(account(over)),
  }
  const fetch = async (request: Request) => {
    const path = new URL(request.url).pathname
    const text = await request.text()
    const body: unknown = text ? JSON.parse(text) : undefined
    if (request.method !== 'GET') core.calls.push({ method: request.method, path, body })
    else core.calls.push({ method: 'GET', path, body: undefined })
    if (path === '/calendar/vendors') return Response.json({ vendors: core.vendors })
    if (path === '/calendar/accounts') return Response.json({ accounts: core.accounts })
    if (path === '/calendar/accounts/a1/calendars') {
      if (request.method === 'PUT') {
        const watched = (body as { watched: string[] }).watched
        core.calendars = core.calendars.map((c) => ({ ...c, watched: watched.includes(c.id) }))
      }
      return Response.json({ calendars: core.calendars })
    }
    if (path === '/calendar/sign-ins' && request.method === 'POST') {
      if (core.startFails) {
        return Response.json({ code: 'invalid_registration', detail: 'The app registration is not valid.', missing: [] }, { status: 422 })
      }
      return Response.json({ id: 's1', url: SIGN_IN_URL, opened: core.signInOpened })
    }
    if (path === '/calendar/accounts/a1/reconnect') {
      return Response.json({ id: 's1', url: SIGN_IN_URL, opened: core.signInOpened })
    }
    if (path === '/calendar/sign-ins/s1') {
      if (request.method === 'DELETE') {
        // As the core does: a waiting sign-in becomes cancelled, one that ended stays as it ended.
        if (core.signIn.state === 'waiting') {
          core.signIn = { state: 'cancelled', code: 'sign_in_cancelled', detail: null, account_id: null }
        }
        return new Response(null, { status: 204 })
      }
      if (core.signIn.state === 'done' && core.accounts.length === 0) core.connect()
      return Response.json(core.signIn)
    }
    if (path === '/calendar/setup-guide/open') {
      await core.guideGate
      if (core.guideFails) return Response.json({ code: 'open_failed', detail: 'Could not open it.', missing: [] }, { status: 502 })
      return new Response(null, { status: 204 })
    }
    if (path === '/settings/reminders') {
      if (request.method === 'PUT') {
        if (core.leadFails) return Response.json({ code: 'data-busy', detail: 'Busy', missing: [] }, { status: 409 })
        core.leadMinutes = (body as { lead_minutes: number }).lead_minutes
      }
      return Response.json({ lead_minutes: core.leadMinutes })
    }
    return Response.json({}, { status: 404 })
  }
  core.fetch = fetch
  core.client = createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch })
  return core
}
