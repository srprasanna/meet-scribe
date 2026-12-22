import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import AccountList from './AccountList'
import * as q from './queries'
import { account, google, microsoft, mutation, queryResult, type Account } from './test-helpers'

vi.mock('./queries')
vi.mock('./CalendarChoice', () => ({ default: ({ accountId }: { accountId: string }) => <p>Calendars of {accountId}</p> }))

let onReconnect: Mock<(account: Account) => Promise<unknown>>
let onUseOwn: Mock<(vendorId: string) => void>
let remove: ReturnType<typeof mutation>
let guide: ReturnType<typeof mutation>
beforeEach(() => {
  vi.resetAllMocks()
  onReconnect = vi.fn<(account: Account) => Promise<unknown>>().mockResolvedValue({ id: 's9', url: 'https://x.example.test/', opened: false })
  onUseOwn = vi.fn<(vendorId: string) => void>()
  vi.mocked(q.useVendors).mockReturnValue(queryResult({ vendors: [microsoft, google] }) as never)
  remove = mutation()
  guide = mutation()
  vi.mocked(q.useRemoveAccount).mockReturnValue(remove as never)
  vi.mocked(q.useOpenSetupGuide).mockReturnValue(guide as never)
})

const renderList = (props: Partial<ComponentProps<typeof AccountList>> = {}) =>
  renderWithProviders(<AccountList onReconnect={onReconnect} onUseOwn={onUseOwn} reconnecting={false} {...props} />)

const list = (...accounts: ReturnType<typeof account>[]) =>
  vi.mocked(q.useAccounts).mockReturnValue(queryResult({ accounts }) as never)

describe('listing', () => {
  it('says there are no accounts', () => {
    list()
    renderList()
    expect(screen.getByText('No calendar accounts are connected yet.')).toBeInTheDocument()
  })

  it('lists two accounts with address, state and last sync', () => {
    list(
      account(),
      account({
        id: 'a2',
        vendor_id: 'google',
        address: 'bo@example.org',
        display_name: 'Bo',
        state: 'blocked',
        state_text: 'Blocked by Conditional Access. Ask your administrator.',
        last_sync_at: null,
      }),
    )
    renderList()
    const items = screen.getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveTextContent('ana@example.com')
    expect(items[0]).toHaveTextContent('Connected.')
    expect(items[0]).toHaveTextContent('Microsoft 365')
    expect(items[1]).toHaveTextContent('Google Calendar')
    expect(items[0]).toHaveTextContent(/Last synced: .*2026/)
    expect(items[1]).toHaveTextContent('bo@example.org')
    expect(items[1]).toHaveTextContent('Blocked by Conditional Access.')
    expect(items[1]).toHaveTextContent('Not synced yet')
    expect(within(items[1]!).getByRole('alert')).toBeInTheDocument()
    expect(within(items[0]!).getByRole('status')).toBeInTheDocument()
  })

  it('shows the registration with the client secret as the core masked it, never as a field', () => {
    list(account({ vendor_id: 'google', registration: { client_id: 'cid', authority: null, client_secret: '••••wxyz' } }))
    renderList()
    expect(screen.getByText('Client secret: ••••wxyz')).toBeInTheDocument()
    expect(screen.queryByLabelText(/secret/i)).not.toBeInTheDocument()
  })

  it('renders markup in a name as text and bounds it', () => {
    const name = `<img src=x onerror=alert(1)>${'n'.repeat(500)}`
    list(account({ display_name: name }))
    const { container } = renderList()
    expect(container.querySelector('img')).toBeNull()
    expect(screen.getByText(/<img src=x/).textContent!.length).toBeLessThanOrEqual(201)
  })

  it('falls back to the vendor id when the vendors are not known', () => {
    vi.mocked(q.useVendors).mockReturnValue({ data: undefined, error: null, isPending: true } as never)
    list(account({ vendor_id: 'newvendor' }))
    renderList()
    expect(screen.getByText('newvendor')).toBeInTheDocument()
  })

  it('shows calendars that could not be read', () => {
    list(account({ calendars_unreachable: true, missing_calendars: ['x'] }))
    renderList()
    expect(screen.getByText(/Some calendars could not be reached/)).toBeInTheDocument()
    expect(screen.getByText(/1 chosen calendar is no longer there/)).toBeInTheDocument()
  })

  it('offers the calendar choice for a working account only', () => {
    list(account(), account({ id: 'a2', state: 'needsReconnect' }))
    renderList()
    expect(screen.getByText('Calendars of a1')).toBeInTheDocument()
    expect(screen.queryByText('Calendars of a2')).not.toBeInTheDocument()
  })

  it('shows a list that cannot be loaded', () => {
    vi.mocked(q.useAccounts).mockReturnValue({
      data: undefined,
      isPending: false,
      error: new CoreApiError('data_unavailable', 'Your data cannot be used at the moment.'),
    } as never)
    renderList()
    expect(screen.getByRole('alert')).toHaveTextContent('Your data cannot be used at the moment.')
  })
})

describe('setup guide button on the alerts', () => {
  it.each(['adminApprovalNeeded', 'needsReconnect'] as const)('is on the %s alert', async (state) => {
    list(account({ state, state_text: 'Something to fix.' }))
    renderList()
    const alert = screen.getByRole('alert')
    fireEvent.click(within(alert).getByRole('button', { name: 'How to set up an app registration' }))
    await waitFor(() => expect(guide.mutateAsync).toHaveBeenCalled())
  })

  it.each(['working', 'blocked', 'unreachable'] as const)('is not on the %s alert', (state) => {
    list(account({ state }))
    renderList()
    expect(screen.queryByRole('button', { name: 'How to set up an app registration' })).not.toBeInTheDocument()
  })
})

describe('reconnect', () => {
  it('starts a sign-in for the account and hands over what came back', async () => {
    list(account({ state: 'needsReconnect' }))
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
    await waitFor(() => expect(onReconnect).toHaveBeenCalledWith(account({ state: 'needsReconnect' })))
  })

  it('is disabled while a reconnect starts', () => {
    list(account())
    renderList({ reconnecting: true })
    expect(screen.getByRole('button', { name: 'Reconnect ana@example.com' })).toBeDisabled()
  })

  it('shows why a reconnect did not start', async () => {
    list(account())
    onReconnect.mockRejectedValue(new CoreApiError('sign_in_unavailable', 'Sign-in cannot start now.'))
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
    expect(await screen.findByText('Sign-in cannot start now.')).toBeInTheDocument()
  })
})

describe('a reconnect that cannot use the stored registration', () => {
  const useOwn = { name: 'Use my own app registration' }

  it('offers the own registration form by the error', async () => {
    list(account({ vendor_id: 'google', state: 'needsReconnect' }))
    onReconnect.mockRejectedValue(new CoreApiError('missing_registration', 'Fill in all required fields.'))
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
    expect(await screen.findByText('Fill in all required fields.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', useOwn))
    expect(onUseOwn).toHaveBeenCalledWith('google')
  })

  it('offers nothing for another error', async () => {
    list(account({ state: 'needsReconnect' }))
    onReconnect.mockRejectedValue(new CoreApiError('sign_in_unavailable', 'Sign-in cannot start now.'))
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
    await screen.findByText('Sign-in cannot start now.')
    expect(screen.queryByRole('button', useOwn)).not.toBeInTheDocument()
  })
})

describe('remove', () => {
  it('asks first, then removes', async () => {
    list(account(), account({ id: 'a2', address: 'bo@example.org' }))
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Remove bo@example.org' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('bo@example.org')
    expect(remove.mutateAsync).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove account' }))
    await waitFor(() => expect(remove.mutateAsync).toHaveBeenCalledWith('a2'))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
  })

  it('removes nothing when cancelled', async () => {
    list(account())
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Remove ana@example.com' }))
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }))
    expect(remove.mutateAsync).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
  })

  it('shows why a removal failed', async () => {
    list(account())
    remove.mutateAsync.mockRejectedValue(new CoreApiError('remove_failed', 'The account could not be removed.'))
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Remove ana@example.com' }))
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove account' }))
    expect(await screen.findByText('The account could not be removed.')).toBeInTheDocument()
  })

  it('shows an account being removed and offers nothing more', () => {
    list(account({ removing: true }))
    renderList()
    expect(screen.getByText('Removing…')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Remove ana@example.com' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reconnect ana@example.com' })).not.toBeInTheDocument()
  })
})

describe('the registration used', () => {
  const builtin = { registration_source: 'builtin', registration: { client_id: '', authority: null, client_secret: null } } as const
  const useOwn = () => screen.queryByRole('button', { name: /^Use my own app registration/ })
  const vendorsHaveBuiltin = () =>
    vi.mocked(q.useVendors).mockReturnValue(
      queryResult({ vendors: [{ ...microsoft, builtin_registration: true }, google] }) as never,
    )

  it("says an account uses Meet Scribe's built-in one, with no values", () => {
    vendorsHaveBuiltin()
    list(account(builtin))
    renderList()
    const card = screen.getByRole('listitem')
    expect(card).toHaveTextContent("Registration: Meet Scribe's built-in")
    expect(card).not.toHaveTextContent(/Client ID|Authority|Client secret/)
    expect(useOwn()).not.toBeInTheDocument()
  })

  it('says an account uses its own, above its values', () => {
    list(account())
    renderList()
    const card = screen.getByRole('listitem')
    expect(card).toHaveTextContent(/Registration: your own.*Client ID: .*Authority: common/)
    expect(useOwn()).not.toBeInTheDocument()
  })

  it('offers the own registration where this build has no built-in one', () => {
    list(account(builtin))
    renderList()
    const button = screen.getByRole('button', { name: 'Use my own app registration for ana@example.com' })
    expect(button).toHaveTextContent('Use my own app registration')
    fireEvent.click(button)
    expect(onUseOwn).toHaveBeenCalledExactlyOnceWith('microsoft')
  })

  it.each([
    ['the vendors are not known', () => vi.mocked(q.useVendors).mockReturnValue({ data: undefined, error: null, isPending: true } as never), {}],
    ['the account is being removed', () => {}, { removing: true }],
  ])('does not offer it while %s', (_, arrange, over) => {
    arrange()
    list(account({ ...builtin, ...over }))
    renderList()
    expect(useOwn()).not.toBeInTheDocument()
  })

  it('offers it beside the error when Reconnect finds no built-in registration', async () => {
    vendorsHaveBuiltin()
    list(account(builtin))
    onReconnect.mockRejectedValue(
      new CoreApiError('builtin_registration_unavailable', 'This build has no built-in registration for Microsoft 365.'),
    )
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
    expect(await screen.findByText(/This build has no built-in registration/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Use my own app registration' }))
    expect(onUseOwn).toHaveBeenCalledExactlyOnceWith('microsoft')
    expect(screen.queryByText(/This build has no built-in registration/)).not.toBeInTheDocument()
  })

  it('does not offer it beside another error', async () => {
    vendorsHaveBuiltin()
    list(account(builtin))
    onReconnect.mockRejectedValue(new CoreApiError('sign_in_unavailable', 'Sign-in cannot start now.'))
    renderList()
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
    expect(await screen.findByText('Sign-in cannot start now.')).toBeInTheDocument()
    expect(useOwn()).not.toBeInTheDocument()
  })
})
