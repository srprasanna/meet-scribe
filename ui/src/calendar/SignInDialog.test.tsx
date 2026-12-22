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
    renderWithProviders(<SignInDialog launch={{ url: manual, opened: true, vendorId: 'google', builtin: false }} onClose={onClose} />)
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
    renderWithProviders(<SignInDialog launch={{ url: manual, opened: false, vendorId: 'google', builtin: false }} onClose={vi.fn()} />)
    const address = await screen.findByText(manual)
    expect(address).toHaveStyle({ userSelect: 'all' })
    expect(address.closest('a')).toBeNull()
    expect(screen.getByRole('dialog')).toHaveTextContent('could not be opened')
  })

  it('keeps the address in the component only', async () => {
    status('waiting')
    renderWithProviders(<SignInDialog launch={{ url: manual, opened: false, vendorId: 'google', builtin: false }} onClose={vi.fn()} />)
    await screen.findByText(manual)
    expect(JSON.stringify(useSignInStore.getState())).not.toContain('login.example.test')
    expect(JSON.stringify(window.localStorage)).not.toContain('login.example.test')
    expect(JSON.stringify(window.sessionStorage)).not.toContain('login.example.test')
  })
})

describe('closing', () => {
  it('Escape while waiting cancels the session, then closes', async () => {
    status('waiting')
    const onClose = vi.fn()
    renderWithProviders(<SignInDialog launch={null} onClose={onClose} />)
    fireEvent.keyDown(await screen.findByRole('dialog'), { key: 'Escape' })
    await waitFor(() => expect(cancel.mutateAsync).toHaveBeenCalledWith('s1'))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })

  it('a click outside the dialog does not close it', async () => {
    status('waiting')
    const onClose = vi.fn()
    renderWithProviders(<SignInDialog launch={null} onClose={onClose} />)
    await screen.findByRole('dialog')
    fireEvent.pointerDown(document.body)
    fireEvent.click(document.body)
    expect(cancel.mutateAsync).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('focuses Cancel while waiting', async () => {
    status('waiting')
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    await screen.findByRole('dialog')
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus()
  })

  it('focuses Close at an end state', async () => {
    status('failed', 'sign_in_failed')
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    await screen.findByRole('dialog')
    expect(screen.getByRole('button', { name: 'Close' })).toHaveFocus()
  })

  it('closes even when cancelling the session fails', async () => {
    status('waiting')
    cancel.mutateAsync.mockRejectedValue(new Error('gone'))
    const onClose = vi.fn()
    renderWithProviders(<SignInDialog launch={null} onClose={onClose} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })
})

describe('a status that cannot be read', () => {
  it('does not wait for ever: says so, and Close cancels the session', async () => {
    vi.mocked(q.useSignInStatus).mockReturnValue({
      data: undefined,
      error: new CoreApiError('data_unavailable', 'Not now.'),
      isPending: false,
    } as never)
    const onClose = vi.fn()
    renderWithProviders(<SignInDialog launch={null} onClose={onClose} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not check the sign-in')
    expect(screen.queryByText(/Waiting for you/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(cancel.mutateAsync).toHaveBeenCalledWith('s1'))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })
})

describe('closing when the status cannot be read', () => {
  const unreadable = () =>
    vi.mocked(q.useSignInStatus).mockReturnValue({
      data: undefined,
      error: new CoreApiError('data_unavailable', 'Not now.'),
      isPending: false,
    } as never)

  it('Escape cancels the session once, then closes', async () => {
    unreadable()
    const onClose = vi.fn()
    renderWithProviders(<SignInDialog launch={null} onClose={onClose} />)
    fireEvent.keyDown(await screen.findByRole('dialog'), { key: 'Escape' })
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
    expect(cancel.mutateAsync).toHaveBeenCalledTimes(1)
    expect(cancel.mutateAsync).toHaveBeenCalledWith('s1')
  })

  it('a click outside does nothing', async () => {
    unreadable()
    const onClose = vi.fn()
    renderWithProviders(<SignInDialog launch={null} onClose={onClose} />)
    await screen.findByRole('dialog')
    fireEvent.pointerDown(document.body)
    fireEvent.click(document.body)
    expect(cancel.mutateAsync).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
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
    // For the two states the core words by registration, its text is shown when sent: none here.
    const byCore = code === 'admin_approval_needed' || code === 'reconnect_needed'
    status(state as Status['state'], code, byCore ? null : 'VENDOR TEXT that must not be shown')
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    expect(screen.queryByText(/VENDOR TEXT/)).not.toBeInTheDocument()
  })

  it('shows the core text for a code it does not know', async () => {
    status('failed', 'brand_new_code', 'The core says something new.')
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('The core says something new.')
  })

  it.each(['constructor', 'toString', '__proto__'])('takes the generic path for the code %s', async (code) => {
    status('failed', code, null)
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Sign-in did not succeed. No account was added.')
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

describe('failures told by the core', () => {
  const guideButton = { name: 'How to set up an app registration' }
  const useOwn = { name: 'Use my own app registration' }

  it.each(['admin_approval_needed', 'reconnect_needed'])("shows the core's own text for %s, with the guide", async (code) => {
    const detail = 'Ask your IT team to approve "Meet Scribe", or connect with your own app registration.'
    status('failed', code, detail)
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(detail)
    expect(within(alert).getByRole('button', guideButton)).toBeInTheDocument()
  })

  it('says the shared registration is full and offers the own one', async () => {
    status('failed', 'registration_full')
    const onUseOwn = vi.fn()
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} onUseOwn={onUseOwn} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Meet Scribe's shared Google registration is full. Use your own app registration to connect.",
    )
    fireEvent.click(screen.getByRole('button', useOwn))
    expect(onUseOwn).toHaveBeenCalledOnce()
  })

  const builtinText =
    "Could not sign in with Meet Scribe's registration. Try again, or use your own app registration."
  const launch = (builtin: boolean) => ({ url: manual, opened: true, vendorId: 'microsoft', builtin })

  it('says a failed built-in sign-in in its own words and offers the own registration', async () => {
    status('failed', 'sign_in_failed', builtinText)
    const onUseOwn = vi.fn()
    renderWithProviders(<SignInDialog launch={launch(true)} onClose={vi.fn()} onUseOwn={onUseOwn} />)
    expect((await screen.findByRole('alert')).textContent).toBe(builtinText)
    fireEvent.click(screen.getByRole('button', useOwn))
    expect(onUseOwn).toHaveBeenCalledOnce()
  })

  it("shows the core's words for it, not its own copy", async () => {
    status('failed', 'sign_in_failed', 'What the core says.')
    renderWithProviders(<SignInDialog launch={launch(true)} onClose={vi.fn()} onUseOwn={vi.fn()} />)
    expect((await screen.findByRole('alert')).textContent).toBe('What the core says.')
  })

  it('keeps the text of a failed own-registration sign-in', async () => {
    status('failed', 'sign_in_failed')
    renderWithProviders(<SignInDialog launch={launch(false)} onClose={vi.fn()} onUseOwn={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Sign-in did not succeed. Check the app registration values, then try again.',
    )
    expect(screen.queryByRole('button', useOwn)).not.toBeInTheDocument()
  })

  it.each([
    ['another failure', 'sign_in_failed', vi.fn()],
    ['no way to open the form', 'registration_full', undefined],
  ])('has no own-registration button with %s', async (_, code, onUseOwn) => {
    status('failed', code)
    renderWithProviders(<SignInDialog launch={null} onClose={vi.fn()} onUseOwn={onUseOwn} />)
    await screen.findByRole('alert')
    expect(screen.queryByRole('button', useOwn)).not.toBeInTheDocument()
  })
})
