import type { CoreClient } from '../api/client'
import { coreEventSchema, type CoreEvent } from './invalidation'

export interface SseMessage {
  event: string
  data: string
}

/**
 * Reads server-sent events from `body`. A `:` comment line is not an event, but it is proof the core is
 * alive, so it is yielded as `{ event: 'heartbeat', data: '' }` for the watchdog. Aborting `signal`
 * ends the stream.
 */
export async function* parseSse(body: ReadableStream<Uint8Array>, signal?: AbortSignal): AsyncGenerator<SseMessage> {
  const reader = body.getReader()
  const stop = () => void reader.cancel().catch(() => {})
  signal?.addEventListener('abort', stop)
  const decoder = new TextDecoder()
  let buffer = ''
  let event = ''
  let data: string[] = []
  const handle = (line: string): SseMessage | undefined => {
    if (line === '') {
      const message = event || data.length ? { event: event || 'message', data: data.join('\n') } : undefined
      event = ''
      data = []
      return message
    }
    if (line.startsWith(':')) return { event: 'heartbeat', data: '' }
    const colon = line.indexOf(':')
    const field = colon < 0 ? line : line.slice(0, colon)
    const value = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '')
    if (field === 'event') event = value
    else if (field === 'data') data.push(value)
    return undefined
  }
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) return
      buffer += decoder.decode(value, { stream: true })
      let newline: number
      while ((newline = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, newline).replace(/\r$/, '')
        buffer = buffer.slice(newline + 1)
        const message = handle(line)
        if (message) yield message
      }
    }
  } finally {
    signal?.removeEventListener('abort', stop)
    reader.releaseLock()
  }
}

export interface EventStreamOptions {
  client: CoreClient
  onEvent: (event: CoreEvent) => void
  onConnected: () => void
  onState: (state: 'live' | 'reconnecting') => void
  /** How long without any data, heartbeats included, before the connection is taken as dead. */
  heartbeatTimeoutMs?: number
  backoff?: { baseMs: number; capMs: number }
}

/** Parses one message; anything that is not a known, valid event is dropped without a trace. */
function toEvent(message: SseMessage): CoreEvent | undefined {
  let payload: unknown
  try {
    payload = JSON.parse(message.data)
  } catch {
    return undefined
  }
  const parsed = coreEventSchema.safeParse(payload)
  return parsed.success && parsed.data.type === message.event ? parsed.data : undefined
}

/**
 * Keeps one connection to the core's `/events` open: reconnects with doubling backoff when it fails, ends
 * or goes silent for too long. Returns a function that stops it for good.
 */
export function startEventStream(options: EventStreamOptions): () => void {
  const { client, onEvent, onConnected, onState } = options
  const timeoutMs = options.heartbeatTimeoutMs ?? 45_000
  const { baseMs, capMs } = options.backoff ?? { baseMs: 1000, capMs: 30_000 }
  let stopped = false
  let current: AbortController | undefined
  let wake: (() => void) | undefined

  const sleep = (ms: number) =>
    new Promise<void>((resolve) => {
      const timer = setTimeout(resolve, ms)
      wake = () => {
        clearTimeout(timer)
        resolve()
      }
    })

  async function connect(): Promise<boolean> {
    const controller = new AbortController()
    current = controller
    let watchdog: ReturnType<typeof setTimeout> | undefined
    const arm = () => {
      clearTimeout(watchdog)
      watchdog = setTimeout(() => controller.abort(), timeoutMs)
    }
    let heard = false
    try {
      arm()
      const { data, response } = await client.GET('/events', { parseAs: 'stream', signal: controller.signal })
      if (!response.ok || !data) return false
      onState('live')
      onConnected()
      for await (const message of parseSse(data, controller.signal)) {
        arm()
        heard = true
        if (message.event === 'heartbeat') continue
        const event = toEvent(message)
        if (event) onEvent(event)
      }
    } catch {
      // Treated like any other loss of the connection.
    } finally {
      clearTimeout(watchdog)
      controller.abort()
    }
    return heard
  }

  void (async () => {
    let delay = baseMs
    while (!stopped) {
      if (await connect()) delay = baseMs
      if (stopped) return
      onState('reconnecting')
      await sleep(delay)
      delay = Math.min(delay * 2, capMs)
    }
  })()

  return () => {
    stopped = true
    current?.abort()
    wake?.()
  }
}
