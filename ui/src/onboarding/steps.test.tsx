import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../test-utils'
import createClient from 'openapi-fetch'
import { vi } from 'vitest'
import { CoreContext } from '../api/client'
import type { paths } from '../api/schema'
import { autostart } from '../api/shell'
import { fakeShell } from '../test-shell'
import { STEP_COMPONENTS } from './steps'

vi.mock('../api/shell')

type Call = { method: string; path: string; body: unknown }

/** A fake core over a real client. */
function fakeCore() {
  const core = {
    store: { usable: true, problem: null as string | null },
    storeCalls: 0,
    storeFails: false,
    autoCheck: true,
    settingsFail: false,
    saveFails: false,
    calls: [] as Call[],
  }
  const fetch = async (request: Request) => {
    const path = new URL(request.url).pathname
    if (path === '/credential-store') {
      core.storeCalls++
      return core.storeFails ? Response.json({}, { status: 503 }) : Response.json(core.store)
    }
    if (path === '/updates/settings' && request.method === 'GET') {
      return core.settingsFail ? Response.json({}, { status: 503 }) : Response.json({ auto_check: core.autoCheck })
    }
    const text = await request.text()
    core.calls.push({ method: request.method, path, body: text ? JSON.parse(text) : undefined })
    if (core.saveFails) return Response.json({ code: 'data-busy', detail: 'Busy', missing: [] }, { status: 409 })
    core.autoCheck = JSON.parse(text).auto_check
    return new Response(null, { status: 204 })
  }
  const client = createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch })
  return { core, client }
}

function show(id: string, client: ReturnType<typeof fakeCore>['client']) {
  const done = vi.fn()
  const skip = vi.fn()
  const Step = STEP_COMPONENTS[id]!
  renderWithProviders(
    <CoreContext value={client}>
      <Step done={done} skip={skip} />
    </CoreContext>,
  )
  return Object.assign(done, { skip })
}

beforeEach(() => {
  vi.resetAllMocks()
  fakeShell()
})

const click = (name: string) => act(async () => void fireEvent.click(screen.getByRole('button', { name })))

describe('credential store', () => {
  test('a usable store says that keys can be stored safely', async () => {
    const { client } = fakeCore()
    const done = show('credential-store', client)
    expect(await screen.findByText('Keys can be stored safely.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Check again' })).not.toBeInTheDocument()
    await click('Continue')
    expect(done).toHaveBeenCalledTimes(1)
  })

  test('an unusable store shows the problem, checks again, and still lets the user continue', async () => {
    const { core, client } = fakeCore()
    core.store = { usable: false, problem: 'No Secret Service provider, such as GNOME Keyring or KWallet, is running.' }
    const done = show('credential-store', client)
    expect(await screen.findByRole('alert')).toHaveTextContent('No Secret Service provider')
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
    core.store = { usable: true, problem: null }
    await click('Check again')
    expect(await screen.findByText('Keys can be stored safely.')).toBeInTheDocument()
    expect(core.storeCalls).toBe(2)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await click('Continue')
    expect(done).toHaveBeenCalled()
  })

  test('continues without a store that stays unusable', async () => {
    const { core, client } = fakeCore()
    core.store = { usable: false, problem: 'Locked.' }
    const done = show('credential-store', client)
    await screen.findByRole('alert')
    await click('Check again')
    await screen.findByRole('alert')
    await click('Continue')
    expect(done.skip).toHaveBeenCalled()
    expect(done).not.toHaveBeenCalled()
  })

  test('continuing without a usable store records the step as skipped, not done', async () => {
    const { core, client } = fakeCore()
    core.store = { usable: false, problem: 'Locked.' }
    const done = show('credential-store', client)
    await screen.findByRole('alert')
    await click('Continue')
    expect(done.skip).toHaveBeenCalledTimes(1)
    expect(done).not.toHaveBeenCalled()
  })

  test('continuing before the check has answered records the step as skipped', async () => {
    const { client } = fakeCore()
    const never = createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch: () => new Promise<Response>(() => {}) })
    void client
    const done = show('credential-store', never)
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
    await click('Continue')
    expect(done.skip).toHaveBeenCalledTimes(1)
    expect(done).not.toHaveBeenCalled()
  })

  test('a check that fails can be tried again and does not stop the user', async () => {
    const { core, client } = fakeCore()
    core.storeFails = true
    const done = show('credential-store', client)
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not check')
    core.storeFails = false
    await click('Check again')
    expect(await screen.findByText('Keys can be stored safely.')).toBeInTheDocument()
    await click('Continue')
    expect(done).toHaveBeenCalled()
  })

  test('a failed check that is not repeated records the step as skipped', async () => {
    const { core, client } = fakeCore()
    core.storeFails = true
    const done = show('credential-store', client)
    await screen.findByRole('alert')
    await click('Continue')
    expect(done.skip).toHaveBeenCalledTimes(1)
    expect(done).not.toHaveBeenCalled()
  })
})

describe('start at login', () => {
  test('is off unless the user chooses it', async () => {
    const { client } = fakeCore()
    const done = show('start-at-login', client)
    expect(await screen.findByRole('checkbox', { name: /when you sign in/ })).not.toBeChecked()
    expect(autostart.enable).not.toHaveBeenCalled()
    await click('Continue')
    expect(done).toHaveBeenCalled()
  })

  test('turning it on is done once the OS has it', async () => {
    const { client } = fakeCore()
    vi.mocked(autostart.enable).mockImplementation(async () => {
      vi.mocked(autostart.isEnabled).mockResolvedValue(true)
    })
    const done = show('start-at-login', client)
    const box = await screen.findByRole('checkbox', { name: /when you sign in/ })
    await act(async () => void fireEvent.click(box))
    expect(await screen.findByRole('checkbox', { name: /when you sign in/ })).toBeChecked()
    await click('Continue')
    expect(done).toHaveBeenCalledTimes(1)
  })

  test('a registration that is refused is reported and the step is not completed', async () => {
    const { core, client } = fakeCore()
    vi.mocked(autostart.enable).mockRejectedValue(new Error('denied'))
    const done = show('start-at-login', client)
    const box = await screen.findByRole('checkbox', { name: /when you sign in/ })
    await act(async () => void fireEvent.click(box))
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not turn start at login on')
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    await act(async () => void fireEvent.click(screen.getByRole('button', { name: 'Continue' })))
    expect(done).not.toHaveBeenCalled()
    expect(core.calls).toEqual([])
  })

  test('cannot continue while the change is being made, and can after a retry works', async () => {
    const { client } = fakeCore()
    let finish = () => {}
    vi.mocked(autostart.enable).mockRejectedValueOnce(new Error('denied'))
    const done = show('start-at-login', client)
    const box = await screen.findByRole('checkbox', { name: /when you sign in/ })
    await act(async () => void fireEvent.click(box))
    await screen.findByRole('alert')
    vi.mocked(autostart.enable).mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          finish = () => {
            vi.mocked(autostart.isEnabled).mockResolvedValue(true)
            resolve()
          }
        }),
    )
    await act(async () => fireEvent.click(screen.getByRole('checkbox', { name: /when you sign in/ })))
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    await act(async () => finish())
    await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await click('Continue')
    expect(done).toHaveBeenCalledTimes(1)
  })
})

describe('update checks', () => {
  test('are on by default', async () => {
    const { core, client } = fakeCore()
    const done = show('update-checks', client)
    expect(await screen.findByRole('checkbox', { name: /automatically/ })).toBeChecked()
    await click('Continue')
    expect(done).toHaveBeenCalled()
    expect(core.calls).toEqual([])
  })

  test('unchecking sends auto_check false', async () => {
    const { core, client } = fakeCore()
    show('update-checks', client)
    const box = await screen.findByRole('checkbox', { name: /automatically/ })
    await act(async () => void fireEvent.click(box))
    await vi.waitFor(() => expect(screen.getByRole('checkbox', { name: /automatically/ })).not.toBeChecked())
    expect(core.calls).toEqual([{ method: 'PUT', path: '/updates/settings', body: { auto_check: false } }])
  })

  test('shows the saved choice', async () => {
    const { core, client } = fakeCore()
    core.autoCheck = false
    show('update-checks', client)
    expect(await screen.findByRole('checkbox', { name: /automatically/ })).not.toBeChecked()
  })

  test('a choice that is not saved is reported and the step is not completed', async () => {
    const { core, client } = fakeCore()
    core.saveFails = true
    const done = show('update-checks', client)
    const box = await screen.findByRole('checkbox', { name: /automatically/ })
    await act(async () => void fireEvent.click(box))
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not save')
    expect(screen.getByRole('checkbox', { name: /automatically/ })).toBeChecked()
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(done).not.toHaveBeenCalled()
  })

  test('a setting that cannot be read is reported and does not complete the step', async () => {
    const { core, client } = fakeCore()
    core.settingsFail = true
    const done = show('update-checks', client)
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not read')
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(done).not.toHaveBeenCalled()
  })
})
