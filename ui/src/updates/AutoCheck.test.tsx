import { act, fireEvent, screen } from '@testing-library/react'
import { vi } from 'vitest'
import { CoreContext, type CoreClient } from '../api/client'
import UpdatesPage from '../pages/UpdatesPage'
import { renderWithProviders } from '../test-utils'
import { resetUpdatesStore } from './store'
import { UpdatesRunner } from './UpdatesRunner'

vi.mock('../api/updates')

function fakeCore(autoCheck: boolean, put: () => Promise<unknown>) {
  const PUT = vi.fn(put)
  const GET = vi.fn(async (path: string) =>
    path === '/updates/settings'
      ? { data: { auto_check: autoCheck }, response: { ok: true } }
      : {
          data: {
            auto_check: autoCheck,
            check_due: false,
            last_success: null,
            install_type: 'nsis',
            self_updating: true,
            install_allowed: true,
            blocked_reason: null,
            available: null,
          },
          response: { ok: true },
        },
  )
  return { client: { GET, PUT, POST: vi.fn(async () => ({})) } as unknown as CoreClient, PUT }
}

beforeEach(() => {
  resetUpdatesStore()
})

async function show(client: CoreClient) {
  await act(async () =>
    renderWithProviders(
      <CoreContext value={client}>
        <UpdatesRunner core={client} coreState="ready">
          <UpdatesPage />
        </UpdatesRunner>
      </CoreContext>,
    ),
  )
}

const box = () => screen.getByRole('checkbox', { name: /check for updates automatically/i })
const saved = async () => ({ data: undefined, response: { ok: true } })

test('shows automatic checks as on and turns them off', async () => {
  const { client, PUT } = fakeCore(true, saved)
  await show(client)
  expect(box()).toBeChecked()
  await act(async () => void fireEvent.click(box()))
  expect(PUT).toHaveBeenCalledWith('/updates/settings', { body: { auto_check: false } })
  expect(box()).not.toBeChecked()
})

test('turns automatic checks on', async () => {
  const { client, PUT } = fakeCore(false, saved)
  await show(client)
  expect(box()).not.toBeChecked()
  await act(async () => void fireEvent.click(box()))
  expect(PUT).toHaveBeenCalledWith('/updates/settings', { body: { auto_check: true } })
  expect(box()).toBeChecked()
})

test('a failed save keeps the old state and says so', async () => {
  const { client } = fakeCore(true, async () => ({ data: undefined, response: { ok: false } }))
  await show(client)
  await act(async () => void fireEvent.click(box()))
  expect(box()).toBeChecked()
  expect(screen.getByRole('alert')).toHaveTextContent('Could not save this choice.')
})

test('a save that cannot reach the core keeps the old state and says so', async () => {
  const { client } = fakeCore(true, async () => {
    throw new TypeError('connection lost')
  })
  await show(client)
  await act(async () => void fireEvent.click(box()))
  expect(box()).toBeChecked()
  expect(screen.getByRole('alert')).toHaveTextContent('Could not save this choice.')
})
