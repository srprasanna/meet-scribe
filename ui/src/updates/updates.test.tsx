import { act, fireEvent, screen } from '@testing-library/react'
import createClient from 'openapi-fetch'
import { vi } from 'vitest'
import { CoreContext, type CoreClient } from '../api/client'
import type { CoreStatus } from '../api/shell'
import type { components, paths } from '../api/schema'
import {
  RELEASES_URL,
  RelaunchFailed,
  checkForUpdate,
  downloadUpdate,
  installAndRelaunch,
  openReleases,
} from '../api/updates'
import UpdatesPage from '../pages/UpdatesPage'
import { renderWithProviders } from '../test-utils'
import { CoreFreeUpdatePanel } from './UpdatePanel'
import { resetUpdatesStore } from './store'
import { UpdatesRunner } from './UpdatesRunner'

vi.mock('../api/updates')

type View = components['schemas']['UpdatesInfo']

const base: View = {
  auto_check: true,
  last_success: null,
  install_type: 'nsis',
  self_updating: true,
  install_allowed: true,
  blocked_reason: null,
  available: null,
}

/** A real client over a fake core that keeps what is posted to `/updates/result`. */
function fakeCore(initial: Partial<View> = {}) {
  const core = {
    view: { ...base, ...initial } as View,
    posted: [] as unknown[],
    gets: 0,
    failPost: false,
    down: false,
    client: undefined as unknown as CoreClient,
  }
  const answer = async (request: Request) => {
    const path = new URL(request.url).pathname
    if (path === '/updates/result') {
      if (core.failPost) throw new TypeError('connection lost')
      core.posted.push(await request.json())
      return new Response(null, { status: 204 })
    }
    if (request.signal.aborted) throw new DOMException('timed out', 'TimeoutError')
    if (core.down) throw new TypeError('connection lost')
    core.gets += 1
    order.push('GET /updates')
    return Response.json(core.view)
  }
  core.client = createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch: answer })
  return core
}

const order: string[] = []

const found = (version: string, body?: string) => ({ version, body }) as never

/** Lets the queries answer: the fake core takes a few turns of the event loop. */
const settle = () => act(async () => void (await new Promise((resolve) => setTimeout(resolve, 20))))

async function show(core: CoreClient | null, coreState: CoreStatus['state'] = core ? 'ready' : 'failed') {
  const view = await act(async () =>
    renderWithProviders(
      <UpdatesRunner core={core} coreState={coreState}>
        {core ? (
          <CoreContext value={core}>
            <UpdatesPage />
          </CoreContext>
        ) : (
          <CoreFreeUpdatePanel />
        )}
      </UpdatesRunner>,
    ),
  )
  await settle()
  return view
}

const click = (name: string) => act(async () => void fireEvent.click(screen.getByRole('button', { name })))

beforeEach(() => {
  vi.resetAllMocks()
  order.length = 0
  resetUpdatesStore()
})

test('test_updates_page_shows_available_version_from_query', async () => {
  const core = fakeCore({ available: { version: '0.2.0', notes: 'Fixes things' } })
  await show(core.client)
  expect(screen.getByText('Version 0.2.0 is available.')).toBeInTheDocument()
  expect(screen.getByText('Fixes things')).toBeInTheDocument()
  expect(checkForUpdate).not.toHaveBeenCalled()
})

test('test_check_now_posts_result_and_invalidates', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Fixes things'))
  await show(core.client)
  const before = core.gets
  await click('Check for updates')
  expect(core.posted).toEqual([{ ok: true, available: { version: '0.2.0', notes: 'Fixes things' } }])
  expect(core.gets).toBeGreaterThan(before)
  expect(screen.getByText('Version 0.2.0 is available.')).toBeInTheDocument()
})

test('a manual check says the app is up to date', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(null)
  await show(core.client)
  await click('Check for updates')
  expect(screen.getByRole('status')).toHaveTextContent('Meet Scribe is up to date.')
  expect(core.posted).toEqual([{ ok: true, available: null }])
})

test('a manual check says the check failed, and does not claim to be up to date', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockRejectedValue(new Error('bad signature'))
  await show(core.client)
  await click('Check for updates')
  expect(screen.getByRole('alert')).toHaveTextContent('The update check failed')
  expect(screen.queryByText(/is up to date/)).not.toBeInTheDocument()
  expect(core.posted).toEqual([{ ok: false }])
})

test('a manual check says it failed and offers nothing when the release has no entry for this copy', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockRejectedValue('None of the fallback platforms were found in the response')
  await show(core.client)
  await click('Check for updates')
  expect(screen.getByRole('alert')).toHaveTextContent('The update check failed')
  expect(screen.queryByRole('button', { name: /install/i })).not.toBeInTheDocument()
  expect(screen.queryByText(/is available/)).not.toBeInTheDocument()
  expect(core.posted).toEqual([{ ok: false }])
})

test('a manual check shows the version, and says so when there are no notes', async () => {
  fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.3.0', ''))
  await show(fakeCore().client)
  await click('Check for updates')
  expect(screen.getByText('Version 0.3.0 is available.')).toBeInTheDocument()
  expect(screen.getByText('No release notes were provided.')).toBeInTheDocument()
})

test('a missing body is posted as no notes', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.3.0'))
  await show(core.client)
  await click('Check for updates')
  expect(core.posted).toEqual([{ ok: true, available: { version: '0.3.0', notes: null } }])
})

test('notes are plain text, never markup', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.3.0', '<img src=x onerror=alert(1)><b>bold</b>'))
  const { container } = await show(core.client)
  await click('Check for updates')
  expect(screen.getByText('<img src=x onerror=alert(1)><b>bold</b>')).toBeInTheDocument()
  expect(container.querySelector('img, b')).toBeNull()
})

test('release notes render as text with line breaks', async () => {
  const core = fakeCore()
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.3.0', '<b>x</b>\nline two'))
  const { container } = await show(core.client)
  await click('Check for updates')
  expect(screen.getByText(/<b>x<\/b>/).textContent).toBe('<b>x</b>\nline two')
  expect(container.querySelector('b')).toBeNull()
})

test('the page shows when a check last succeeded, or that none has', async () => {
  const when = '2026-03-04T10:00:00Z'
  const core = fakeCore({ last_success: when })
  await show(core.client)
  expect(screen.getByText(`Last successful check: ${new Date(when).toLocaleString()}`)).toBeInTheDocument()
  expect(screen.queryByText('No check has succeeded yet.')).not.toBeInTheDocument()
})

test('says that no check has succeeded yet', async () => {
  await show(fakeCore().client)
  expect(screen.getByText('No check has succeeded yet.')).toBeInTheDocument()
})

test('shows what the core remembers of an update this window has not checked for', async () => {
  const core = fakeCore({ available: { version: '0.4.0', notes: 'Remembered' } })
  await show(core.client)
  expect(screen.getByText('Version 0.4.0 is available.')).toBeInTheDocument()
  expect(screen.getByText('Remembered')).toBeInTheDocument()
})

test('checks by hand without a core, and reports it', async () => {
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.5.0', 'notes'))
  await show(null)
  await click('Check for updates')
  expect(screen.getByText('Version 0.5.0 is available.')).toBeInTheDocument()
})

test('without a core it offers Install and shows no last check', async () => {
  vi.mocked(checkForUpdate).mockResolvedValue(found('0.5.0', 'notes'))
  await show(null)
  await click('Check for updates')
  expect(screen.getByRole('button', { name: 'Install' })).toBeInTheDocument()
  expect(screen.queryByText(/Last successful check|No check has succeeded/)).not.toBeInTheDocument()
})

describe('installing', () => {
  const available = async (view: Partial<View> = {}, version = '0.2.0', body = 'Notes') => {
    const core = fakeCore(view)
    vi.mocked(checkForUpdate).mockResolvedValue(found(version, body))
    vi.mocked(downloadUpdate).mockImplementation(async () => void order.push('download'))
    vi.mocked(installAndRelaunch).mockImplementation(async () => void order.push('install'))
    await show(core.client)
    await click('Check for updates')
    return core
  }

  test('nothing is downloaded before Install is clicked, and Later leaves the update listed', async () => {
    await available()
    expect(downloadUpdate).not.toHaveBeenCalled()
    await click('Later')
    expect(downloadUpdate).not.toHaveBeenCalled()
    expect(installAndRelaunch).not.toHaveBeenCalled()
    expect(screen.getByText('Version 0.2.0 is available.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Install' })).toBeEnabled()
  })

  test('downloads, asks the core again, then installs', async () => {
    await available()
    order.length = 0
    await click('Install')
    expect(order).toEqual(['download', 'GET /updates', 'install'])
  })

  test('does not install when the second answer says no, and asks again once allowed', async () => {
    const core = await available()
    core.view = { ...core.view, install_allowed: false, blocked_reason: 'A recording is in progress.' }
    await click('Install')
    expect(installAndRelaunch).not.toHaveBeenCalled()
    expect(screen.getByRole('status')).toHaveTextContent('A recording is in progress.')
    core.view = { ...core.view, install_allowed: true, blocked_reason: null }
    await click('Install')
    expect(installAndRelaunch).toHaveBeenCalledTimes(1)
    expect(downloadUpdate).toHaveBeenCalledTimes(1)
  })

  test('does not install when the core cannot be asked', async () => {
    const core = await available()
    core.down = true
    await click('Install')
    expect(installAndRelaunch).not.toHaveBeenCalled()
  })

  test('test_install_blocked_by_recording_shows_reason', async () => {
    await available({ install_allowed: false, blocked_reason: 'A recording is in progress.' })
    expect(screen.getByRole('button', { name: 'Install' })).toBeDisabled()
    expect(screen.getByText('A recording is in progress.')).toBeInTheDocument()
  })

  test('a download that fails is reported and can be tried again', async () => {
    await available()
    vi.mocked(downloadUpdate).mockRejectedValueOnce(new Error('signature mismatch'))
    await click('Install')
    expect(screen.getByRole('alert')).toHaveTextContent('could not be downloaded or did not pass verification')
    expect(screen.getByRole('alert')).toHaveTextContent('signature mismatch')
    expect(installAndRelaunch).not.toHaveBeenCalled()
    await click('Try again')
    expect(downloadUpdate).toHaveBeenCalledTimes(2)
    expect(installAndRelaunch).toHaveBeenCalledTimes(1)
  })

  test('an install that fails is reported, keeps the app usable, and offers the releases page', async () => {
    await available({ install_type: 'appimage' })
    vi.mocked(installAndRelaunch).mockRejectedValueOnce(new Error('Permission denied'))
    await click('Install')
    expect(screen.getByRole('alert')).toHaveTextContent('could not be installed')
    expect(screen.getByRole('alert')).toHaveTextContent('Permission denied')
    expect(screen.getByRole('link', { name: RELEASES_URL })).toHaveAttribute('href', RELEASES_URL)
    // The same download is installed again; it is not fetched twice.
    await click('Try again')
    expect(downloadUpdate).toHaveBeenCalledTimes(1)
    expect(installAndRelaunch).toHaveBeenCalledTimes(2)
  })

  test('a deb install is guided: version, notes, link and command, and no Install button', async () => {
    await available({
      install_type: 'deb',
      self_updating: false,
      install_allowed: false,
      blocked_reason: 'Not updated.',
    })
    expect(screen.getByText('Version 0.2.0 is available.')).toBeInTheDocument()
    expect(screen.getByText('Notes')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: RELEASES_URL })).toBeInTheDocument()
    expect(screen.getByText('sudo apt install ./<file>.deb')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Install' })).not.toBeInTheDocument()
  })

  test('an unknown install gets the link only', async () => {
    await available({ install_type: 'unknown', self_updating: false, install_allowed: false })
    expect(screen.getByRole('link', { name: RELEASES_URL })).toBeInTheDocument()
    expect(screen.queryByText(/sudo apt/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Install' })).not.toBeInTheDocument()
  })

  test('with no core, install goes ahead without asking it', async () => {
    vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Notes'))
    vi.mocked(downloadUpdate).mockResolvedValue()
    vi.mocked(installAndRelaunch).mockResolvedValue()
    await show(null)
    await click('Check for updates')
    await click('Install')
    expect(installAndRelaunch).toHaveBeenCalledTimes(1)
  })

  test('checking again is not possible while installing', async () => {
    await available()
    vi.mocked(installAndRelaunch).mockReturnValue(new Promise(() => {}))
    await click('Install')
    vi.mocked(checkForUpdate).mockClear()
    expect(screen.getByRole('button', { name: 'Install' })).toBeDisabled()
  })

  test('a core that is not running but has not failed is no confirmation, so nothing installs', async () => {
    vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Notes'))
    vi.mocked(downloadUpdate).mockResolvedValue()
    const view = await show(null, 'ready')
    await click('Check for updates')
    await click('Install')
    expect(installAndRelaunch).not.toHaveBeenCalled()
    expect(screen.getByRole('status')).toHaveTextContent('could not say whether a recording')
    view.unmount()
  })

  test.each(['starting', 'restarting'] as const)('nor is a core that is %s', async (state) => {
    vi.mocked(checkForUpdate).mockResolvedValue(found('0.2.0', 'Notes'))
    vi.mocked(downloadUpdate).mockResolvedValue()
    await show(null, state)
    await click('Check for updates')
    await click('Install')
    expect(installAndRelaunch).not.toHaveBeenCalled()
  })

  test('a second answer that does not come in time lands in waiting', async () => {
    await available()
    const spy = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(AbortSignal.abort())
    try {
      await click('Install')
    } finally {
      spy.mockRestore()
    }
    expect(installAndRelaunch).not.toHaveBeenCalled()
    expect(screen.getByRole('status')).toHaveTextContent('Install it when you are ready')
  })

  test('a double click on Install downloads and installs once', async () => {
    await available()
    await act(async () => {
      const button = screen.getByRole('button', { name: 'Install' })
      fireEvent.click(button)
      fireEvent.click(button)
    })
    expect(downloadUpdate).toHaveBeenCalledTimes(1)
    expect(installAndRelaunch).toHaveBeenCalledTimes(1)
  })

  test('an install that worked but could not restart says to restart, not that it failed', async () => {
    await available()
    vi.mocked(installAndRelaunch).mockRejectedValueOnce(new RelaunchFailed('no way'))
    await click('Install')
    expect(screen.getByRole('alert')).toHaveTextContent('Installed; restart Meet Scribe to use the new version')
    expect(screen.queryByText(/could not be installed/)).not.toBeInTheDocument()
  })

  test('the releases link is opened by the shell, not followed by the webview', async () => {
    await available({ install_type: 'deb', self_updating: false, install_allowed: false })
    vi.mocked(openReleases).mockResolvedValue()
    const event = fireEvent.click(screen.getByRole('link', { name: RELEASES_URL }))
    expect(event).toBe(false) // default prevented
    expect(openReleases).toHaveBeenCalledTimes(1)
  })
})
