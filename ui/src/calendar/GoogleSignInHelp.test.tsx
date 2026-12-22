import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import createClient from 'openapi-fetch'
import { beforeEach, describe, expect, it } from 'vitest'
import { CoreContext } from '../api/client'
import type { paths } from '../api/schema'
import { renderWithProviders } from '../test-utils'
import CalendarConnect from './CalendarConnect'
import { useSignInStore } from './store'
import { fakeCalendarCore } from './test-core'
import { google, microsoft } from './test-helpers'

// Real queries over a fake core, from the form to the dialog: what a Google sign-in that never returns offers.

type Core = ReturnType<typeof fakeCalendarCore>

beforeEach(() => useSignInStore.setState({ sessionId: null }))

const HELP = 'Seeing an error from Google?'
const HELP_DETAIL =
  "Meet Scribe's shared registration may be full or blocked. You can connect with your own app registration instead."
const useOwn = { name: 'Use my own app registration' }

function builtinCore() {
  const core = fakeCalendarCore()
  core.vendors = [
    { ...microsoft, builtin_registration: true },
    { ...google, builtin_registration: true },
  ]
  return core
}

const show = (core: Core) =>
  renderWithProviders(
    <CoreContext value={core.client}>
      <CalendarConnect choices={false} />
    </CoreContext>,
  )

const choose = async (vendorId: string) =>
  fireEvent.change(await screen.findByLabelText('Calendar service'), { target: { value: vendorId } })

async function signIn(vendorName: 'Google Calendar' | 'Microsoft 365' = 'Google Calendar') {
  await choose(vendorName === 'Google Calendar' ? 'google' : 'microsoft')
  fireEvent.click(await screen.findByRole('button', { name: `Connect ${vendorName}` }))
  return screen.findByRole('dialog', { name: 'Sign in' })
}

const ended = (core: Core, state: 'done' | 'failed', code: string | null = null) => {
  core.signIn = { state, code, detail: null, account_id: null }
}

const noDialog = () => waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
const cancels = (core: Core) => core.made('DELETE', '/calendar/sign-ins/s1')

function expectHelp(dialog: HTMLElement) {
  expect(within(dialog).getByText(HELP)).toBeInTheDocument()
  expect(within(dialog).getByText(HELP_DETAIL)).toBeInTheDocument()
  expect(within(dialog).getByRole('button', useOwn)).toBeInTheDocument()
}

function expectNoHelp(dialog: HTMLElement) {
  expect(within(dialog).queryByText(HELP)).not.toBeInTheDocument()
  expect(within(dialog).queryByRole('button', useOwn)).not.toBeInTheDocument()
}

describe('a built-in Google sign-in', () => {
  it('shows the help while waiting, as text and not as an alert', async () => {
    show(builtinCore())
    const dialog = await signIn()
    expectHelp(dialog)
    expect(within(dialog).getByText(HELP).closest('[role="alert"], [role="status"]')).toBeNull()
  })

  it('shows the help after a timeout', async () => {
    const core = builtinCore()
    ended(core, 'failed', 'sign_in_timeout')
    show(core)
    const dialog = await signIn()
    await within(dialog).findByText(/did not finish within 10 minutes/)
    expectHelp(dialog)
  })

  it.each([
    ['Cancel', (dialog: HTMLElement) => fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))],
    ['Escape', (dialog: HTMLElement) => fireEvent.keyDown(dialog, { key: 'Escape' })],
  ])('keeps the dialog open on %s, with the help and Close', async (_, leave) => {
    const core = builtinCore()
    show(core)
    const dialog = await signIn()
    leave(dialog)
    expect(await within(dialog).findByText(/Sign-in was cancelled/)).toBeInTheDocument()
    expect(cancels(core)).toHaveLength(1)
    expectHelp(dialog)
    expect(screen.getByText('No calendar accounts are connected yet.')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    await noDialog()
    expect(cancels(core)).toHaveLength(1)
  })

  it('ends a waiting sign-in and opens the own-registration form', async () => {
    const core = builtinCore()
    show(core)
    const dialog = await signIn()
    fireEvent.click(within(dialog).getByRole('button', useOwn))
    await noDialog()
    expect(cancels(core)).toHaveLength(1)
    expect(useSignInStore.getState().sessionId).toBeNull()
    expect(await screen.findByRole('form', { name: 'Google Calendar app registration' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Calendar service' })).toHaveValue('google')
    expect(screen.getByText('No calendar accounts are connected yet.')).toBeInTheDocument()
    expect(core.accounts).toHaveLength(0)
  })

  it('opens the own-registration form even when the sign-in cannot be cancelled', async () => {
    const core = builtinCore()
    const answer = core.fetch
    const failing = createClient<paths>({
      baseUrl: 'http://127.0.0.1:1',
      fetch: async (request: Request) =>
        request.method === 'DELETE'
          ? Response.json({ code: 'data_busy', detail: 'Busy', missing: [] }, { status: 409 })
          : answer(request),
    })
    show({ ...core, client: failing })
    const dialog = await signIn()
    fireEvent.click(within(dialog).getByRole('button', useOwn))
    await noDialog()
    expect(useSignInStore.getState().sessionId).toBeNull()
    expect(await screen.findByRole('form', { name: 'Google Calendar app registration' })).toBeInTheDocument()
  })

  it('opens the form after a timeout without cancelling anything', async () => {
    const core = builtinCore()
    ended(core, 'failed', 'sign_in_timeout')
    show(core)
    const dialog = await signIn()
    fireEvent.click(await within(dialog).findByRole('button', useOwn))
    await noDialog()
    expect(cancels(core)).toHaveLength(0)
    expect(await screen.findByRole('form', { name: 'Google Calendar app registration' })).toBeInTheDocument()
  })

  it('has no help once connected', async () => {
    const core = builtinCore()
    ended(core, 'done')
    show(core)
    const dialog = await signIn()
    await within(dialog).findByText(/Account connected/)
    expectNoHelp(dialog)
  })

  it('has no help after another failure, only the own-registration choice', async () => {
    const core = builtinCore()
    ended(core, 'failed', 'sign_in_failed')
    core.signIn.detail = 'The core says why.'
    show(core)
    const dialog = await signIn()
    await within(dialog).findByText('The core says why.')
    expect(within(dialog).queryByText(HELP)).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', useOwn)).toBeInTheDocument()
  })

  it('shows the help on a reconnect', async () => {
    const core = builtinCore()
    core.connect({ vendor_id: 'google', registration_source: 'builtin', state: 'needsReconnect' })
    show(core)
    fireEvent.click(await screen.findByRole('button', { name: 'Reconnect ana@example.com' }))
    expectHelp(await screen.findByRole('dialog', { name: 'Sign in' }))
  })
})

describe('other sign-ins', () => {
  async function cancelCloses(core: Core, dialog: HTMLElement) {
    expectNoHelp(dialog)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await noDialog()
    expect(cancels(core)).toHaveLength(1)
  }

  it('has no help for Microsoft, and Cancel closes', async () => {
    const core = builtinCore()
    show(core)
    await cancelCloses(core, await signIn('Microsoft 365'))
  })

  it('has no help for an own Google sign-in, and Cancel closes', async () => {
    const core = fakeCalendarCore()
    show(core)
    await choose('google')
    fireEvent.change(await screen.findByLabelText(/^Client ID$/), { target: { value: 'cid' } })
    fireEvent.change(screen.getByLabelText(/Client secret/), { target: { value: 'fake-secret' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Google Calendar' }))
    await cancelCloses(core, await screen.findByRole('dialog', { name: 'Sign in' }))
  })
})
