import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { vi } from 'vitest'
import type { components } from '../api/schema'
import { renderWithProviders } from '../test-utils'
import AgendaPage from './AgendaPage'
import { account } from './test-helpers'

type AgendaItem = components['schemas']['AgendaItemInfo']

const core = { GET: vi.fn(), POST: vi.fn(), PUT: vi.fn(), DELETE: vi.fn() }
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  useCore: () => core,
}))

const ok = (data?: unknown) => ({ data, response: { ok: true, status: 200 } })

function meeting(over: Partial<AgendaItem> = {}): AgendaItem {
  return {
    id: 'm1',
    title: 'Planning',
    start: '2026-12-18T09:00:00Z',
    end: '2026-12-18T09:30:00Z',
    platform: 'teams',
    join_available: true,
    account_addresses: ['ana@example.com'],
    marked_for_recording: false,
    skipped: false,
    rule: null,
    ...over,
  }
}

let items: AgendaItem[]
let accounts: ReturnType<typeof account>[]
beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-12-18T08:00:00Z'))
  items = [meeting()]
  accounts = [account()]
  core.GET.mockImplementation(async (path: string) => (path === '/calendar/agenda' ? ok({ items }) : ok({ accounts })))
  core.PUT.mockResolvedValue(ok())
  core.POST.mockResolvedValue(ok())
})
afterEach(() => vi.useRealTimers())

const renderIt = (page = '/agenda', onNavigate = vi.fn(), zone = 'Europe/London') => {
  const view = renderWithProviders(<AgendaPage page={page} onNavigate={onNavigate} zone={zone} />)
  return { ...view, onNavigate }
}

const agendaCalls = () => core.GET.mock.calls.filter((c) => c[0] === '/calendar/agenda')

describe('agenda page', () => {
  it('lists today first, then the next days, each meeting with its details', async () => {
    items = [
      meeting({
        id: 'm2',
        title: 'Standup',
        start: '2026-12-19T10:00:00Z',
        end: '2026-12-19T10:15:00Z',
        platform: 'zoom',
      }),
      meeting({ rule: 'never', marked_for_recording: true }),
    ]
    renderIt()
    const days = await screen.findAllByRole('heading', { level: 3 })
    expect(days.map((d) => d.textContent)).toEqual(['Today, Friday 18 December', 'Tomorrow, Saturday 19 December'])
    const today = screen.getByRole('listitem', { name: /Planning/ })
    expect(within(today).getByText('09:00–09:30')).toBeInTheDocument()
    expect(within(today).getByText('Planning')).toBeInTheDocument()
    expect(within(today).getByText('Teams')).toBeInTheDocument()
    expect(within(today).getByText('ana@example.com')).toBeInTheDocument()
    expect(within(today).getByText('Marked for recording (recording arrives in a later version)')).toBeInTheDocument()
    expect(within(today).getByText('Never remind')).toBeInTheDocument()
    expect(screen.getByText('Zoom')).toBeInTheDocument()
  })

  it('asks for today and the 14 days after it, in the zone of the user', async () => {
    renderIt()
    await screen.findByText('Planning')
    expect(agendaCalls()[0]?.[1]).toEqual({
      params: { query: { from: '2026-12-18T00:00:00.000Z', to: '2027-01-01T00:00:00.000Z' } },
    })
  })

  it('shows the day asked for by the page, and falls back to today for an invalid one', async () => {
    renderIt('/agenda?day=2026-12-25')
    await screen.findByText('Planning')
    expect(agendaCalls()[0]?.[1].params.query.from).toBe('2026-12-25T00:00:00.000Z')
    renderIt('/agenda?day=not-a-day')
    await waitFor(() =>
      expect(agendaCalls().some((c) => c[1].params.query.from === '2026-12-18T00:00:00.000Z')).toBe(true),
    )
  })

  it('moves the window with Earlier, Later and Today', async () => {
    const { onNavigate } = renderIt('/agenda?day=2026-12-25')
    await screen.findByText('Planning')
    fireEvent.click(screen.getByRole('button', { name: 'Later' }))
    expect(onNavigate).toHaveBeenLastCalledWith('/agenda?day=2027-01-08')
    fireEvent.click(screen.getByRole('button', { name: 'Earlier' }))
    expect(onNavigate).toHaveBeenLastCalledWith('/agenda?day=2026-12-11')
    fireEvent.click(screen.getByRole('button', { name: 'Today' }))
    expect(onNavigate).toHaveBeenLastCalledWith('/agenda')
  })

  it('never asks for more than 744 hours, even over a clock change', async () => {
    renderIt('/agenda?day=2026-03-20')
    await screen.findByText('Planning')
    const [, args] = agendaCalls()[0] ?? []
    const { from, to } = (args as { params: { query: { from: string; to: string } } }).params.query
    expect((Date.parse(to) - Date.parse(from)) / 3_600_000).toBeLessThanOrEqual(744)
  })

  it('says plainly that there are no meetings', async () => {
    items = []
    renderIt()
    expect(await screen.findByText('No meetings in this period.')).toBeInTheDocument()
  })

  it('says there are no accounts and offers to connect one', async () => {
    accounts = []
    items = []
    const { onNavigate } = renderIt()
    expect(await screen.findByText('No calendar account is connected.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Connect a calendar' }))
    expect(onNavigate).toHaveBeenCalledWith('/settings/calendars')
  })

  it('shows a reconnect banner and still lists the meetings', async () => {
    accounts = [account({ state: 'needsReconnect', state_text: 'Sign in again.' })]
    const { onNavigate } = renderIt()
    expect(await screen.findByText('Planning')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Sign in again.')
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect' }))
    expect(onNavigate).toHaveBeenCalledWith('/settings/calendars')
  })

  it('disables Join without a link, and joins with one', async () => {
    items = [meeting({ id: 'm1' }), meeting({ id: 'm2', title: 'Chat', join_available: false })]
    renderIt()
    await screen.findByText('Planning')
    expect(
      within(screen.getByRole('listitem', { name: /Chat/ })).getByRole('button', { name: 'Join Chat' }),
    ).toBeDisabled()
    fireEvent.click(
      within(screen.getByRole('listitem', { name: /Planning/ })).getByRole('button', { name: 'Join Planning' }),
    )
    await waitFor(() =>
      expect(core.POST).toHaveBeenCalledWith('/calendar/meetings/{meeting_id}/join', {
        params: { path: { meeting_id: 'm1' } },
      }),
    )
  })

  it('shows a title with markup and line breaks as plain text', async () => {
    const title = '<b>Bold</b> <img src=x onerror=alert(1)>\n[link](http://x.test)'
    items = [meeting({ title })]
    const { container } = renderIt()
    const shown = await screen.findByText((_, el) => el?.tagName === 'P' && el.textContent === title.replace('\n', ' '))
    expect(shown).toBeInTheDocument()
    expect(container.querySelector('b, img, a')).toBeNull()
  })

  it('bounds a very long title', async () => {
    items = [meeting({ title: 'x'.repeat(500) })]
    renderIt()
    const shown = await screen.findByText(/^x+…$/)
    expect(Array.from(shown.textContent ?? '').length).toBeLessThanOrEqual(200)
  })

  it('marks, unmarks and skips, naming each meeting', async () => {
    items = [meeting({ marked_for_recording: true })]
    renderIt()
    await screen.findByText('Planning')
    fireEvent.click(screen.getByRole('button', { name: 'Unmark Planning' }))
    await waitFor(() =>
      expect(core.PUT).toHaveBeenCalledWith('/calendar/meetings/{meeting_id}/mark', {
        params: { path: { meeting_id: 'm1' } },
        body: { value: false },
      }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Skip Planning' }))
    await waitFor(() =>
      expect(core.PUT).toHaveBeenCalledWith('/calendar/meetings/{meeting_id}/skip', {
        params: { path: { meeting_id: 'm1' } },
        body: { value: true },
      }),
    )
  })

  it('offers Mark for an unmarked meeting and Unskip for a skipped one, and never creates a rule', async () => {
    items = [meeting({ skipped: true })]
    renderIt()
    await screen.findByText('Planning')
    expect(screen.getByText('Skipped')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Mark Planning for recording' }))
    await waitFor(() => expect(core.PUT).toHaveBeenCalled())
    expect(core.PUT.mock.calls[0]?.[1].body).toEqual({ value: true })
    fireEvent.click(screen.getByRole('button', { name: 'Unskip Planning' }))
    await waitFor(() => expect(core.PUT).toHaveBeenCalledTimes(2))
    expect(core.POST).not.toHaveBeenCalledWith('/calendar/rules', expect.anything())
  })

  it('shows the same words on the Mark and Skip buttons as their labels say', async () => {
    items = [
      meeting({ id: 'a', title: 'Planning' }),
      meeting({ id: 'b', title: 'Review', marked_for_recording: true, skipped: true }),
    ]
    renderIt()
    await screen.findByText('Planning')
    const plain = screen.getByRole('listitem', { name: 'Planning' })
    expect(within(plain).getByRole('button', { name: 'Mark Planning for recording' })).toHaveTextContent(/^Mark$/)
    expect(within(plain).getByRole('button', { name: 'Skip Planning' })).toHaveTextContent(/^Skip$/)
    const done = screen.getByRole('listitem', { name: 'Review' })
    expect(within(done).getByRole('button', { name: 'Unmark Review' })).toHaveTextContent(/^Unmark$/)
    expect(within(done).getByRole('button', { name: 'Unskip Review' })).toHaveTextContent(/^Unskip$/)
  })

  it('has a Rule button that opens the rule dialog for that meeting only', async () => {
    items = [meeting(), meeting({ id: 'm2', title: 'Review' })]
    const { onNavigate } = renderIt()
    await screen.findByText('Planning')
    expect(screen.queryByRole('button', { name: /Calendar settings/ })).not.toBeInTheDocument()
    const button = screen.getByRole('button', { name: 'Rule for Planning' })
    expect(button).toHaveTextContent(/^Rule$/)
    fireEvent.click(button)
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Planning')
    expect(onNavigate).not.toHaveBeenCalled()
    fireEvent.change(within(dialog).getByRole('combobox', { name: 'Action' }), { target: { value: 'never' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save rule' }))
    await waitFor(() => expect(core.POST).toHaveBeenCalled())
    expect(core.POST).toHaveBeenCalledWith('/calendar/meetings/{meeting_id}/rules', {
      params: { path: { meeting_id: 'm1' } },
      body: { scope: 'series', action: 'never' },
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('keeps the dialog open with the core detail when no rule can be made', async () => {
    core.POST.mockResolvedValue({
      error: { code: 'no_rule_key', detail: 'This meeting has no series.' },
      response: { ok: false, status: 422 },
    })
    renderIt()
    await screen.findByText('Planning')
    fireEvent.click(screen.getByRole('button', { name: 'Rule for Planning' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Save rule' }))
    expect(await screen.findByText('This meeting has no series.')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('marking, unmarking and skipping never create a rule of any kind', async () => {
    items = [meeting({ marked_for_recording: true })]
    renderIt()
    await screen.findByText('Planning')
    fireEvent.click(screen.getByRole('button', { name: 'Unmark Planning' }))
    await waitFor(() => expect(core.PUT).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: 'Skip Planning' }))
    await waitFor(() => expect(core.PUT).toHaveBeenCalledTimes(2))
    expect(core.POST).not.toHaveBeenCalled()
  })

  describe.each([
    ['Join', 'Join Planning', 'POST', '/calendar/meetings/{meeting_id}/join'],
    ['Mark', 'Mark Planning for recording', 'PUT', '/calendar/meetings/{meeting_id}/mark'],
    ['Skip', 'Skip Planning', 'PUT', '/calendar/meetings/{meeting_id}/skip'],
  ] as const)('%s while its request is pending', (_, name, method, path) => {
    it('is disabled and a second click sends nothing', async () => {
      let finish: (value: unknown) => void = () => {}
      core[method].mockImplementation(() => new Promise((resolve) => (finish = resolve)))
      renderIt()
      await screen.findByText('Planning')
      const button = screen.getByRole('button', { name })
      fireEvent.click(button)
      await waitFor(() => expect(button).toBeDisabled())
      fireEvent.click(button)
      expect(core[method].mock.calls.filter((c) => c[0] === path)).toHaveLength(1)
      await act(async () => finish(ok()))
      await waitFor(() => expect(button).toBeEnabled())
    })
  })

  it('rolls over at local midnight, and stops its timer when it goes away', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(new Date('2026-12-18T23:59:00Z'))
    items = [meeting({ start: '2026-12-19T09:00:00Z', end: '2026-12-19T09:30:00Z' })]
    const { unmount } = renderIt()
    // The query settles on real microtasks: let them run without moving the clock.
    await act(async () => {
      await Promise.resolve()
    })
    await waitFor(() => expect(screen.getAllByRole('heading', { level: 3 }).length).toBe(1))
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Tomorrow, Saturday 19 December')
    await act(async () => {
      vi.setSystemTime(new Date('2026-12-19T00:00:30Z'))
      vi.advanceTimersByTime(60_000)
    })
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Today, Saturday 19 December')
    unmount()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('keeps the list on screen while another day loads', async () => {
    const { rerender } = renderIt('/agenda')
    await screen.findByText('Planning')
    let finish: (value: unknown) => void = () => {}
    core.GET.mockImplementation((path: string) =>
      path === '/calendar/agenda' ? new Promise((resolve) => (finish = resolve)) : Promise.resolve(ok({ accounts })),
    )
    rerender(<AgendaPage page="/agenda?day=2026-12-25" onNavigate={vi.fn()} zone="Europe/London" />)
    await waitFor(() => expect(agendaCalls().some((c) => c[1].params.query.from.startsWith('2026-12-25'))).toBe(true))
    expect(screen.getByText('Planning')).toBeInTheDocument()
    expect(screen.queryByText('Loading the agenda…')).not.toBeInTheDocument()
    await act(async () => finish(ok({ items: [meeting({ id: 'n', title: 'Next week' })] })))
    expect(await screen.findByText('Next week')).toBeInTheDocument()
    expect(screen.queryByText('Planning')).not.toBeInTheDocument()
  })

  it('tells the user when an action fails', async () => {
    core.PUT.mockResolvedValue({ error: { code: 'x', detail: 'Not now.' }, response: { ok: false, status: 409 } })
    renderIt()
    await screen.findByText('Planning')
    fireEvent.click(screen.getByRole('button', { name: 'Skip Planning' }))
    expect(await screen.findByText('Not now.')).toBeInTheDocument()
  })

  it("shows the core's message when the window is refused", async () => {
    core.GET.mockImplementation(async (path: string) =>
      path === '/calendar/agenda'
        ? { error: { code: 'invalid_range', detail: 'That period is too long.' }, response: { ok: false, status: 422 } }
        : ok({ accounts }),
    )
    renderIt()
    expect(await screen.findByText('That period is too long.')).toBeInTheDocument()
  })

  it('shows new data after the agenda is invalidated, without a reload', async () => {
    const { queryClient } = renderIt()
    await screen.findByText('Planning')
    items = [meeting({ id: 'm9', title: 'Moved to later' })]
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: ['calendar', 'agenda'] })
    })
    expect(await screen.findByText('Moved to later')).toBeInTheDocument()
    expect(screen.queryByText('Planning')).not.toBeInTheDocument()
  })
})
