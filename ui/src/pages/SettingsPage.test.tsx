import { fireEvent, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { renderWithProviders } from '../test-utils'
import SettingsPage from './SettingsPage'

vi.mock('../calendar/AccountSettings', () => ({ default: () => <p>Calendar accounts section</p> }))
vi.mock('../calendar/ReminderSettings', () => ({ default: () => <p>Reminder settings section</p> }))
vi.mock('../calendar/RulesList', () => ({ default: () => <p>Rules list section</p> }))
vi.mock('./ProvidersPage', () => ({ default: () => null }))
vi.mock('./DataPage', () => ({ default: () => null }))
vi.mock('./DiagnosticsPage', () => ({ default: () => null }))
vi.mock('./UpdatesPage', () => ({ default: () => null }))
vi.mock('../notifications/NotificationSettings', () => ({ default: () => null }))
vi.mock('../onboarding/ResumeSetup', () => ({ default: () => null }))
vi.mock('../StartAtLogin', () => ({ default: () => null }))

it('has a Calendars section with the account settings', () => {
  const onNavigate = vi.fn()
  const view = renderWithProviders(<SettingsPage page="/settings" onNavigate={onNavigate} onResumeSetup={vi.fn()} />)
  expect(screen.queryByText('Calendar accounts section')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Calendars' }))
  expect(onNavigate).toHaveBeenCalledWith('/settings/calendars')
  view.rerender(<SettingsPage page="/settings/calendars" onNavigate={onNavigate} onResumeSetup={vi.fn()} />)
  expect(screen.getByRole('heading', { name: 'Calendars' })).toBeInTheDocument()
  expect(screen.getByText('Calendar accounts section')).toBeInTheDocument()
})

it('has a Reminders section with the lead time and the rules', () => {
  const onNavigate = vi.fn()
  const view = renderWithProviders(<SettingsPage page="/settings" onNavigate={onNavigate} onResumeSetup={vi.fn()} />)
  expect(screen.queryByText('Reminder settings section')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Reminders' }))
  expect(onNavigate).toHaveBeenCalledWith('/settings/reminders')
  view.rerender(<SettingsPage page="/settings/reminders" onNavigate={onNavigate} onResumeSetup={vi.fn()} />)
  expect(screen.getByRole('heading', { name: 'Reminders' })).toBeInTheDocument()
  expect(screen.getByText('Reminder settings section')).toBeInTheDocument()
  expect(screen.getByText('Rules list section')).toBeInTheDocument()
})
