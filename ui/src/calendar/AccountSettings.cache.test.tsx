import { ChakraProvider } from '@chakra-ui/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CoreContext } from '../api/client'
import { createQueryClient } from '../api/query-client'
import { system } from '../theme/system'
import AccountSettings from './AccountSettings'
import { useSignInStore } from './store'
import { account, google, microsoft } from './test-helpers'

// Real queries and a real query client over a fake core: what the mutation cache holds afterwards.
const URL_OUT = 'https://login.example.test/authorize?state=SECRET-STATE'
const SECRET = 'hunter2-client-secret'

const ok = (data?: unknown) => ({ data, response: { ok: true, status: 200 } })
const core = { GET: vi.fn(), POST: vi.fn(), PUT: vi.fn(), DELETE: vi.fn() }
let signIn: { state: string; code: string | null }

beforeEach(() => {
  vi.resetAllMocks()
  useSignInStore.setState({ sessionId: null })
  signIn = { state: 'failed', code: 'sign_in_failed' }
  core.GET.mockImplementation(async (path: string) => {
    if (path === '/calendar/vendors') return ok({ vendors: [microsoft, google] })
    if (path === '/calendar/accounts') return ok({ accounts: [account({ state: 'needsReconnect' })] })
    if (path === '/calendar/sign-ins/{sign_in_id}') {
      return ok({ ...signIn, detail: null, account_id: null })
    }
    return ok({})
  })
  core.POST.mockImplementation(async () => ok({ id: 's1', url: URL_OUT, opened: false }))
  core.DELETE.mockResolvedValue(ok())
})

function show() {
  const client = createQueryClient()
  render(
    <ChakraProvider value={system}>
      <CoreContext value={core as never}>
        <QueryClientProvider client={client}>
          <AccountSettings />
        </QueryClientProvider>
      </CoreContext>
    </ChakraProvider>,
  )
  return client
}

const held = (client: ReturnType<typeof show>) =>
  client
    .getMutationCache()
    .getAll()
    .filter((m) => JSON.stringify([m.state.data, m.state.variables]).match(/SECRET-STATE|hunter2/))

async function startGoogle() {
  fireEvent.change(await screen.findByLabelText('Calendar service'), { target: { value: 'google' } })
  fireEvent.change(screen.getByLabelText(/^Client ID$/), { target: { value: 'cid' } })
  fireEvent.change(screen.getByLabelText(/Client secret/), { target: { value: SECRET } })
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with Google Calendar' }))
}

describe('the mutation cache after a sign-in', () => {
  it.each([
    ['failed', { state: 'failed', code: 'sign_in_failed' }],
    ['successful', { state: 'done', code: null }],
  ])('holds neither the address nor the secret after a %s sign-in is closed', async (_name, status) => {
    signIn = status
    const client = show()
    await startGoogle()
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await waitFor(() => expect(held(client)).toEqual([]))
  })

  it('holds no address after a reconnect is closed', async () => {
    const client = show()
    fireEvent.click(await screen.findByRole('button', { name: 'Reconnect ana@example.com' }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await waitFor(() => expect(held(client)).toEqual([]))
  })
})
