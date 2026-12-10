import { render, screen } from '@testing-library/react'
import { vi } from 'vitest'
import App from './App'
import { createCoreClient } from './api/core'
import type { CoreClient } from './api/client'
import type { components } from './api/schema'

type DataInfo = components['schemas']['DataInfo']

vi.mock('./api/core', () => ({
  getCoreEndpoint: vi.fn(async () => ({ baseUrl: 'http://127.0.0.1:1', token: 't' })),
  createCoreClient: vi.fn(),
}))

const folder = 'C:\\Users\\u\\AppData\\Local\\meet-scribe'

function core(data: DataInfo | undefined) {
  const GET = vi.fn(async (path: string) =>
    path === '/health'
      ? { data: { status: 'ok', version: '0.1.0' }, error: undefined }
      : { data, error: data ? undefined : {} },
  )
  vi.mocked(createCoreClient).mockReturnValue({ GET } as unknown as CoreClient)
}

test('shows core version and the data folder once connected', async () => {
  core({ state: 'ok', problem: null, folder })
  render(<App />)
  expect(await screen.findByText('Core 0.1.0 connected')).toBeInTheDocument()
  expect(await screen.findByText(folder)).toBeInTheDocument()
})

test('shows only the data alert when the data cannot be used', async () => {
  core({ state: 'damaged', problem: 'The database is damaged.', folder })
  render(<App />)
  expect(await screen.findByRole('alert')).toHaveTextContent('The database is damaged.')
  expect(screen.queryByText('Core 0.1.0 connected')).not.toBeInTheDocument()
})

test('does not carry on when the data state cannot be read', async () => {
  core(undefined)
  render(<App />)
  expect(await screen.findByRole('alert')).toHaveTextContent('Core unavailable')
  expect(screen.queryByText('Core 0.1.0 connected')).not.toBeInTheDocument()
})
