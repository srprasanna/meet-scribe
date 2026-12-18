import { z } from 'zod'
import type { components } from '../api/schema'

export type AgendaItem = components['schemas']['AgendaItemInfo']

const DAY = /^\d{4}-\d{2}-\d{2}$/

/** Whether `text` is a real calendar day, `YYYY-MM-DD` (no 30 February, no month 13). */
const isDay = (text: string) => {
  if (!DAY.test(text)) return false
  const date = new Date(`${text}T00:00:00Z`)
  const year = date.getUTCFullYear()
  // Years far from now only give nonsense windows.
  return !Number.isNaN(date.getTime()) && date.toISOString().startsWith(text) && year >= 2000 && year <= 2100
}

/** `?day=YYYY-MM-DD` of the agenda page; a day that is missing or not real parses as `undefined`. */
export const daySearchSchema = z.object({
  day: z.string().refine(isDay).optional().catch(undefined),
})

/** The day asked for by a page path such as `/agenda?day=2026-12-20`, else `today`. */
export function parseDay(page: string, today: string): string {
  const query = page.split('?')[1] ?? ''
  const raw = new URLSearchParams(query).get('day') ?? undefined
  return daySearchSchema.parse({ day: raw }).day ?? today
}

/** The local day, `YYYY-MM-DD`, that an instant falls on in `zone`. */
export function dayKey(instant: Date, zone: string): string {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: zone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(instant)
  const part = (type: string) => parts.find((p) => p.type === type)?.value ?? ''
  return `${part('year')}-${part('month')}-${part('day')}`
}

/** `day` moved by `count` calendar days (not 24-hour steps, so clock changes do not matter). */
export function addDays(day: string, count: number): string {
  const date = new Date(`${day}T00:00:00Z`)
  date.setUTCDate(date.getUTCDate() + count)
  return date.toISOString().slice(0, 10)
}

/** How far `zone` is ahead of UTC at an instant, in milliseconds. */
function offsetAt(instant: Date, zone: string): number {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: zone,
    hourCycle: 'h23',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  }).formatToParts(instant)
  const n = (type: string) => Number(parts.find((p) => p.type === type)?.value)
  const asUtc = Date.UTC(n('year'), n('month') - 1, n('day'), n('hour'), n('minute'), n('second'))
  return asUtc - Math.floor(instant.getTime() / 1000) * 1000
}

/** The instant a local day starts in `zone`: its midnight, even on a day with a clock change. */
export function startOfDay(day: string, zone: string): Date {
  const wall = Date.parse(`${day}T00:00:00Z`)
  // The offset is looked up twice: the first guess may sit on the other side of a clock change.
  const first = wall - offsetAt(new Date(wall), zone)
  return new Date(wall - offsetAt(new Date(first), zone))
}

/** Meetings grouped by the local day they start on, days and meetings in time order. */
export function groupByLocalDay(items: AgendaItem[], zone: string): { day: string; items: AgendaItem[] }[] {
  const days = new Map<string, AgendaItem[]>()
  const ordered = [...items].sort((a, b) => Date.parse(a.start) - Date.parse(b.start))
  for (const item of ordered) {
    const day = dayKey(new Date(item.start), zone)
    days.set(day, [...(days.get(day) ?? []), item])
  }
  return [...days.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([day, list]) => ({ day, items: list }))
}
