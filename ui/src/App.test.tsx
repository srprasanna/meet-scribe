import { render, screen } from '@testing-library/react'
import { vi } from 'vitest'
import App from './App'

vi.mock('./api/core', () => ({
  getCoreEndpoint: vi.fn(async () => ({ baseUrl: 'http://127.0.0.1:1', token: 't' })),
  createCoreClient: vi.fn(() => ({
    GET: vi.fn(async () => ({ data: { status: 'ok', version: '0.1.0' }, error: undefined })),
  })),
}))

test('shows core version once connected', async () => {
  render(<App />)
  expect(await screen.findByText('Core 0.1.0 connected')).toBeInTheDocument()
})
