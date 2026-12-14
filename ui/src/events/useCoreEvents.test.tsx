import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, render, screen } from '@testing-library/react'
import { vi } from 'vitest'
import { CoreContext, type CoreClient } from '../api/client'
import { useEventsStore } from './store'
import { CoreEventsListener } from './useCoreEvents'

const enc = new TextEncoder()

function setup() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const bodies: ReadableStreamDefaultController<Uint8Array>[] = []
  const GET = vi.fn(async () => {
    const body = new ReadableStream<Uint8Array>({ start: (c) => void (controller = c) })
    bodies.push(controller)
    return { data: body, response: { ok: true } as Response }
  })
  const client = { GET } as unknown as CoreClient
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const setQueryData = vi.spyOn(queryClient, 'setQueryData')
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
  let loads = 0
  function Probe() {
    const { data } = useQuery({ queryKey: ['jobs'], queryFn: async () => ++loads })
    return <p>loads {data}</p>
  }
  render(
    <CoreContext value={client}>
      <QueryClientProvider client={queryClient}>
        <CoreEventsListener />
        <Probe />
      </QueryClientProvider>
    </CoreContext>,
  )
  return { bodies, GET, setQueryData, invalidate }
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  useEventsStore.setState({ connection: 'reconnecting' })
})
afterEach(() => vi.useRealTimers())

test('test_event_invalidates_mapped_keys_and_writes_nothing', async () => {
  const { bodies, setQueryData, invalidate } = setup()
  await act(async () => void (await vi.advanceTimersByTimeAsync(0)))
  expect(await screen.findByText('loads 1')).toBeInTheDocument()
  invalidate.mockClear()
  const before = useEventsStore.getState()

  const payload = { type: 'job.changed', job_id: 2, kind: 'k', status: 'running' }
  await act(async () => {
    bodies[0]?.enqueue(enc.encode(`event: job.changed\ndata: ${JSON.stringify(payload)}\n\n`))
    await vi.advanceTimersByTimeAsync(0)
  })

  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['jobs'] })
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['jobs', 2] })
  expect(await screen.findByText('loads 2')).toBeInTheDocument()
  expect(setQueryData).not.toHaveBeenCalled()
  expect(useEventsStore.getState()).toBe(before)
})

test('test_reconnect_invalidates_all_active_queries', async () => {
  const { bodies, GET, invalidate } = setup()
  await act(async () => void (await vi.advanceTimersByTimeAsync(0)))
  expect(await screen.findByText('loads 1')).toBeInTheDocument()
  expect(useEventsStore.getState().connection).toBe('live')

  await act(async () => {
    bodies[0]?.close()
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(useEventsStore.getState().connection).toBe('reconnecting')
  invalidate.mockClear()
  await act(async () => void (await vi.advanceTimersByTimeAsync(1000)))

  expect(GET).toHaveBeenCalledTimes(2)
  expect(invalidate).toHaveBeenCalledWith()
  expect(await screen.findByText('loads 2')).toBeInTheDocument()
  expect(useEventsStore.getState().connection).toBe('live')
})
