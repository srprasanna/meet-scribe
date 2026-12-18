import { describe, expect, it } from 'vitest'
import type { components } from '../api/schema'
import { addDays, dayKey, daySearchSchema, groupByLocalDay, parseDay, startOfDay } from './agendaDays'

type AgendaItem = components['schemas']['AgendaItemInfo']

const item = (id: string, start: string): AgendaItem => ({
  id,
  title: id,
  start,
  end: new Date(Date.parse(start) + 30 * 60_000).toISOString(),
  platform: 'other',
  join_available: false,
  account_addresses: [],
  marked_for_recording: false,
  skipped: false,
  rule: null,
})

describe('groupByLocalDay', () => {
  it('puts the same instant on the day of each zone', () => {
    const late = item('late', '2026-12-18T20:00:00Z')
    expect(groupByLocalDay([late], 'Europe/London').map((g) => g.day)).toEqual(['2026-12-18'])
    expect(groupByLocalDay([late], 'Asia/Kolkata').map((g) => g.day)).toEqual(['2026-12-19'])
  })

  it('keeps the right day across the spring clock change in London', () => {
    // Clocks go forward at 01:00 UTC on 29 March 2026: 23:30Z is already 00:30 on the 30th.
    const groups = groupByLocalDay(
      [item('c', '2026-03-29T23:30:00Z'), item('a', '2026-03-29T00:30:00Z'), item('b', '2026-03-29T22:30:00Z')],
      'Europe/London',
    )
    expect(groups.map((g) => [g.day, g.items.map((i) => i.id)])).toEqual([
      ['2026-03-29', ['a', 'b']],
      ['2026-03-30', ['c']],
    ])
  })

  it('keeps the right day across the autumn clock change in New York', () => {
    // Clocks go back at 06:00 UTC on 1 November 2026.
    const groups = groupByLocalDay(
      [item('x', '2026-11-01T04:30:00Z'), item('y', '2026-11-01T05:30:00Z'), item('z', '2026-11-02T05:30:00Z')],
      'America/New_York',
    )
    expect(groups.map((g) => [g.day, g.items.map((i) => i.id)])).toEqual([
      ['2026-11-01', ['x', 'y']],
      ['2026-11-02', ['z']],
    ])
  })

  it('orders days and the meetings of a day by start, and groups nothing when empty', () => {
    const groups = groupByLocalDay(
      [item('2', '2026-12-19T10:00:00Z'), item('1b', '2026-12-18T11:00:00Z'), item('1a', '2026-12-18T09:00:00Z')],
      'UTC',
    )
    expect(groups.map((g) => [g.day, g.items.map((i) => i.id)])).toEqual([
      ['2026-12-18', ['1a', '1b']],
      ['2026-12-19', ['2']],
    ])
    expect(groupByLocalDay([], 'UTC')).toEqual([])
  })
})

describe('days in a zone', () => {
  it('starts a day at local midnight, whatever the clock change', () => {
    expect(startOfDay('2026-03-29', 'Europe/London').toISOString()).toBe('2026-03-29T00:00:00.000Z')
    expect(startOfDay('2026-03-30', 'Europe/London').toISOString()).toBe('2026-03-29T23:00:00.000Z')
    expect(startOfDay('2026-12-19', 'Asia/Kolkata').toISOString()).toBe('2026-12-18T18:30:00.000Z')
  })

  it('names the day of an instant and adds days on the calendar', () => {
    expect(dayKey(new Date('2026-12-18T20:00:00Z'), 'Asia/Kolkata')).toBe('2026-12-19')
    expect(addDays('2026-12-30', 3)).toBe('2027-01-02')
    expect(addDays('2026-03-01', -1)).toBe('2026-02-28')
  })
})

describe('daySearchSchema and parseDay', () => {
  const today = '2026-12-18'
  it('accepts a real day', () => {
    expect(daySearchSchema.parse({ day: '2026-12-20' })).toEqual({ day: '2026-12-20' })
    expect(parseDay('/agenda?day=2026-12-20', today)).toBe('2026-12-20')
  })

  it.each(['', 'x', '2026-13-01', '2026-02-30', '2026-1-1', '2026-12-20T00:00'])(
    'falls back to today for %j',
    (bad) => {
      expect(parseDay(`/agenda?day=${bad}`, today)).toBe(today)
    },
  )

  it.each(['0001-01-01', '1999-12-31', '2101-01-01', '9999-12-31'])('falls back to today for the year of %s', (bad) => {
    expect(parseDay(`/agenda?day=${bad}`, today)).toBe(today)
  })

  it('accepts the first and last day of the years allowed', () => {
    expect(parseDay('/agenda?day=2000-01-01', today)).toBe('2000-01-01')
    expect(parseDay('/agenda?day=2100-12-31', today)).toBe('2100-12-31')
  })

  it('falls back to today without a day, or without a query', () => {
    expect(parseDay('/agenda', today)).toBe(today)
    expect(parseDay('/agenda?other=1', today)).toBe(today)
  })
})
