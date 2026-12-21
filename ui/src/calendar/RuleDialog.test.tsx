import { fireEvent, screen, waitFor } from '@testing-library/react'
import { CoreApiError } from '../api/query-client'
import { renderWithProviders } from '../test-utils'
import * as q from './queries'
import RuleDialog from './RuleDialog'
import { mutation } from './test-helpers'

vi.mock('./queries')

let create: ReturnType<typeof mutation>
let onClose: () => void
beforeEach(() => {
  vi.resetAllMocks()
  create = mutation()
  onClose = vi.fn()
  vi.mocked(q.useCreateMeetingRule).mockReturnValue(create as never)
  vi.mocked(q.useCreateRule).mockReturnValue(mutation() as never)
})
const open = () => renderWithProviders(<RuleDialog meetingId="m1" meetingTitle="Planning" onClose={onClose} />)

it('is made for the meeting and its hook is given only the meeting id', () => {
  open()
  expect(q.useCreateMeetingRule).toHaveBeenCalledWith('m1')
  expect(screen.getByRole('dialog', { name: /Rule/ })).toHaveTextContent('Planning')
})

it('offers always and never remind in the form, and auto-record only through its own labelled button', () => {
  open()
  const action = screen.getByRole('combobox', { name: 'Action' })
  const options = Array.from(action.querySelectorAll('option')).map((o) => o.value)
  expect(options).toEqual(['always', 'never'])
  const auto = screen.getByRole('button', { name: /Auto-mark for recording \(marks only, recording comes later\)/ })
  expect(screen.getByText(/only marks the meeting for recording for now/)).toBeInTheDocument()
  expect(auto).toBeInTheDocument()
})

it.each([
  ['series', 'Meetings in this series'],
  ['organiser', 'Meetings from this organiser'],
])('creates a %s rule', async (scope, label) => {
  open()
  fireEvent.change(screen.getByRole('combobox', { name: 'Applies to' }), { target: { value: scope } })
  expect(screen.getByRole('combobox', { name: 'Applies to' })).toHaveDisplayValue(label)
  fireEvent.change(screen.getByRole('combobox', { name: 'Action' }), { target: { value: 'never' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save rule' }))
  await waitFor(() => expect(create.mutateAsync).toHaveBeenCalledWith({ scope, action: 'never' }))
  await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
})

it('creates an auto-record rule only from its button', async () => {
  open()
  fireEvent.click(screen.getByRole('button', { name: 'Save rule' }))
  await waitFor(() => expect(create.mutateAsync).toHaveBeenCalledWith({ scope: 'series', action: 'always' }))
  create.mutateAsync.mockClear()
  fireEvent.click(screen.getByRole('button', { name: /Auto-mark for recording/ }))
  await waitFor(() => expect(create.mutateAsync).toHaveBeenCalledWith({ scope: 'series', action: 'auto_record' }))
})

it('stays open with the core detail on error, including no_rule_key', async () => {
  create.mutateAsync.mockRejectedValue(new CoreApiError('no_rule_key', 'This meeting has no series to make a rule for.'))
  open()
  fireEvent.click(screen.getByRole('button', { name: 'Save rule' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('This meeting has no series to make a rule for.')
  expect(onClose).not.toHaveBeenCalled()
  expect(screen.getByRole('dialog')).toBeInTheDocument()
})

it('cannot be submitted twice while pending', () => {
  vi.mocked(q.useCreateMeetingRule).mockReturnValue({ ...create, isPending: true } as never)
  open()
  expect(screen.getByRole('button', { name: 'Save rule' })).toBeDisabled()
  expect(screen.getByRole('button', { name: /Auto-mark for recording/ })).toBeDisabled()
})

it('Escape and Cancel close it without a call', async () => {
  open()
  fireEvent.keyDown(await screen.findByRole('dialog'), { key: 'Escape' })
  await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(onClose).toHaveBeenCalledTimes(2)
  expect(create.mutateAsync).not.toHaveBeenCalled()
})

it('moves focus into the dialog', async () => {
  open()
  await waitFor(() => expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true))
})

it('bounds a huge title in the heading', () => {
  renderWithProviders(<RuleDialog meetingId="m1" meetingTitle={`T\u202E${'y'.repeat(100_000)}`} onClose={onClose} />)
  expect((screen.getByRole('dialog').textContent ?? '').length).toBeLessThan(1500)
})
