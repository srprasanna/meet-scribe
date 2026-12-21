import { fireEvent, screen, waitFor } from '@testing-library/react'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import * as q from './queries'
import ReminderSettings from './ReminderSettings'
import { mutation, queryResult } from './test-helpers'

vi.mock('./queries')

let save: ReturnType<typeof mutation>
beforeEach(() => {
  vi.resetAllMocks()
  save = mutation()
  vi.mocked(q.useReminderSettings).mockReturnValue(queryResult({ lead_minutes: 2 }) as never)
  vi.mocked(q.useSaveReminderSettings).mockReturnValue(save as never)
})

const field = () => screen.getByRole('textbox', { name: /Remind me/ })
const type = (text: string) => fireEvent.change(field(), { target: { value: text } })
const submit = () => fireEvent.click(screen.getByRole('button', { name: 'Save' }))

describe('lead time', () => {
  it('starts at what the core has saved', () => {
    renderWithProviders(<ReminderSettings />)
    expect(field()).toHaveValue('2')
  })

  it.each(['-1', '61', '2.5', '', ' ', '1e1', '2abc'])('refuses %j with a message and sends nothing', (text) => {
    renderWithProviders(<ReminderSettings />)
    type(text)
    submit()
    expect(screen.getByText(/whole number of minutes from 0 to 60/)).toBeInTheDocument()
    expect(save.mutateAsync).not.toHaveBeenCalled()
  })

  it.each([
    ['10', 10],
    ['0', 0],
    ['60', 60],
  ])('saves %s', async (text, minutes) => {
    renderWithProviders(<ReminderSettings />)
    type(text)
    submit()
    await waitFor(() => expect(save.mutateAsync).toHaveBeenCalledWith({ lead_minutes: minutes }))
    expect(screen.queryByText(/whole number of minutes/)).not.toBeInTheDocument()
  })

  it('clears an earlier refusal once the value is fine', async () => {
    renderWithProviders(<ReminderSettings />)
    type('61')
    submit()
    expect(screen.getByText(/whole number of minutes/)).toBeInTheDocument()
    type('5')
    submit()
    await waitFor(() => expect(save.mutateAsync).toHaveBeenCalledTimes(1))
    expect(screen.queryByText(/whole number of minutes/)).not.toBeInTheDocument()
  })

  it("shows the core's own text when the save fails", async () => {
    save.mutateAsync.mockRejectedValue(new CoreApiError('invalid_lead', 'Lead time must be 0 to 60.'))
    renderWithProviders(<ReminderSettings />)
    type('5')
    submit()
    expect(await screen.findByRole('alert')).toHaveTextContent('Lead time must be 0 to 60.')
  })

  it('cannot be saved twice while the save is pending', () => {
    vi.mocked(q.useSaveReminderSettings).mockReturnValue({ ...save, isPending: true } as never)
    renderWithProviders(<ReminderSettings />)
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    expect(field()).toBeDisabled()
  })

  it('tells that it is loading or unreadable instead of showing a made-up value', () => {
    vi.mocked(q.useReminderSettings).mockReturnValue({ data: undefined, error: new CoreApiError('x', 'No.') } as never)
    renderWithProviders(<ReminderSettings />)
    expect(screen.getByRole('alert')).toHaveTextContent('No.')
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  })
})

describe('unsaved time', () => {
  it('is told while a typed time differs, and cleared when the form goes away', () => {
    const told = vi.fn()
    const view = renderWithProviders(<ReminderSettings onDirtyChange={told} />)
    expect(told).toHaveBeenLastCalledWith(false)
    type('9')
    expect(told).toHaveBeenLastCalledWith(true)
    view.unmount()
    expect(told).toHaveBeenLastCalledWith(false)
  })
})
