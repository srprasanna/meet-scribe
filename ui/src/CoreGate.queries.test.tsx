import { useQuery } from '@tanstack/react-query'
import { act, screen } from '@testing-library/react'
import { renderWithProviders } from './test-utils'
import { vi } from 'vitest'
import CoreGate from './CoreGate'
import type { CoreClient } from './api/client'
import { createCoreClient, getCoreEndpoint } from './api/core'
import { fakeShell } from './test-shell'

vi.mock('./api/shell')
vi.mock('./api/updates')
vi.mock('./api/core', () => ({ getCoreEndpoint: vi.fn(), createCoreClient: vi.fn() }))

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(getCoreEndpoint).mockResolvedValue({ baseUrl: 'http://127.0.0.1:1', token: 't' })
  vi.mocked(createCoreClient).mockReturnValue({} as CoreClient)
})

test('a restarted core starts with an empty query cache', async () => {
  let loads = 0
  function Child() {
    const { data } = useQuery({ queryKey: ['thing'], queryFn: async () => `load ${++loads}` })
    return <p>{data ?? 'loading'}</p>
  }
  const shell = fakeShell({ state: 'ready' })
  await act(async () =>
    renderWithProviders(
      <CoreGate>
        <Child />
      </CoreGate>,
    ),
  )
  expect(await screen.findByText('load 1')).toBeInTheDocument()

  await act(async () => shell.status({ state: 'restarting', attempt: 1 }))
  await act(async () => shell.status({ state: 'ready' }))

  // Within the 5 s stale time a shared cache would still show "load 1".
  expect(await screen.findByText('load 2')).toBeInTheDocument()
})
