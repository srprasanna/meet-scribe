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
beforeEach(() => {
  vi.resetAllMocks()
  useSignInStore.setState({ sessionId: null })
  start = mutation({ id: 's1', url: 'https://login.example.test/auth?state=z', opened: false })
  vi.mocked(q.useVendors).mockReturnValue(queryResult({ vendors: [microsoft, google] }) as never)
  vi.mocked(q.useAccounts).mockReturnValue(queryResult({ accounts: [account()] }) as never)
  vi.mocked(q.useStartSignIn).mockReturnValue(start as never)
  vi.mocked(q.useReconnect).mockReturnValue(mutation({ id: 's2', url: 'https://re.example.test/', opened: false }) as never)
  vi.mocked(q.useRemoveAccount).mockReturnValue(mutation() as never)
  vi.mocked(q.useCancelSignIn).mockReturnValue(mutation() as never)
  vi.mocked(q.useOpenSetupGuide).mockReturnValue(mutation() as never)
  vi.mocked(q.useSignInStatus).mockReturnValue(
    queryResult({ state: 'waiting', code: null, detail: null, account_id: null }) as never,
  )
})

describe.each(['light', 'dark'])('account settings (%s)', (mode) => {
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
      expect(start.mutateAsync).toHaveBeenCalledWith({ vendor_id: 'microsoft', values: { client_id: GUID } }),
    )
    expect(await screen.findByText('https://login.example.test/auth?state=z')).toBeInTheDocument()
    expect(useSignInStore.getState().sessionId).toBe('s1')
    expect(JSON.stringify(useSignInStore.getState())).not.toContain('login.example')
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

it('says when the vendors cannot be loaded', () => {
  vi.mocked(q.useVendors).mockReturnValue({
    data: undefined,
    isPending: false,
    error: new CoreApiError('data_unavailable', 'Your data cannot be used at the moment.'),
  } as never)
  renderWithProviders(<AccountSettings />)
  expect(screen.getByText('Your data cannot be used at the moment.')).toBeInTheDocument()
})
