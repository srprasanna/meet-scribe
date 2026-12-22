import { Box } from '@chakra-ui/react'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import AccountSettings from './AccountSettings'
import * as q from './queries'
import { useSignInStore } from './store'
import { account, google, GUID, microsoft, mutation, queryResult } from './test-helpers'

vi.mock('./queries')
vi.mock('./CalendarChoice', () => ({ default: () => null }))

let start: ReturnType<typeof mutation>
let reconnect: ReturnType<typeof mutation>
let cancel: ReturnType<typeof mutation>
beforeEach(() => {
  vi.resetAllMocks()
  useSignInStore.setState({ sessionId: null })
  start = mutation({ id: 's1', url: 'https://login.example.test/auth?state=z', opened: false })
  vi.mocked(q.useVendors).mockReturnValue(queryResult({ vendors: [microsoft, google] }) as never)
  vi.mocked(q.useAccounts).mockReturnValue(queryResult({ accounts: [account()] }) as never)
  vi.mocked(q.useStartSignIn).mockReturnValue(start as never)
  reconnect = mutation({ id: 's2', url: 'https://re.example.test/', opened: false })
  cancel = mutation()
  vi.mocked(q.useReconnect).mockReturnValue(reconnect as never)
  vi.mocked(q.useRemoveAccount).mockReturnValue(mutation() as never)
  vi.mocked(q.useCancelSignIn).mockReturnValue(cancel as never)
  vi.mocked(q.useOpenSetupGuide).mockReturnValue(mutation() as never)
  vi.mocked(q.useSignInStatus).mockReturnValue(
    queryResult({ state: 'waiting', code: null, detail: null, account_id: null }) as never,
  )
})

// A smoke test: it renders under each mode's class and checks behaviour, not colours (tokens are
// covered by the recipe tests).
describe.each(['light', 'dark'])('account settings, smoke test under the %s class', (mode) => {
  const renderIt = () =>
    renderWithProviders(
      <Box className={mode}>
        <AccountSettings />
      </Box>,
    )

  it('lists the accounts and the vendor choice, with the guide button', () => {
    renderIt()
    expect(screen.getByRole('heading', { name: 'Calendar accounts' })).toBeInTheDocument()
    expect(screen.getByText('ana@example.com')).toBeInTheDocument()
    const choice = screen.getByLabelText('Calendar service')
    expect(within(choice).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'Microsoft 365',
      'Google Calendar',
    ])
    expect(screen.getAllByRole('button', { name: 'How to set up an app registration' }).length).toBeGreaterThan(0)
  })

  it('starts a sign-in with the values, keeps only the id in the store and shows the manual address', async () => {
    renderIt()
    fireEvent.change(screen.getByLabelText(/Application \(client\) ID/), { target: { value: GUID } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
    await waitFor(() =>
      expect(start.mutateAsync).toHaveBeenCalledWith({ vendor_id: 'microsoft', values: { client_id: GUID }, use_own_registration: true }),
    )
    expect(await screen.findByText('https://login.example.test/auth?state=z')).toBeInTheDocument()
    expect(useSignInStore.getState().sessionId).toBe('s1')
    expect(JSON.stringify(useSignInStore.getState())).not.toContain('login.example')
  })

  it('sends the choice of registration', async () => {
    vi.mocked(q.useVendors).mockReturnValue(
      queryResult({ vendors: [{ ...microsoft, builtin_registration: true }, { ...google, builtin_registration: true }] }) as never,
    )
    vi.mocked(q.useSignInStatus).mockReturnValue(
      queryResult({ state: 'failed', code: 'sign_in_failed', detail: null, account_id: null }) as never,
    )
    renderIt()
    fireEvent.click(screen.getByRole('button', { name: 'Connect Microsoft 365' }))
    expect(start.mutateAsync).toHaveBeenLastCalledWith({ vendor_id: 'microsoft', values: {}, use_own_registration: false })
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Advanced: use my own app registration' }))
    fireEvent.change(await screen.findByLabelText(/Application \(client\) ID/), { target: { value: GUID } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
    expect(start.mutateAsync).toHaveBeenLastCalledWith({
      vendor_id: 'microsoft',
      values: { client_id: GUID },
      use_own_registration: true,
    })
  })

  it('closes Advanced when the calendar service changes', async () => {
    vi.mocked(q.useVendors).mockReturnValue(
      queryResult({ vendors: [{ ...microsoft, builtin_registration: true }, { ...google, builtin_registration: true }] }) as never,
    )
    renderIt()
    const advanced = () => screen.getByRole('button', { name: 'Advanced: use my own app registration' })
    fireEvent.click(advanced())
    await screen.findByLabelText(/Application \(client\) ID/)
    fireEvent.change(screen.getByLabelText('Calendar service'), { target: { value: 'google' } })
    expect(advanced()).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByLabelText(/Client secret/)).not.toBeInTheDocument()
  })

  it('starts nothing for a missing value', () => {
    renderIt()
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
    expect(screen.getByText('Application (client) ID is required.')).toBeInTheDocument()
    expect(start.mutateAsync).not.toHaveBeenCalled()
    expect(useSignInStore.getState().sessionId).toBeNull()
  })

  it('switches the form with the vendor, and never fills in a secret', () => {
    renderIt()
    fireEvent.change(screen.getByLabelText('Calendar service'), { target: { value: 'google' } })
    expect(screen.getByLabelText(/Client secret/)).toHaveAttribute('type', 'password')
    expect(screen.queryByText(/Mobile and desktop redirect/)).not.toBeInTheDocument()
  })

  it('shows the core error when the sign-in cannot start', async () => {
    start.mutateAsync.mockRejectedValue(new CoreApiError('invalid_registration', 'The app registration is not valid.'))
    renderIt()
    fireEvent.change(screen.getByLabelText(/Application \(client\) ID/), { target: { value: GUID } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
    expect(await screen.findByText('The app registration is not valid.')).toBeInTheDocument()
    expect(useSignInStore.getState().sessionId).toBeNull()
  })

  it('opens the dialog for a reconnect, with the address from the answer', async () => {
    vi.mocked(q.useAccounts).mockReturnValue(
      queryResult({ accounts: [account({ state: 'needsReconnect' })] }) as never,
    )
    renderIt()
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
    expect(await screen.findByText('https://re.example.test/')).toBeInTheDocument()
    expect(useSignInStore.getState().sessionId).toBe('s2')
  })

  it('clears the typed secret and resets the finished mutations when a sign-in ends', async () => {
    renderIt()
    fireEvent.change(screen.getByLabelText('Calendar service'), { target: { value: 'google' } })
    fireEvent.change(screen.getByLabelText(/^Client ID$/), { target: { value: 'cid' } })
    fireEvent.change(screen.getByLabelText(/Client secret/), { target: { value: 'hunter2' } })
    vi.mocked(q.useSignInStatus).mockReturnValue(
      queryResult({ state: 'failed', code: 'sign_in_failed', detail: null, account_id: null }) as never,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Google Calendar' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByLabelText(/Client secret/)).toHaveValue('')
    expect(start.reset).toHaveBeenCalled()
    expect(reconnect.reset).toHaveBeenCalled()
  })

  it('keeps the non-secret values after a cancelled sign-in', async () => {
    renderIt()
    fireEvent.change(screen.getByLabelText(/Application \(client\) ID/), { target: { value: GUID } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByLabelText(/Application \(client\) ID/)).toHaveValue(GUID)
  })

  it('does not cancel on unmount a session that already finished', async () => {
    const view = renderIt()
    fireEvent.change(screen.getByLabelText(/Application \(client\) ID/), { target: { value: GUID } })
    vi.mocked(q.useSignInStatus).mockReturnValue(
      queryResult({ state: 'done', code: null, detail: null, account_id: 'a9' }) as never,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
    await screen.findByText(/Account connected/)
    view.unmount()
    expect(cancel.mutateAsync).not.toHaveBeenCalled()
    expect(useSignInStore.getState().sessionId).toBeNull()
  })

  it('cancels the session and closes the store when the section goes away mid sign-in', async () => {
    const view = renderIt()
    fireEvent.change(screen.getByLabelText(/Application \(client\) ID/), { target: { value: GUID } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
    await screen.findByRole('dialog')
    view.unmount()
    expect(cancel.mutateAsync).toHaveBeenCalledWith('s1')
    expect(useSignInStore.getState().sessionId).toBeNull()
  })

  it('does not cancel a session it did not start when it goes away', () => {
    useSignInStore.setState({ sessionId: 'other' })
    renderIt().unmount()
    expect(cancel.mutateAsync).not.toHaveBeenCalled()
    expect(useSignInStore.getState().sessionId).toBe('other')
  })

  it('closes the dialog and forgets the address', async () => {
    renderIt()
    vi.mocked(q.useSignInStatus).mockReturnValue(
      queryResult({ state: 'failed', code: 'sign_in_failed', detail: null, account_id: null }) as never,
    )
    act(() => useSignInStore.getState().open('s7'))
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    await waitFor(() => expect(useSignInStore.getState().sessionId).toBeNull())
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})

it('says which registration accounts sign in with', () => {
  renderWithProviders(<AccountSettings />)
  expect(
    screen.getByText(/Each account signs in with Meet Scribe's registration, or with your own if you choose\./),
  ).toBeInTheDocument()
})

it('says when the vendors cannot be loaded', () => {
  vi.mocked(q.useVendors).mockReturnValue({
    data: undefined,
    isPending: false,
    error: new CoreApiError('data_unavailable', 'Your data cannot be used at the moment.'),
  } as never)
  renderWithProviders(<AccountSettings />)
  expect(screen.getByText('Your data cannot be used at the moment.')).toBeInTheDocument()
})
