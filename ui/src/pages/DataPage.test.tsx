import { render, screen } from '@testing-library/react'
import { vi } from 'vitest'
import { CoreContext, type CoreClient } from '../api/client'
import { createCoreClient } from '../api/core'
import type { components } from '../api/schema'
import DataPage from './DataPage'

type DataInfo = components['schemas']['DataInfo']

vi.mock('../api/core', () => ({ createCoreClient: vi.fn() }))

const folder = '/home/u/.local/share/meet-scribe'

function show(get: () => Promise<unknown>) {
  vi.mocked(createCoreClient).mockReturnValue({ GET: vi.fn(get) } as unknown as CoreClient)
  const client = createCoreClient({ baseUrl: 'http://127.0.0.1:1', token: 't' })
  render(
    <CoreContext value={client}>
      <DataPage />
    </CoreContext>,
  )
}

const answering = (data: DataInfo) => async () => ({ data, error: undefined })

test('shows where the data is kept', async () => {
  show(answering({ state: 'ok', problem: null, folder }))
  expect(await screen.findByText(folder)).toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test.each(['unwritable', 'newer', 'damaged', 'upgradeFailed'] as const)(
  'raises an alert with the problem and the folder when %s',
  async (state) => {
    show(answering({ state, problem: 'What went wrong.', folder }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(folder)
    expect(alert).toHaveTextContent('What went wrong.')
  },
)

test('says to update the app for newer data', async () => {
  show(answering({ state: 'newer', problem: 'What went wrong.', folder }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Update Meet Scribe')
})

test('names no folder when there is none', async () => {
  show(answering({ state: 'unwritable', problem: 'No data folder.', folder: null }))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('No data folder.')
  expect(alert).not.toHaveTextContent('Data folder:')
})

test.each([
  ['an error response', async () => ({ data: undefined, error: { detail: 'raw' } })],
  ['no response', async () => Promise.reject(new Error('raw'))],
])('says so when the data state cannot be read: %s', async (_, get) => {
  show(get)
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('Could not find out the state of your data')
  expect(alert).not.toHaveTextContent('raw')
})
