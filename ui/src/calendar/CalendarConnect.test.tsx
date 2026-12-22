import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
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

describe('use my own app registration brings the form to the user', () => {
  let scroll: Mock<Element['scrollIntoView']>
  beforeEach(() => {
    // jsdom has no layout, so no scrollIntoView of its own.
    scroll = vi.fn<Element['scrollIntoView']>()
    Element.prototype.scrollIntoView = scroll
  })
  afterEach(() => {
    delete (Element.prototype as Partial<Element>).scrollIntoView
  })

  const firstField = () => screen.getByRole('textbox', { name: 'Client ID' })
  const fromCard = () =>
    fireEvent.click(screen.getByRole('button', { name: 'Use my own app registration for ana@example.com' }))
  const arrived = async () => {
    await waitFor(() => expect(firstField()).toHaveFocus())
    expect(scroll).toHaveBeenCalled()
  }

  it('when the vendor is already chosen, and again when its form is already open', async () => {
    vendorsAre(google)
    builtinGoogle()
    renderWithProviders(<CalendarConnect />)
    fromCard()
    await arrived()
    screen.getByRole('button', { name: 'Reconnect ana@example.com' }).focus()
    scroll.mockClear()
    fromCard()
    await arrived()
  })

  it('when the build has no built-in registration and the form is always shown', async () => {
    vendorsAre(google)
    builtinGoogle()
    renderWithProviders(<CalendarConnect />)
    expect(firstField()).not.toHaveFocus()
    expect(scroll).not.toHaveBeenCalled()
    fromCard()
    await arrived()
  })

  it('from the sign-in dialog', async () => {
    vendorsAre({ ...google, builtin_registration: true })
    vi.mocked(q.useSignInStatus).mockReturnValue(
      queryResult({ state: 'failed', code: 'registration_full', detail: null, account_id: null }) as never,
    )
    renderWithProviders(<CalendarConnect />)
    fireEvent.click(screen.getByRole('button', { name: 'Connect Google Calendar' }))
    await screen.findByRole('dialog', { name: 'Sign in' })
    fireEvent.click(screen.getByRole('button', { name: 'Use my own app registration' }))
    await arrived()
  })

  it('but not when Advanced is opened by hand, or the service is changed afterwards', async () => {
    vendorsAre(google, microsoft)
    builtinGoogle()
    renderWithProviders(<CalendarConnect />)
    fromCard()
    await arrived()
    scroll.mockClear()
    fireEvent.change(chosen(), { target: { value: 'microsoft' } })
    fireEvent.change(chosen(), { target: { value: 'google' } })
    expect(firstField()).not.toHaveFocus()
    expect(scroll).not.toHaveBeenCalled()
  })
})

describe('closing Advanced', () => {
  const trigger = () => screen.getByRole('button', { name: 'Advanced: use my own app registration' })
  const secret = () => screen.getByLabelText(/Client secret/)

  it('clears the typed secret and the problem', async () => {
    vendorsAre({ ...google, builtin_registration: true })
    start.mutateAsync.mockRejectedValue(new CoreApiError('invalid_registration', 'Not valid.'))
    renderWithProviders(<CalendarConnect />)
    fireEvent.click(trigger())
    fireEvent.change(await screen.findByLabelText(/^Client ID$/), { target: { value: 'cid' } })
    fireEvent.change(secret(), { target: { value: 'fake-secret' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Google Calendar' }))
    expect(await screen.findByText('Not valid.')).toBeInTheDocument()
    fireEvent.change(secret(), { target: { value: 'fake-secret-again' } })
    fireEvent.click(trigger())
    // jsdom never ends the exit animation, so the closing part is still in the document.
    await waitFor(() => expect(screen.queryByText('Not valid.')).not.toBeInTheDocument())
    fireEvent.click(trigger())
    await waitFor(() => expect(secret()).toHaveValue(''))
    // What is not secret stays.
    expect(screen.getByLabelText(/^Client ID$/)).toHaveValue('cid')
  })
})
