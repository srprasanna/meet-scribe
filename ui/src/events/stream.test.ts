import { vi } from 'vitest'
import type { CoreClient } from '../api/client'
import { startEventStream, type EventStreamOptions } from './stream'

const enc = new TextEncoder()

/** A body the test feeds by hand. */
function fakeBody() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({ start: (c) => void (controller = c) })
  return {
    body,
    push: (text: string) => controller.enqueue(enc.encode(text)),
    end: () => controller.close(),
  }
}
type Body = ReturnType<typeof fakeBody>

const job = (id: number) =>
  `event: job.changed\ndata: ${JSON.stringify({ type: 'job.changed', job_id: id, kind: 'k', status: 'running' })}\n\n`

/** A client whose n-th GET answers with the n-th step: a body, or null for a refused connection. */
function fakeClient(steps: (() => Body | null)[]) {
  const signals: AbortSignal[] = []
  const get = vi.fn(async (_path: string, init: { signal: AbortSignal }) => {
    signals.push(init.signal)
    const step = steps[Math.min(get.mock.calls.length - 1, steps.length - 1)]
    const made = step?.()
    return made
      ? { data: made.body, response: { ok: true } as Response }
      : { data: undefined, response: { ok: false } as Response }
  })
  return { client: { GET: get } as unknown as CoreClient, get, signals }
}

function start(client: CoreClient, extra: Partial<EventStreamOptions> = {}) {
  const events: unknown[] = []
  const onConnected = vi.fn()
  const onState = vi.fn()
  const stop = startEventStream({ client, onEvent: (e) => events.push(e), onConnected, onState, ...extra })
  return { events, onConnected, onState, stop }
}

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

test('test_parses_event_and_data_across_chunk_boundaries', async () => {
  const b = fakeBody()
  const { client } = fakeClient([() => b])
  const { events, stop } = start(client)
  await vi.advanceTimersByTimeAsync(0)
  const text = job(7)
  b.push(text.slice(0, 5))
  b.push(text.slice(5, 40))
  b.push(text.slice(40))
  await vi.advanceTimersByTimeAsync(0)
  expect(events).toEqual([{ type: 'job.changed', job_id: 7, kind: 'k', status: 'running' }])
  stop()
})

test('test_heartbeat_comment_resets_watchdog', async () => {
  const b = fakeBody()
  const { client, get } = fakeClient([() => b])
  const { stop } = start(client)
  await vi.advanceTimersByTimeAsync(0)
  for (let i = 0; i < 12; i++) {
    await vi.advanceTimersByTimeAsync(10_000)
    b.push(': heartbeat\n\n')
  }
  await vi.advanceTimersByTimeAsync(0)
  expect(get).toHaveBeenCalledTimes(1)
  stop()
})

test('test_45s_silence_aborts_and_reconnects', async () => {
  const first = fakeBody()
  const second = fakeBody()
  const { client, get, signals } = fakeClient([() => first, () => second])
  const { onState, stop } = start(client)
  await vi.advanceTimersByTimeAsync(44_000)
  expect(signals[0]?.aborted).toBe(false)
  await vi.advanceTimersByTimeAsync(1_500)
  expect(signals[0]?.aborted).toBe(true)
  expect(onState).toHaveBeenLastCalledWith('reconnecting')
  await vi.advanceTimersByTimeAsync(1_000)
  expect(get).toHaveBeenCalledTimes(2)
  expect(onState).toHaveBeenLastCalledWith('live')
  stop()
})

test('test_backoff_doubles_to_cap', async () => {
  const { client, get } = fakeClient([() => null])
  const { stop } = start(client)
  await vi.advanceTimersByTimeAsync(0)
  expect(get).toHaveBeenCalledTimes(1)
  let calls = 1
  for (const wait of [1, 2, 4, 8, 16, 30, 30]) {
    await vi.advanceTimersByTimeAsync(wait * 1000 - 1)
    expect(get).toHaveBeenCalledTimes(calls)
    await vi.advanceTimersByTimeAsync(1)
    calls += 1
    expect(get).toHaveBeenCalledTimes(calls)
  }
  stop()
})

test('test_invalid_payload_and_unknown_type_ignored_stream_continues', async () => {
  const b = fakeBody()
  const { client } = fakeClient([() => b])
  const { events, stop } = start(client)
  await vi.advanceTimersByTimeAsync(0)
  b.push('event: job.changed\ndata: {not json\n\n')
  b.push('event: job.changed\ndata: {"type":"job.changed","job_id":"x","kind":"k","status":"running"}\n\n')
  b.push('event: something.else\ndata: {"type":"something.else"}\n\n')
  b.push('event: update.changed\ndata: {"type":"notices.changed"}\n\n')
  b.push(job(3))
  await vi.advanceTimersByTimeAsync(0)
  expect(events).toEqual([{ type: 'job.changed', job_id: 3, kind: 'k', status: 'running' }])
  stop()
})

test('test_on_connected_each_connection', async () => {
  const first = fakeBody()
  const second = fakeBody()
  const { client } = fakeClient([() => first, () => second])
  const { onConnected, stop } = start(client)
  await vi.advanceTimersByTimeAsync(0)
  expect(onConnected).toHaveBeenCalledTimes(1)
  first.end()
  await vi.advanceTimersByTimeAsync(1_000)
  expect(onConnected).toHaveBeenCalledTimes(2)
  stop()
})

test('stopping aborts the connection and does not reconnect', async () => {
  const b = fakeBody()
  const { client, get, signals } = fakeClient([() => b])
  const { stop } = start(client)
  await vi.advanceTimersByTimeAsync(0)
  stop()
  await vi.advanceTimersByTimeAsync(100_000)
  expect(signals[0]?.aborted).toBe(true)
  expect(get).toHaveBeenCalledTimes(1)
})
