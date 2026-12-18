import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import { SETUP_GUIDE_URL } from './links'
import * as q from './queries'
import SetupGuideButton from './SetupGuideButton'
import { mutation } from './test-helpers'

vi.mock('./queries')

beforeEach(() => vi.resetAllMocks())

it('asks the core to open the guide and navigates nowhere', async () => {
  const open = mutation()
  vi.mocked(q.useOpenSetupGuide).mockReturnValue(open as never)
  const windowOpen = vi.spyOn(window, 'open')
  renderWithProviders(<SetupGuideButton />)
  expect(screen.queryByRole('link')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'How to set up an app registration' }))
  await waitFor(() => expect(open.mutateAsync).toHaveBeenCalledTimes(1))
  expect(windowOpen).not.toHaveBeenCalled()
  expect(screen.queryByText(SETUP_GUIDE_URL)).not.toBeInTheDocument()
})

it('is disabled while the request runs', () => {
  vi.mocked(q.useOpenSetupGuide).mockReturnValue({ ...mutation(), isPending: true } as never)
  renderWithProviders(<SetupGuideButton />)
  expect(screen.getByRole('button', { name: 'How to set up an app registration' })).toBeDisabled()
})

it('shows the address as selectable text when the core cannot open it', async () => {
  const open = mutation()
  open.mutateAsync.mockRejectedValue(new CoreApiError('open_failed', 'The guide did not open.'))
  vi.mocked(q.useOpenSetupGuide).mockReturnValue(open as never)
  renderWithProviders(<SetupGuideButton />)
  fireEvent.click(screen.getByRole('button', { name: 'How to set up an app registration' }))
  const address = await screen.findByText(SETUP_GUIDE_URL)
  expect(address).toHaveStyle({ userSelect: 'all' })
  expect(address.closest('a')).toBeNull()
})

it('shows the core text for any other failure', async () => {
  const open = mutation()
  open.mutateAsync.mockRejectedValue(new CoreApiError('something_new', 'Not now.'))
  vi.mocked(q.useOpenSetupGuide).mockReturnValue(open as never)
  renderWithProviders(<SetupGuideButton />)
  fireEvent.click(screen.getByRole('button', { name: 'How to set up an app registration' }))
  expect(await screen.findByText('Not now.')).toBeInTheDocument()
  expect(screen.queryByText(SETUP_GUIDE_URL)).not.toBeInTheDocument()
})
