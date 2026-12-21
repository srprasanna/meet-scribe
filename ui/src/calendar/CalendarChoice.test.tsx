import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import CalendarChoice from './CalendarChoice'
import * as q from './queries'
import { mutation, queryResult } from './test-helpers'

vi.mock('./queries')

let watch: ReturnType<typeof mutation>
beforeEach(() => {
  vi.resetAllMocks()
  watch = mutation()
  vi.mocked(q.useWatchCalendars).mockReturnValue(watch as never)
})

const cal = (id: string, name: string, primary = false, watched = false) => ({ id, name, primary, watched })
const calendars = (...c: ReturnType<typeof cal>[]) =>
  vi.mocked(q.useAccountCalendars).mockReturnValue(queryResult({ calendars: c }) as never)

it('shows the watched flags as the core returned them, and saves a change', async () => {
  calendars(cal('c1', 'Work', true, true), cal('c2', 'Holidays'))
  renderWithProviders(<CalendarChoice accountId="a1" />)
  expect(q.useAccountCalendars).toHaveBeenCalledWith('a1')
  expect(screen.getByRole('checkbox', { name: 'Work' })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: 'Holidays' })).not.toBeChecked()
  expect(screen.getByRole('button', { name: 'Save calendars' })).toBeDisabled()
  await act(async () => void fireEvent.click(screen.getByRole('checkbox', { name: 'Holidays' })))
  fireEvent.click(screen.getByRole('button', { name: 'Save calendars' }))
  await waitFor(() => expect(watch.mutateAsync).toHaveBeenCalledWith({ accountId: 'a1', watched: ['c1', 'c2'] }))
  expect(await screen.findByText('Saved.')).toBeInTheDocument()
})

it('ticks nothing when the core says nothing is watched, and offers no save until something changes', async () => {
  calendars(cal('c1', 'Work', true), cal('c2', 'Holidays'))
  renderWithProviders(<CalendarChoice accountId="a1" />)
  expect(screen.queryAllByRole('checkbox', { checked: true })).toHaveLength(0)
  expect(screen.getByRole('button', { name: 'Save calendars' })).toBeDisabled()
  expect(screen.queryByText('Saved.')).not.toBeInTheDocument()
  expect(watch.mutateAsync).not.toHaveBeenCalled()
})

it('shows what was chosen before', () => {
  calendars(cal('c1', 'Work', true), cal('c2', 'Holidays', false, true))
  renderWithProviders(<CalendarChoice accountId="a1" />)
  expect(screen.getByRole('checkbox', { name: 'Work' })).not.toBeChecked()
  expect(screen.getByRole('checkbox', { name: 'Holidays' })).toBeChecked()
})

it('can save an empty choice, which watches nothing', async () => {
  calendars(cal('c1', 'Work', true, true))
  renderWithProviders(<CalendarChoice accountId="a1" />)
  await act(async () => void fireEvent.click(screen.getByRole('checkbox', { name: 'Work' })))
  fireEvent.click(screen.getByRole('button', { name: 'Save calendars' }))
  await waitFor(() => expect(watch.mutateAsync).toHaveBeenCalledWith({ accountId: 'a1', watched: [] }))
})

it('shows why saving failed, and not Saved.', async () => {
  calendars(cal('c1', 'Work', true))
  watch.mutateAsync.mockRejectedValue(new CoreApiError('calendar_not_found', 'A chosen calendar is gone.'))
  renderWithProviders(<CalendarChoice accountId="a1" />)
  await act(async () => void fireEvent.click(screen.getByRole('checkbox', { name: 'Work' })))
  fireEvent.click(screen.getByRole('button', { name: 'Save calendars' }))
  expect(await screen.findByText('A chosen calendar is gone.')).toBeInTheDocument()
  expect(screen.queryByText('Saved.')).not.toBeInTheDocument()
})

it('renders a calendar name as bounded text', () => {
  calendars(cal('c1', `<b>x</b>${'y'.repeat(400)}`, true, true))
  const { container } = renderWithProviders(<CalendarChoice accountId="a1" />)
  expect(container.querySelector('b')).toBeNull()
  expect(screen.getByRole('checkbox', { name: /^<b>x<\/b>y+…$/ })).toBeInTheDocument()
})

it('says when the calendars cannot be listed', () => {
  vi.mocked(q.useAccountCalendars).mockReturnValue({
    data: undefined,
    isPending: false,
    error: new CoreApiError('vendor_unreachable', 'Could not reach the vendor.'),
  } as never)
  renderWithProviders(<CalendarChoice accountId="a1" />)
  expect(screen.getByRole('alert')).toHaveTextContent('Could not reach the vendor.')
})

it('tells whether the ticks differ from what is saved, and that nothing is unsaved once it goes away', async () => {
  calendars(cal('c1', 'Work', true, true), cal('c2', 'Holidays'))
  const told = vi.fn()
  const view = renderWithProviders(<CalendarChoice accountId="a1" onDirtyChange={told} />)
  expect(told).toHaveBeenLastCalledWith(false)
  await act(async () => void fireEvent.click(screen.getByRole('checkbox', { name: 'Holidays' })))
  expect(told).toHaveBeenLastCalledWith(true)
  view.unmount()
  expect(told).toHaveBeenLastCalledWith(false)
})
