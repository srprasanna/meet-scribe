import type { QueryKey } from '@tanstack/react-query'
import type { z } from 'zod'
import { zEventEnvelope } from '../api/events.zod'

/** Any event the core sends; generated from the API's `EventEnvelope`. */
export const coreEventSchema = zEventEnvelope
export type CoreEvent = z.infer<typeof coreEventSchema>

/** The queries an event says may be out of date. Events only prompt a refetch; they carry no data to store. */
export function keysFor(event: CoreEvent): QueryKey[] {
  switch (event.type) {
    case 'job.changed':
      return [['jobs'], ['jobs', event.job_id]]
    case 'settings.changed':
      // Reminder settings live under `settings` (design D9); the other areas are keyed by their name.
      return event.area === 'reminders' ? [['settings', 'reminders']] : [[event.area]]
    case 'update.changed':
      return [['updates']]
    case 'notices.changed':
      return [['notices']]
    case 'calendar.accounts.changed':
      return [['calendar', 'accounts']]
    case 'calendar.agenda.changed':
      return [['calendar', 'agenda']]
    case 'calendar.rules.changed':
      return [['calendar', 'rules'], ['calendar', 'agenda']]
  }
}
