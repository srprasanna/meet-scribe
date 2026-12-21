import { fireEvent, screen, waitFor } from '@testing-library/react'
import { vi } from 'vitest'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import NoticeBanner from './NoticeBanner'
import NotificationSettings from './NotificationSettings'
import * as queries from './queries'

vi.mock('./queries')

const notice = {
  id: 'n1',
  category: 'updates',
  title: 'Update ready',
  body: 'Version 2 is ready to install.',
  actions: [{ id: 'open', label: 'Open updates' }],
  page: null,
}

function mockNotices(notices: (typeof notice)[]) {
  const dismiss = vi.fn()
  const run = vi.fn()
  vi.mocked(queries.useNotices).mockReturnValue({ data: notices } as never)
  vi.mocked(queries.useDismissNotice).mockReturnValue({ mutate: dismiss } as never)
  vi.mocked(queries.useRunNoticeAction).mockReturnValue({ mutate: run } as never)
  return { dismiss, run }
}

function mockSettings(enabled: boolean, save = vi.fn(), error: Error | null = null) {
  vi.mocked(queries.useNotificationSettings).mockReturnValue({
    data: { categories: [{ id: 'updates', label: 'Updates', enabled }] },
  } as never)
  vi.mocked(queries.useSetNotificationCategory).mockReturnValue({ mutate: save, error, isPending: false } as never)
  return save
}

beforeEach(() => vi.resetAllMocks())

test('banner shows text and action buttons by role', () => {
  mockNotices([notice])
  renderWithProviders(<NoticeBanner />)
  expect(screen.getByRole('status')).toHaveTextContent('Update ready')
  expect(screen.getByRole('status')).toHaveTextContent('Version 2 is ready to install.')
  expect(screen.getByRole('button', { name: 'Open updates' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Dismiss' })).toBeInTheDocument()
})

test('action button runs the action', () => {
  const { run } = mockNotices([notice])
  renderWithProviders(<NoticeBanner />)
  fireEvent.click(screen.getByRole('button', { name: 'Open updates' }))
  expect(run).toHaveBeenCalledWith({ noticeId: 'n1', actionId: 'open' })
})

test('dismiss button dismisses', () => {
  const { dismiss } = mockNotices([notice])
  renderWithProviders(<NoticeBanner />)
  fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
  expect(dismiss).toHaveBeenCalledWith('n1')
})

test('no banner when no notices', () => {
  mockNotices([])
  renderWithProviders(<NoticeBanner />)
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})

test('category switch reflects the core and saves', async () => {
  const save = mockSettings(true)
  renderWithProviders(<NotificationSettings />)
  const box = screen.getByRole('checkbox', { name: 'Updates' })
  expect(box).toHaveProperty('checked', true)
  fireEvent.click(box)
  await waitFor(() => expect(save).toHaveBeenCalledWith({ category: 'updates', enabled: false }, expect.anything()))
})

test('a failed save shows the detail from the core', () => {
  mockSettings(true, vi.fn(), new CoreApiError('bad', 'Could not save that.'))
  renderWithProviders(<NotificationSettings />)
  expect(screen.getByRole('alert')).toHaveTextContent('Could not save that.')
})

test('the reminders category appears with the others and saves under its own id', async () => {
  const save = vi.fn()
  vi.mocked(queries.useNotificationSettings).mockReturnValue({
    data: {
      categories: [
        { id: 'updates', label: 'Updates', enabled: true },
        { id: 'reminders', label: 'Reminders', enabled: true },
      ],
    },
  } as never)
  vi.mocked(queries.useSetNotificationCategory).mockReturnValue({ mutate: save, error: null, isPending: false } as never)
  renderWithProviders(<NotificationSettings />)
  expect(screen.getByRole('checkbox', { name: 'Updates' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('checkbox', { name: 'Reminders' }))
  await waitFor(() => expect(save).toHaveBeenCalledWith({ category: 'reminders', enabled: false }, expect.anything()))
})
