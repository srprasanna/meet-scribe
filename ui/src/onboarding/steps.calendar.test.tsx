import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { StrictMode } from 'react'
import { vi } from 'vitest'
import { CoreContext } from '../api/client'
import { useSignInStore } from '../calendar/store'
import { CLIENT_SECRET, SIGN_IN_URL, fakeCalendarCore } from '../calendar/test-core'
import { GUID } from '../calendar/test-helpers'
import { renderWithProviders } from '../test-utils'
import { STEP_COMPONENTS, STEP_NAMES } from './steps'

type Core = ReturnType<typeof fakeCalendarCore>

function show(id: string, core: Core, options: { strict?: boolean } = {}) {
  const done = vi.fn()
  const skip = vi.fn()
  const Step = STEP_COMPONENTS[id]!
  const step = (
    <CoreContext value={core.client}>
      <Step done={done} skip={skip} />
    </CoreContext>
  )
  const view = renderWithProviders(options.strict ? <StrictMode>{step}</StrictMode> : step)
  return { done, skip, ...view }
}

beforeEach(() => {
  vi.resetAllMocks()
  useSignInStore.setState({ sessionId: null })
})

const click = (name: string | RegExp) => act(async () => void fireEvent.click(screen.getByRole('button', { name })))
const type = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })

async function signInWithMicrosoft() {
  await screen.findByLabelText('Calendar service')
  type(/Application \(client\) ID/, GUID)
  await click('Sign in with Microsoft 365')
  return screen.findByRole('dialog')
}

describe('the steps are named', () => {
  test.each([
    ['calendar-accounts', 'Calendar accounts'],
    ['calendar-choose', 'Calendars to watch'],
    ['reminder-lead-time', 'Reminder time'],
  ])('%s', (id, name) => {
    expect(STEP_NAMES[id]).toBe(name)
    expect(STEP_COMPONENTS[id]).toBeTypeOf('function')
  })
})

describe('calendar accounts step', () => {
  test('starts no sign-in on its own, and cannot be completed with no account', async () => {
    const core = fakeCalendarCore()
    const { done } = show('calendar-accounts', core)
    expect(await screen.findByText('No calendar accounts are connected yet.')).toBeInTheDocument()
    expect(core.made('POST', '/calendar/sign-ins')).toEqual([])
    expect(
      screen.getByText(/Each account signs in with Meet Scribe's registration, or with your own if you choose\./),
    ).toBeInTheDocument()
    expect(useSignInStore.getState().sessionId).toBeNull()
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(done).not.toHaveBeenCalled()
  })

  test('connects an account, lists it, offers another, and then continues', async () => {
    const core = fakeCalendarCore()
    core.signIn = { state: 'done', code: null, detail: null, account_id: 'a1' }
    const { done } = show('calendar-accounts', core)
    const dialog = await signInWithMicrosoft()
    expect(await within(dialog).findByText(/Account connected/)).toBeInTheDocument()
    expect(core.made('POST', '/calendar/sign-ins')[0]?.body).toEqual({ vendor_id: 'microsoft', values: { client_id: GUID }, use_own_registration: true })
    await click('Close')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(await screen.findByText('ana@example.com')).toBeInTheDocument()
    // Another can be added, and the choice of calendars waits for its own step.
    expect(screen.getByRole('button', { name: 'Sign in with Microsoft 365' })).toBeInTheDocument()
    expect(screen.queryByText('Calendars to watch')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled())
    await click('Continue')
    expect(done).toHaveBeenCalledTimes(1)
  })

  test('a sign-in that fails shows the state, does not complete the step, and leaves it skippable', async () => {
    const core = fakeCalendarCore()
    core.signIn = { state: 'failed', code: 'admin_approval_needed', detail: null, account_id: null }
    const { done, skip } = show('calendar-accounts', core)
    const dialog = await signInWithMicrosoft()
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/Administrator approval needed.*Calendars\.Read/)
    expect(within(dialog).getByRole('button', { name: 'How to set up an app registration' })).toBeInTheDocument()
    await click('Close')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(done).not.toHaveBeenCalled()
    // Not complete, and nothing in the step keeps the user from the flow's Skip.
    expect(skip).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Sign in with Microsoft 365' })).toBeEnabled()
  })

  test('an account that needs to reconnect is not connected: Continue stays off, and Reconnect is offered', async () => {
    const core = fakeCalendarCore()
    core.connect({ state: 'needsReconnect' })
    const { done } = show('calendar-accounts', core)
    expect(await screen.findByText('ana@example.com')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reconnect ana@example.com' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(done).not.toHaveBeenCalled()
  })

  test('its headings do not skip a level under the step heading', async () => {
    const core = fakeCalendarCore()
    core.connect()
    show('calendar-accounts', core)
    await screen.findByText('ana@example.com')
    expect(screen.getAllByRole('heading').map((h) => h.tagName)).toEqual(['H3', 'H4', 'H4'])
  })

  test('a sign-in that cannot start says why', async () => {
    const core = fakeCalendarCore()
    core.startFails = true
    const { done } = show('calendar-accounts', core)
    await screen.findByLabelText('Calendar service')
    type(/Application \(client\) ID/, GUID)
    await click('Sign in with Microsoft 365')
    expect(await screen.findByText('The app registration is not valid.')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(done).not.toHaveBeenCalled()
  })

  test('cancelling a sign-in ends the session once, and leaving afterwards does not end it again', async () => {
    const core = fakeCalendarCore()
    const { unmount } = show('calendar-accounts', core)
    await signInWithMicrosoft()
    await click('Cancel')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    unmount()
    expect(core.made('DELETE', '/calendar/sign-ins/s1')).toHaveLength(1)
  })

  test('leaving the step in the middle of a sign-in ends that session once', async () => {
    const core = fakeCalendarCore()
    const { unmount, queryClient } = show('calendar-accounts', core)
    await signInWithMicrosoft()
    expect(useSignInStore.getState().sessionId).toBe('s1')
    unmount()
    await waitFor(() => expect(core.made('DELETE', '/calendar/sign-ins/s1')).toHaveLength(1))
    expect(useSignInStore.getState().sessionId).toBeNull()
    // The address does not stay in the mutation cache.
    await waitFor(() => expect(JSON.stringify(heldBy(queryClient))).toBe('[]'))
  })

  test('a sign-in that already finished is not cancelled when the step is left', async () => {
    const core = fakeCalendarCore()
    core.signIn = { state: 'failed', code: 'sign_in_failed', detail: null, account_id: null }
    const { unmount } = show('calendar-accounts', core)
    const dialog = await signInWithMicrosoft()
    await within(dialog).findByRole('alert')
    unmount()
    expect(core.made('DELETE', '/calendar/sign-ins/s1')).toEqual([])
  })

  test('the double effect of strict mode does not end a live session', async () => {
    const core = fakeCalendarCore()
    show('calendar-accounts', core, { strict: true })
    const dialog = await signInWithMicrosoft()
    expect(await within(dialog).findByText(/Waiting for you/)).toBeInTheDocument()
    expect(core.made('DELETE', '/calendar/sign-ins/s1')).toEqual([])
    expect(useSignInStore.getState().sessionId).toBe('s1')
  })

  test('the address is shown to copy when the browser did not open, and is kept out of the store', async () => {
    const core = fakeCalendarCore()
    const { queryClient } = show('calendar-accounts', core)
    const dialog = await signInWithMicrosoft()
    expect(await within(dialog).findByText(SIGN_IN_URL)).toBeInTheDocument()
    expect(JSON.stringify(useSignInStore.getState())).not.toContain('login.example')
    expect(JSON.stringify(queryClient.getQueryCache().getAll().map((q) => q.state.data))).not.toContain('SECRET-STATE')
  })

  test('holds neither the address nor the secret in the mutation cache once a sign-in is closed', async () => {
    const core = fakeCalendarCore()
    core.signIn = { state: 'failed', code: 'sign_in_failed', detail: null, account_id: null }
    const { queryClient } = show('calendar-accounts', core)
    await screen.findByLabelText('Calendar service')
    fireEvent.change(screen.getByLabelText('Calendar service'), { target: { value: 'google' } })
    type(/^Client ID$/, 'cid')
    type(/Client secret/, CLIENT_SECRET)
    await click('Sign in with Google Calendar')
    await screen.findByRole('dialog')
    await click('Close')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await waitFor(() => expect(heldBy(queryClient)).toEqual([]))
    expect(screen.getByLabelText(/Client secret/)).toHaveValue('')
  })

  test('writes no address, secret or token to the console', async () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}))
    const core = fakeCalendarCore()
    core.signIn = { state: 'failed', code: 'sign_in_failed', detail: null, account_id: null }
    show('calendar-accounts', core)
    await signInWithMicrosoft()
    await click('Close')
    expect(JSON.stringify(spies.flatMap((s) => s.mock.calls))).not.toMatch(/SECRET-STATE|login\.example|hunter2/)
    spies.forEach((s) => s.mockRestore())
  })

  test('the setup guide button asks the core once while it is working, and shows the address if it cannot open', async () => {
    const core = fakeCalendarCore()
    core.guideFails = true
    let release = () => {}
    core.guideGate = new Promise<void>((resolve) => (release = resolve))
    show('calendar-accounts', core)
    // Once the vendors and accounts are in: the button is replaced as they arrive.
    await screen.findByLabelText('Calendar service')
    await screen.findByText('No calendar accounts are connected yet.')
    const guide = () => screen.getAllByRole('button', { name: 'How to set up an app registration' })[0]!
    await act(async () => void fireEvent.click(guide()))
    // Asked, and not again until the answer comes.
    await waitFor(() => expect(guide()).toBeDisabled())
    await act(async () => void fireEvent.click(guide()))
    await act(async () => release())
    expect(await screen.findByText(/Copy this address into your browser/)).toBeInTheDocument()
    expect(core.made('POST', '/calendar/setup-guide/open')).toHaveLength(1)
  })

  test('is a labelled section with a heading', async () => {
    show('calendar-accounts', fakeCalendarCore())
    expect(screen.getByRole('region', { name: 'Calendar accounts' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Calendar accounts' })).toBeInTheDocument()
    await screen.findByLabelText('Calendar service')
  })
})

describe('calendar choice step', () => {
  test('with no account it says so, is not applicable and cannot be completed', async () => {
    const core = fakeCalendarCore()
    const { done } = show('calendar-choose', core)
    expect(await screen.findByText(/Not applicable/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Continue' })).not.toBeInTheDocument()
    expect(core.calls.filter((c) => c.path.endsWith('/calendars'))).toEqual([])
    expect(done).not.toHaveBeenCalled()
  })

  test('an account that is not working is not applicable either', async () => {
    const core = fakeCalendarCore()
    core.connect({ state: 'needsReconnect' })
    show('calendar-choose', core)
    expect(await screen.findByText(/Not applicable/)).toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  })

  test('shows the primary calendar selected when the core watches it, and the others to add', async () => {
    const core = fakeCalendarCore()
    core.connect()
    core.calendars = core.calendars.map((c) => ({ ...c, watched: c.primary }))
    const { done } = show('calendar-choose', core)
    expect(await screen.findByRole('checkbox', { name: 'Calendar' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Team' })).not.toBeChecked()
    await act(async () => void fireEvent.click(screen.getByRole('checkbox', { name: 'Team' })))
    await click('Save calendars')
    await waitFor(() => expect(core.made('PUT', '/calendar/accounts/a1/calendars')[0]?.body).toEqual({ watched: ['c-primary', 'c-team'] }))
    await click('Continue')
    expect(done).toHaveBeenCalledTimes(1)
  })

  test('does not tick the primary calendar when the core watches nothing', async () => {
    const core = fakeCalendarCore()
    core.connect()
    show('calendar-choose', core)
    expect(await screen.findByRole('checkbox', { name: 'Calendar' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Team' })).not.toBeChecked()
    expect(screen.getByRole('button', { name: 'Save calendars' })).toBeDisabled()
  })

  test('ticks that are not saved keep Continue off, with a hint, until they are saved', async () => {
    const core = fakeCalendarCore()
    core.connect()
    core.calendars = core.calendars.map((c) => ({ ...c, watched: c.primary }))
    const { done } = show('calendar-choose', core)
    await screen.findByRole('checkbox', { name: 'Team' })
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
    await act(async () => void fireEvent.click(screen.getByRole('checkbox', { name: 'Team' })))
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(screen.getByText(/Save the calendars first/)).toBeInTheDocument()
    await click('Save calendars')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled())
    expect(screen.queryByText(/Save the calendars first/)).not.toBeInTheDocument()
    expect(done).not.toHaveBeenCalled()
    await click('Continue')
    expect(done).toHaveBeenCalledTimes(1)
  })

  test('names each account whose calendars are offered', async () => {
    const core = fakeCalendarCore()
    core.connect()
    show('calendar-choose', core)
    expect(await screen.findByRole('group', { name: 'Calendars to watch' })).toBeInTheDocument()
    expect(screen.getByText('ana@example.com')).toBeInTheDocument()
  })
})

describe('reminder lead time step', () => {
  test('shows the saved time, saves a new one with the same limits as settings, and then continues', async () => {
    const core = fakeCalendarCore()
    const { done } = show('reminder-lead-time', core)
    const input = await screen.findByLabelText(/Remind me this many minutes before a meeting/)
    expect(input).toHaveValue('2')
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
    type(/Remind me/, '15')
    // Not complete while a typed time is not saved.
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    await click('Save')
    await waitFor(() => expect(core.made('PUT', '/settings/reminders')[0]?.body).toEqual({ lead_minutes: 15 }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled())
    await click('Continue')
    expect(done).toHaveBeenCalledTimes(1)
  })

  test.each(['-1', '61', '2.5', '', '1e1'])('refuses %j and saves nothing', async (typed) => {
    const core = fakeCalendarCore()
    const { done } = show('reminder-lead-time', core)
    await screen.findByLabelText(/Remind me/)
    type(/Remind me/, typed)
    await click('Save')
    expect(await screen.findByText('Enter a whole number of minutes from 0 to 60.')).toBeInTheDocument()
    expect(core.made('PUT', '/settings/reminders')).toEqual([])
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(done).not.toHaveBeenCalled()
  })

  test.each(['0', '60'])('accepts the limit %s', async (typed) => {
    const core = fakeCalendarCore()
    show('reminder-lead-time', core)
    await screen.findByLabelText(/Remind me/)
    type(/Remind me/, typed)
    await click('Save')
    await waitFor(() => expect(core.made('PUT', '/settings/reminders')[0]?.body).toEqual({ lead_minutes: Number(typed) }))
  })

  test('a time that could not be saved is told and does not complete the step', async () => {
    const core = fakeCalendarCore()
    core.leadFails = true
    const { done } = show('reminder-lead-time', core)
    await screen.findByLabelText(/Remind me/)
    type(/Remind me/, '9')
    await click('Save')
    expect(await screen.findByRole('alert')).toHaveTextContent('Busy')
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(done).not.toHaveBeenCalled()
  })
})

/** Mutations whose variables or result hold the sign-in address or a typed secret. */
function heldBy(client: { getMutationCache: () => { getAll: () => { state: { data: unknown; variables: unknown } }[] } }) {
  return client
    .getMutationCache()
    .getAll()
    .filter((m) => /SECRET-STATE|hunter2/.test(JSON.stringify([m.state.data, m.state.variables])))
}
