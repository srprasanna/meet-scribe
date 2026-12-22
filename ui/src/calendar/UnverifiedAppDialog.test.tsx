import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders } from '../test-utils'
import CalendarConnect from './CalendarConnect'
import * as q from './queries'
import { useSignInStore } from './store'
import { account, google, microsoft, mutation, queryResult, type Account, type Vendor } from './test-helpers'
import UnverifiedAppDialog from './UnverifiedAppDialog'

vi.mock('./queries')
vi.mock('./CalendarChoice', () => ({ default: () => null }))

const TITLE = 'Before you sign in to Google'
const BODY =
  'Google may show "Google hasn\'t verified this app", because Meet Scribe\'s registration is not yet verified. ' +
  'Meet Scribe asks only to read your calendar and your name and email address: it cannot change anything. ' +
  'To continue, choose Advanced on that page, then the link to go to Meet Scribe.'

describe('the dialog', () => {
  it('says what Google may show, with Cancel focused', async () => {
    const onCancel = vi.fn()
    const onContinue = vi.fn()
    renderWithProviders(<UnverifiedAppDialog onCancel={onCancel} onContinue={onContinue} />)
    const dialog = await screen.findByRole('dialog', { name: TITLE })
    expect(dialog).toHaveAccessibleDescription(BODY)
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Continue' }))
    expect(onContinue).toHaveBeenCalledOnce()
    expect(onCancel).not.toHaveBeenCalled()
  })

  it('cancels on Cancel and on Escape', async () => {
    const onCancel = vi.fn()
    renderWithProviders(<UnverifiedAppDialog onCancel={onCancel} onContinue={vi.fn()} />)
    const dialog = await screen.findByRole('dialog', { name: TITLE })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(onCancel).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(dialog, { key: 'Escape' })
    await waitFor(() => expect(onCancel).toHaveBeenCalledTimes(2))
  })
})

describe('before a sign-in', () => {
  const warned: Vendor = { ...google, builtin_registration: true, builtin_warns_unverified: true }
  let start: ReturnType<typeof mutation>
  let reconnect: ReturnType<typeof mutation>

  const vendorsAre = (...vendors: Vendor[]) =>
    vi.mocked(q.useVendors).mockReturnValue(queryResult({ vendors }) as never)
  const accountIs = (over: Partial<Account>) =>
    vi.mocked(q.useAccounts).mockReturnValue(
      queryResult({ accounts: [account({ vendor_id: 'google', state: 'needsReconnect', ...over })] }) as never,
    )

  beforeEach(() => {
    vi.resetAllMocks()
    useSignInStore.setState({ sessionId: null })
    start = mutation({ id: 's1', url: 'https://login.example.test/', opened: true })
    reconnect = mutation({ id: 's2', url: 'https://re.example.test/', opened: true })
    vendorsAre(warned)
    vi.mocked(q.useAccounts).mockReturnValue(queryResult({ accounts: [] }) as never)
    vi.mocked(q.useStartSignIn).mockReturnValue(start as never)
    vi.mocked(q.useReconnect).mockReturnValue(reconnect as never)
    vi.mocked(q.useCancelSignIn).mockReturnValue(mutation() as never)
    vi.mocked(q.useRemoveAccount).mockReturnValue(mutation() as never)
    vi.mocked(q.useOpenSetupGuide).mockReturnValue(mutation() as never)
    vi.mocked(q.useSignInStatus).mockReturnValue(
      queryResult({ state: 'waiting', code: null, detail: null, account_id: null }) as never,
    )
  })

  const connect = () => fireEvent.click(screen.getByRole('button', { name: 'Connect Google Calendar' }))
  const reconnectIt = () => fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
  const warning = () => screen.findByRole('dialog', { name: TITLE })
  const answer = async (name: 'Cancel' | 'Continue') =>
    fireEvent.click(within(await warning()).getByRole('button', { name }))
  const gone = () => waitFor(() => expect(screen.queryByRole('dialog', { name: TITLE })).not.toBeInTheDocument())

  it('asks before a built-in connect and sends nothing until answered', async () => {
    renderWithProviders(<CalendarConnect />)
    connect()
    await warning()
    expect(start.mutateAsync).not.toHaveBeenCalled()
  })

  it('sends nothing on Cancel', async () => {
    renderWithProviders(<CalendarConnect />)
    connect()
    await answer('Cancel')
    await gone()
    expect(start.mutateAsync).not.toHaveBeenCalled()
  })

  it.each(['Cancel', 'Escape'] as const)('gives the focus back to the button that opened it on %s', async (how) => {
    accountIs({ registration_source: 'builtin' })
    renderWithProviders(<CalendarConnect />)
    for (const name of ['Connect Google Calendar', 'Reconnect ana@example.com']) {
      const opener = screen.getByRole('button', { name })
      // A keyboard press is on the focused button; fireEvent.click does not focus it.
      opener.focus()
      fireEvent.click(opener)
      const dialog = await warning()
      const cancel = within(dialog).getByRole('button', { name: 'Cancel' })
      // The dialog has taken the focus, and its focus trap is in place.
      await waitFor(() => expect(cancel).toHaveFocus())
      await new Promise((resolve) => setTimeout(resolve, 50))
      if (how === 'Cancel') fireEvent.click(cancel)
      else fireEvent.keyDown(dialog, { key: 'Escape' })
      await gone()
      await waitFor(() => expect(opener).toHaveFocus())
    }
  })

  it('connects once on Continue', async () => {
    renderWithProviders(<CalendarConnect />)
    connect()
    await answer('Continue')
    await gone()
    expect(start.mutateAsync).toHaveBeenCalledExactlyOnceWith({
      vendor_id: 'google',
      values: {},
      use_own_registration: false,
    })
    await waitFor(() => expect(useSignInStore.getState().sessionId).toBe('s1'))
  })

  it('connects at once when the vendor does not warn', () => {
    vendorsAre({ ...warned, builtin_warns_unverified: false })
    renderWithProviders(<CalendarConnect />)
    connect()
    expect(start.mutateAsync).toHaveBeenCalledOnce()
    expect(screen.queryByRole('dialog', { name: TITLE })).not.toBeInTheDocument()
  })

  it('never asks for an own registration', async () => {
    renderWithProviders(<CalendarConnect />)
    fireEvent.click(screen.getByRole('button', { name: 'Advanced: use my own app registration' }))
    fireEvent.change(await screen.findByLabelText(/^Client ID$/), { target: { value: 'cid' } })
    fireEvent.change(screen.getByLabelText(/Client secret/), { target: { value: 'fake-secret' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Google Calendar' }))
    expect(start.mutateAsync).toHaveBeenCalledOnce()
    expect(screen.queryByRole('dialog', { name: TITLE })).not.toBeInTheDocument()
  })

  it('asks before reconnecting a built-in account, then reconnects once', async () => {
    accountIs({ registration_source: 'builtin' })
    renderWithProviders(<CalendarConnect />)
    reconnectIt()
    await warning()
    expect(reconnect.mutateAsync).not.toHaveBeenCalled()
    await answer('Continue')
    await gone()
    expect(reconnect.mutateAsync).toHaveBeenCalledExactlyOnceWith('a1')
    await waitFor(() => expect(useSignInStore.getState().sessionId).toBe('s2'))
  })

  it('reconnects nothing on Cancel', async () => {
    accountIs({ registration_source: 'builtin' })
    renderWithProviders(<CalendarConnect />)
    reconnectIt()
    await answer('Cancel')
    await gone()
    expect(reconnect.mutateAsync).not.toHaveBeenCalled()
    expect(screen.getAllByRole('alert')).toHaveLength(1) // the account's state only
    expect(useSignInStore.getState().sessionId).toBeNull()
  })

  it('shows why a reconnect did not start after Continue', async () => {
    accountIs({ registration_source: 'builtin' })
    reconnect.mutateAsync.mockRejectedValue(new Error('nope'))
    renderWithProviders(<CalendarConnect />)
    reconnectIt()
    await answer('Continue')
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2))
  })

  it('reconnects an own-registration account at once', () => {
    accountIs({ registration_source: 'own' })
    renderWithProviders(<CalendarConnect />)
    reconnectIt()
    expect(reconnect.mutateAsync).toHaveBeenCalledExactlyOnceWith('a1')
    expect(screen.queryByRole('dialog', { name: TITLE })).not.toBeInTheDocument()
  })

  it("goes by the account's vendor, not the one chosen in the form", async () => {
    vendorsAre({ ...microsoft, builtin_registration: true }, warned)
    accountIs({ registration_source: 'builtin' })
    renderWithProviders(<CalendarConnect />)
    reconnectIt()
    await warning()
    expect(reconnect.mutateAsync).not.toHaveBeenCalled()
  })

  it.each([
    ['are loading', { data: undefined, error: null, isPending: true }],
    ['could not be loaded', { data: undefined, error: new Error('down'), isPending: false }],
  ])('blocks only a built-in Reconnect while the vendors %s', (_, result) => {
    vi.mocked(q.useVendors).mockReturnValue(result as never)
    vi.mocked(q.useAccounts).mockReturnValue(
      queryResult({
        accounts: [
          account({ vendor_id: 'google', registration_source: 'builtin' }),
          account({ id: 'a2', vendor_id: 'google', address: 'bo@example.org', registration_source: 'own' }),
        ],
      }) as never,
    )
    renderWithProviders(<CalendarConnect />)
    expect(screen.getByRole('button', { name: 'Reconnect ana@example.com' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect bo@example.org' }))
    expect(reconnect.mutateAsync).toHaveBeenCalledExactlyOnceWith('a2')
  })
})
