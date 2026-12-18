import { keysFor } from './invalidation'

test('a job change refetches the list and that job', () => {
  expect(keysFor({ type: 'job.changed', job_id: 4, kind: 'k', status: 'failed' })).toEqual([['jobs'], ['jobs', 4]])
})
test('a settings change refetches its area', () => {
  expect(keysFor({ type: 'settings.changed', area: 'updates' })).toEqual([['updates']])
  expect(keysFor({ type: 'settings.changed', area: 'notifications' })).toEqual([['notifications']])
})
test('an update change refetches updates', () => {
  expect(keysFor({ type: 'update.changed' })).toEqual([['updates']])
})
test('a notices change refetches notices', () => {
  expect(keysFor({ type: 'notices.changed' })).toEqual([['notices']])
})
test('calendar events refetch their data', () => {
  expect(keysFor({ type: 'calendar.accounts.changed' })).toEqual([['calendar', 'accounts']])
  expect(keysFor({ type: 'calendar.agenda.changed' })).toEqual([['calendar', 'agenda']])
  expect(keysFor({ type: 'calendar.rules.changed' })).toEqual([
    ['calendar', 'rules'],
    ['calendar', 'agenda'],
  ])
})
test('a reminders settings change refetches the reminder settings', () => {
  expect(keysFor({ type: 'settings.changed', area: 'reminders' })).toEqual([['settings', 'reminders']])
})
