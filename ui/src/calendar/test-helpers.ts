import { vi } from 'vitest'
import type { components } from '../api/schema'

export type Vendor = components['schemas']['CalendarVendorInfo']
export type Account = components['schemas']['AccountInfo']

export const microsoft: Vendor = {
  id: 'microsoft',
  name: 'Microsoft 365',
  capabilities: [],
  builtin_registration: false,
  builtin_warns_unverified: false,
  registration: [
    { id: 'client_id', label: 'Application (client) ID', secret: false, required: true },
    { id: 'authority', label: 'Authority (common, or a tenant)', secret: false, required: false },
  ],
}

export const google: Vendor = {
  id: 'google',
  name: 'Google Calendar',
  capabilities: [],
  builtin_registration: false,
  builtin_warns_unverified: false,
  registration: [
    { id: 'client_id', label: 'Client ID', secret: false, required: true },
    { id: 'client_secret', label: 'Client secret', secret: true, required: true },
  ],
}

export const GUID = '0b6f3c1e-1d2a-4c55-9a8e-6f1f2d3c4b5a'

export function account(over: Partial<Account> = {}): Account {
  return {
    id: 'a1',
    vendor_id: 'microsoft',
    address: 'ana@example.com',
    display_name: 'Ana',
    state: 'working',
    state_text: 'Connected.',
    last_sync_at: '2026-12-18T09:30:00Z',
    removing: false,
    calendars_unreachable: false,
    missing_calendars: [],
    registration_source: 'own',
    registration: { client_id: GUID, authority: 'common', client_secret: null },
    ...over,
  }
}

/** The result of a mocked mutation hook: `mutateAsync` resolves with `result`. */
export function mutation(result?: unknown) {
  const mutateAsync = vi.fn().mockResolvedValue(result)
  return { mutateAsync, mutate: mutateAsync, isPending: false, error: null, reset: vi.fn() }
}

export function queryResult<T>(data: T) {
  return { data, error: null, isPending: false, isError: false, isSuccess: true }
}
