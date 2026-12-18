import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import { SETUP_GUIDE_URL } from './links'
import * as q from './queries'
import SignInDialog from './SignInDialog'
import { useSignInStore } from './store'
import { mutation, queryResult } from './test-helpers'

vi.mock('./queries')

type Status = { state: 'waiting' | 'done' | 'failed' | 'cancelled'; code: string | null; detail: string | null }
const status = (state: Status['state'], code: string | null = null, detail: string | null = null) =>
  vi.mocked(q.useSignInStatus).mockReturnValue(queryResult({ state, code, detail, account_id: null }) as never)

let cancel: ReturnType<typeof mutation>
let guide: ReturnType<typeof mutation>
beforeEach(() => {
  vi.resetAllMocks()
  cancel = mutation()
  guide = mutation()
  vi.mocked(q.useCancelSignIn).mockReturnValue(cancel as never)
  vi.mocked(q.useOpenSetupGuide).mockReturnValue(guide as never)
  useSignInStore.setState({ sessionId: 's1' })
})

const manual = 'https://login.example.test/authorize?state=abc'

it('shows nothing without a sign-in', () => {
  useSignInStore.setState({ sessionId: null })
  status('waiting')
  renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

describe('waiting', () => {
  it('says it is waiting and cancels', async () => {
    status('waiting')
    const onClose = vi.fn()
    renderWithProviders(<SignInDialog launch={{ url: manual, opened: true }} onClose={onClose} />)
    const dialog = await screen.findByRole('dialog', { name: 'Sign in' })
    expect(dialog).toHaveTextContent('Waiting for you to finish signing in in your browser')
    expect(q.useSignInStatus).toHaveBeenCalledWith('s1')
    expect(screen.queryByText(manual)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(cancel.mutateAsync).toHaveBeenCalledWith('s1'))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('shows the address as selectable text when the browser did not open', async () => {
    status('waiting')
    renderWithProviders(<SignInDialog launch={{ url: manual, opened: false }} onClose={vi.fn()} />)
    const address = await screen.findByText(manual)
    expect(address).toHaveStyle({ userSelect: 'all' })
    expect(address.closest('a')).toBeNull()
    expect(screen.getByRole('dialog')).toHaveTextContent('could not be opened')
  })

  it('keeps the address in the component only', async () => {
    status('waiting')
    renderWithProviders(<SignInDialog launch={{ url: manual, opened: false }} onClose={vi.fn()} />)
    await screen.findByText(manual)
    expect(JSON.stringify(useSignInStore.getState())).not.toContain('login.example.test')
    expect(JSON.stringify(window.localStorage)).not.toContain('login.example.test')
    expect(JSON.stringify(window.sessionStorage)).not.toContain('login.example.test')
  })
})

describe('end states', () => {
  it('says the account was connected', async () => {
    status('done')
    const onClose = vi.fn()
    renderWithProviders(<SignInDialog launch={null} onClose={onClose} />)
    expect(await screen.findByRole('dialog')).toHaveTextContent('Account connected')
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(onClose).toHaveBeenCalled()
  })

  const texts: [string, string | null, RegExp][] = [
    ['failed', 'admin_approval_needed', /An administrator of your organisation must approve this app.*Calendars\.Read, User\.Read and offline_access/],
    ['failed', 'blocked_by_policy', /Blocked by Conditional Access/],
    ['failed', 'reconnect_needed', /Access was revoked.*Testing mode.*7 days/],
    ['failed', 'different_account', /You signed in to a different account/],
    ['failed', 'sign_in_timeout', /did not finish within 10 minutes/],
    ['cancelled', 'sign_in_cancelled', /Sign-in was cancelled/],
    ['failed', 'vendor_unreachable', /Could not reach the vendor/],
    ['failed', 'sign_in_failed', /Sign-in did not succeed/],
  ]
  it.each(texts)('%s / %s shows its fixed text', async (state, code, text) => {
    status(state as Status['state'], code, 'VENDOR TEXT that must not be shown')
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    expect(screen.queryByText(/VENDOR TEXT/)).not.toBeInTheDocument()
  })

  it('shows the core text for a code it does not know', async () => {
    status('failed', 'brand_new_code', 'The core says something new.')
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('The core says something new.')
  })

  it('has a generic text for an unknown code without detail', async () => {
    status('failed', 'brand_new_code', null)
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Sign-in did not succeed. No account was added.')
  })

  it.each(['admin_approval_needed', 'reconnect_needed'])('has the setup guide button on %s', async (code) => {
    status('failed', code)
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    const alert = await screen.findByRole('alert')
    fireEvent.click(within(alert).getByRole('button', { name: 'How to set up an app registration' }))
    await waitFor(() => expect(guide.mutateAsync).toHaveBeenCalled())
  })

  it.each(['blocked_by_policy', 'sign_in_timeout', 'different_account'])('has no setup guide button on %s', async (code) => {
    status('failed', code)
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    await screen.findByRole('alert')
    expect(screen.queryByRole('button', { name: 'How to set up an app registration' })).not.toBeInTheDocument()
  })

  it('shows the guide address where the core could not open it', async () => {
    status('failed', 'admin_approval_needed')
    guide.mutateAsync.mockRejectedValue(new CoreApiError('open_failed', 'x'))
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'How to set up an app registration' }))
    expect(await screen.findByText(SETUP_GUIDE_URL)).toBeInTheDocument()
  })
})

it('closes the sign-in session when closed from the end state', async () => {
  status('failed', 'sign_in_failed')
  const onClose = vi.fn(() => act(() => useSignInStore.getState().close()))
  renderWithProviders(<SignInDialog launch={null} onClose={onClose} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
  expect(onClose).toHaveBeenCalled()
  expect(useSignInStore.getState().sessionId).toBeNull()
})
