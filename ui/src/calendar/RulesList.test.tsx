import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { CoreApiError } from '../api/query-client'
import type { components } from '../api/schema'
import { renderWithProviders } from '../test-utils'
import * as q from './queries'
import RulesList from './RulesList'
import { mutation, queryResult } from './test-helpers'

vi.mock('./queries')

type Rule = components['schemas']['RuleInfo']
const rule = (over: Partial<Rule> = {}): Rule => ({
  id: 'r1',
  scope: 'series',
  key: 'SECRET-SERIES-KEY',
  action: 'always',
  created_at: '2026-12-01T10:00:00Z',
  label: 'Weekly planning',
  ...over,
})

let create: ReturnType<typeof mutation>
let remove: ReturnType<typeof mutation>
beforeEach(() => {
  vi.resetAllMocks()
  create = mutation()
  remove = mutation()
  vi.mocked(q.useCreateRule).mockReturnValue(create as never)
  vi.mocked(q.useDeleteRule).mockReturnValue(remove as never)
})
const rules = (...list: Rule[]) => vi.mocked(q.useRules).mockReturnValue(queryResult({ rules: list }) as never)

it('says there are no rules', () => {
  rules()
  renderWithProviders(<RulesList />)
  expect(screen.getByText(/No rules yet/)).toBeInTheDocument()
})

it('shows scope, label and action of each rule, never the key', () => {
  rules(
    rule(),
    rule({ id: 'r2', scope: 'organiser', label: 'boss@example.com', action: 'never', key: 'boss@example.com' }),
    rule({ id: 'r3', scope: 'series', label: null, action: 'auto_record' }),
  )
  renderWithProviders(<RulesList />)
  const [a, b, c] = screen.getAllByRole('listitem')
  expect(a).toHaveTextContent('Meeting series')
  expect(a).toHaveTextContent('Weekly planning')
  expect(a).toHaveTextContent('Always remind')
  expect(b).toHaveTextContent('Organiser')
  expect(b).toHaveTextContent('boss@example.com')
  expect(b).toHaveTextContent('Never remind')
  expect(c).toHaveTextContent('a meeting series')
  expect(c).toHaveTextContent(/Auto-mark for recording/)
  expect(c).toHaveTextContent(/only marks the meeting for recording for now/)
  expect(document.body).not.toHaveTextContent('SECRET-SERIES-KEY')
})

it('bounds a huge label and strips invisible characters', () => {
  rules(rule({ label: `Plan\u202Ening\u200B${'x'.repeat(100_000)}` }))
  renderWithProviders(<RulesList />)
  const text = screen.getByRole('listitem').textContent ?? ''
  expect(text.length).toBeLessThan(600)
  expect(text).toContain('Planning')
  expect(text).not.toMatch(/[\u202E\u200B]/)
})

it('renders a label with markup as text', () => {
  rules(rule({ label: '<img src=x onerror=alert(1)>' }))
  renderWithProviders(<RulesList />)
  expect(screen.getByText(/<img src=x/)).toBeInTheDocument()
  expect(document.querySelector('img')).toBeNull()
})

describe('Change', () => {
  it('replaces the rule through the same key with the chosen action, once', async () => {
    rules(rule())
    renderWithProviders(<RulesList />)
    fireEvent.click(screen.getByRole('button', { name: 'Change rule for Weekly planning' }))
    fireEvent.change(screen.getByRole('combobox', { name: 'New action for Weekly planning' }), {
      target: { value: 'never' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save change for Weekly planning' }))
    await waitFor(() =>
      expect(create.mutateAsync).toHaveBeenCalledWith({ scope: 'series', key: 'SECRET-SERIES-KEY', action: 'never' }),
    )
    expect(create.mutateAsync).toHaveBeenCalledTimes(1)
    expect(remove.mutateAsync).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByRole('combobox')).not.toBeInTheDocument())
  })

  it('offers auto-record only with words saying it only marks', () => {
    rules(rule())
    renderWithProviders(<RulesList />)
    fireEvent.click(screen.getByRole('button', { name: 'Change rule for Weekly planning' }))
    const option = screen.getByRole('option', { name: /Auto-mark for recording/ })
    expect(option).toHaveTextContent(/only marks, recording comes later/)
  })

  it('sends nothing when the action is unchanged, and Cancel leaves it as it was', () => {
    rules(rule())
    renderWithProviders(<RulesList />)
    fireEvent.click(screen.getByRole('button', { name: 'Change rule for Weekly planning' }))
    expect(screen.getByRole('button', { name: 'Save change for Weekly planning' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel change for Weekly planning' }))
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(create.mutateAsync).not.toHaveBeenCalled()
  })

  it('shows the core detail on failure and stays open', async () => {
    create.mutateAsync.mockRejectedValue(new CoreApiError('rule_failed', 'Could not save the rule.'))
    rules(rule())
    renderWithProviders(<RulesList />)
    fireEvent.click(screen.getByRole('button', { name: 'Change rule for Weekly planning' }))
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'never' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save change for Weekly planning' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not save the rule.')
    expect(screen.getByRole('combobox')).toBeInTheDocument()
  })

  it('cannot be submitted twice while pending', () => {
    rules(rule())
    const view = renderWithProviders(<RulesList />)
    fireEvent.click(screen.getByRole('button', { name: 'Change rule for Weekly planning' }))
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'never' } })
    vi.mocked(q.useCreateRule).mockReturnValue({ ...create, isPending: true } as never)
    view.rerender(<RulesList />)
    expect(screen.getByRole('button', { name: 'Save change for Weekly planning' })).toBeDisabled()
  })
})

describe('Remove', () => {
  it('deletes the rule by id', async () => {
    rules(rule(), rule({ id: 'r2', label: 'Other' }))
    renderWithProviders(<RulesList />)
    fireEvent.click(screen.getByRole('button', { name: 'Remove rule for Other' }))
    await waitFor(() => expect(remove.mutateAsync).toHaveBeenCalledWith('r2'))
    expect(remove.mutateAsync).toHaveBeenCalledTimes(1)
  })

  it('shows the core detail on failure', async () => {
    remove.mutateAsync.mockRejectedValue(new CoreApiError('rule_not_found', 'That rule is gone.'))
    rules(rule())
    renderWithProviders(<RulesList />)
    fireEvent.click(screen.getByRole('button', { name: 'Remove rule for Weekly planning' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('That rule is gone.')
  })

  it('is disabled while pending', () => {
    vi.mocked(q.useDeleteRule).mockReturnValue({ ...remove, isPending: true } as never)
    rules(rule())
    renderWithProviders(<RulesList />)
    expect(screen.getByRole('button', { name: 'Remove rule for Weekly planning' })).toBeDisabled()
  })
})

it('tells when the rules cannot be read', () => {
  vi.mocked(q.useRules).mockReturnValue({ data: undefined, error: new CoreApiError('x', 'Rules unavailable.') } as never)
  renderWithProviders(<RulesList />)
  expect(within(screen.getByRole('alert')).getByText('Rules unavailable.')).toBeInTheDocument()
})
