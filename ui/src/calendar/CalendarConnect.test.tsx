import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import CalendarConnect from './CalendarConnect'
import * as q from './queries'
import { useSignInStore } from './store'
import { account, google, microsoft, mutation, queryResult } from './test-helpers'

vi.mock('./queries')
vi.mock('./CalendarChoice', () => ({ default: () => null }))

let start: ReturnType<typeof mutation>
let reconnect: ReturnType<typeof mutation>

beforeEach(() => {
  vi.resetAllMocks()
  useSignInStore.setState({ sessionId: null })
  start = mutation({ id: 's1', url: 'https://login.example.test/', opened: true })
  reconnect = mutation({ id: 's2', url: 'https://re.example.test/', opened: true })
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

const vendorsAre = (...vendors: (typeof google)[]) =>
  vi.mocked(q.useVendors).mockReturnValue(queryResult({ vendors }) as never)
const ownForm = () => screen.findByRole('form', { name: 'Google Calendar app registration' })
const chosen = () => screen.getByRole('combobox', { name: 'Calendar service' })
const builtinGoogle = () =>
  vi.mocked(q.useAccounts).mockReturnValue(
    queryResult({ accounts: [account({ vendor_id: 'google', registration_source: 'builtin' })] }) as never,
  )

describe('use my own app registration', () => {
  it("chooses the account's vendor, from a card", async () => {
    vendorsAre(microsoft, google)
    builtinGoogle()
    renderWithProviders(<CalendarConnect />)
    fireEvent.click(screen.getByRole('button', { name: 'Use my own app registration for ana@example.com' }))
    expect(await ownForm()).toBeInTheDocument()
    expect(chosen()).toHaveValue('google')
  })

  it('opens the advanced form, from a reconnect that found no built-in registration', async () => {
    // The vendor list was read while there still was a built-in registration.
    vendorsAre(microsoft, { ...google, builtin_registration: true })
    builtinGoogle()
    reconnect.mutateAsync.mockRejectedValue(new CoreApiError('builtin_registration_unavailable', 'None here.'))
    renderWithProviders(<CalendarConnect />)
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect ana@example.com' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use my own app registration' }))
    expect(await ownForm()).toBeInTheDocument()
    expect(chosen()).toHaveValue('google')
  })

  it.each(['connect', 'reconnect'] as const)(
    'ends the sign-in and opens the advanced form when the registration is full (%s)',
    async (how) => {
      vendorsAre(microsoft, { ...google, builtin_registration: true })
      if (how === 'reconnect') builtinGoogle()
      vi.mocked(q.useSignInStatus).mockReturnValue(
        queryResult({ state: 'failed', code: 'registration_full', detail: null, account_id: null }) as never,
      )
      renderWithProviders(<CalendarConnect />)
      if (how === 'connect') fireEvent.change(chosen(), { target: { value: 'google' } })
      fireEvent.click(
        screen.getByRole('button', {
          name: how === 'connect' ? 'Connect Google Calendar' : 'Reconnect ana@example.com',
        }),
      )
      await screen.findByRole('dialog', { name: 'Sign in' })
      fireEvent.click(screen.getByRole('button', { name: 'Use my own app registration' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      expect(useSignInStore.getState().sessionId).toBeNull()
      expect(await ownForm()).toBeInTheDocument()
      expect(chosen()).toHaveValue('google')
    },
  )
})
