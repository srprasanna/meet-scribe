import { act, fireEvent, screen, within } from '@testing-library/react'
import { vi } from 'vitest'
import { CoreContext, type CoreClient } from '../api/client'
import { createCoreClient } from '../api/core'
import type { components } from '../api/schema'
import { autostart, pickOpen, pickSave, reloadApp } from '../api/shell'
import { DataActionsProvider } from '../DataActions'
import { fakeShell } from '../test-shell'
import { renderWithProviders } from '../test-utils'
import Confirmation from '../Confirmation'
import DataPage from './DataPage'

type DataInfo = components['schemas']['DataInfo']
type DeleteResult = components['schemas']['DeleteResult']

vi.mock('../api/core', () => ({ createCoreClient: vi.fn() }))
vi.mock('../api/shell')

const folder = '/home/u/.local/share/meet-scribe'
const chosen = '/home/u/Documents/backup.zip'

beforeEach(() => {
  vi.resetAllMocks()
  fakeShell()
  vi.mocked(pickSave).mockResolvedValue(chosen)
  vi.mocked(pickOpen).mockResolvedValue(chosen)
  vi.mocked(autostart.disable).mockResolvedValue()
})

function show(get: () => Promise<unknown>, post: (path: string) => Promise<unknown> = vi.fn(), manage = true) {
  const POST = vi.fn(post)
  vi.mocked(createCoreClient).mockReturnValue({ GET: vi.fn(get), POST } as unknown as CoreClient)
  const client = createCoreClient({ baseUrl: 'http://127.0.0.1:1', token: 't' })
  renderWithProviders(
    <DataActionsProvider>
      <CoreContext value={client}>
        <DataPage manage={manage} />
      </CoreContext>
    </DataActionsProvider>,
  )
  return POST
}

const answering = (data: DataInfo) => async () => ({ data, error: undefined })
const ok = answering({ state: 'ok', problem: null, folder })
const returning = (data: unknown) => async () => ({ data, error: undefined })
const refusing = (detail: string) => async () => ({
  data: undefined,
  error: { code: 'delete-refused', detail, missing: [] },
})

const button = (name: string) => screen.getByRole('button', { name })
const click = (name: string) => act(async () => void fireEvent.click(button(name)))
const ready = () => screen.findByRole('button', { name: 'Delete all data…' })

const backUp = 'Back up…'
const restore = 'Restore a backup…'
const deleteAll = 'Delete all data…'

test('shows where the data is kept', async () => {
  show(ok)
  expect(await screen.findByText(folder)).toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test.each(['unwritable', 'newer', 'damaged', 'upgradeFailed'] as const)(
  'raises an alert with the problem and the folder when %s',
  async (state) => {
    show(answering({ state, problem: 'What went wrong.', folder }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(folder)
    expect(alert).toHaveTextContent('What went wrong.')
  },
)

test('says to update the app for newer data', async () => {
  show(answering({ state: 'newer', problem: 'What went wrong.', folder }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Update Meet Scribe')
})

test('names no folder when there is none', async () => {
  show(answering({ state: 'unwritable', problem: 'No data folder.', folder: null }))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('No data folder.')
  expect(alert).not.toHaveTextContent('Data folder:')
})

test.each([
  ['an error response', async () => ({ data: undefined, error: { detail: 'raw' } })],
  ['no response', async () => Promise.reject(new Error('raw'))],
])('says so when the data state cannot be read: %s', async (_, get) => {
  show(get)
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('Could not find out the state of your data')
  expect(alert).not.toHaveTextContent('raw')
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})

test('offers to back up, restore and delete', async () => {
  show(ok)
  await ready()
  expect(button(backUp)).toBeEnabled()
  expect(button(restore)).toBeEnabled()
})

test('offers nothing where the data is only shown', async () => {
  show(ok, vi.fn(), false)
  await screen.findByText(folder)
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})

test.each(['unwritable', 'newer', 'damaged', 'upgradeFailed'] as const)(
  'offers restore and delete, but no backup, when %s',
  async (state) => {
    show(answering({ state, problem: 'What went wrong.', folder }), vi.fn(), false)
    await ready()
    expect(button(restore)).toBeEnabled()
    expect(screen.queryByRole('button', { name: backUp })).not.toBeInTheDocument()
  },
)

test('saves a backup where the user chooses', async () => {
  const post = show(ok, returning({ ok: true, error: null, missing: [] }))
  await ready()
  await click(backUp)
  expect(pickSave).toHaveBeenCalledWith(expect.stringMatching(/^meet-scribe-backup-\d{4}-\d\d-\d\d\.zip$/))
  expect(post).toHaveBeenCalledWith('/data/backup', { body: { destination: chosen } })
  expect(await screen.findByText('Your backup was saved.')).toBeInTheDocument()
})

test.each([
  ['backup', backUp, pickSave],
  ['restore', restore, pickOpen],
])('does nothing when choosing a %s file is cancelled', async (_, name, picker) => {
  vi.mocked(picker).mockResolvedValue(null)
  const post = show(ok)
  await ready()
  await click(name)
  expect(post).not.toHaveBeenCalled()
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(button(name)).toBeEnabled()
})

test('says so when the file chooser cannot be opened', async () => {
  vi.mocked(pickSave).mockRejectedValue(new Error('raw'))
  const post = show(ok)
  await ready()
  await click(backUp)
  expect(screen.getByRole('alert')).toHaveTextContent('Could not open the file chooser.')
  expect(post).not.toHaveBeenCalled()
  expect(button(backUp)).toBeEnabled()
})

test('names the files that a failed backup is missing', async () => {
  show(ok, returning({ ok: false, error: 'Some files are missing.', missing: ['standup.flac', 'review.flac'] }))
  await ready()
  await click(backUp)
  const alert = screen.getByRole('alert')
  expect(alert).toHaveTextContent('Some files are missing.')
  expect(within(alert).getByText('standup.flac')).toBeInTheDocument()
  expect(within(alert).getByText('review.flac')).toBeInTheDocument()
  await click('Dismiss')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('asks before restoring, saying that the current data is replaced', async () => {
  const post = show(ok, returning({ ok: true, error: null }))
  await ready()
  await click(restore)
  const dialog = screen.getByRole('alertdialog')
  expect(dialog).toHaveTextContent('replaces your current data')
  expect(dialog).toHaveTextContent(chosen)
  expect(post).not.toHaveBeenCalled()
  // Nothing else can be started while the question is open.
  expect(button(backUp)).toBeDisabled()
  expect(button(deleteAll)).toBeDisabled()
  await click('Replace my data')
  expect(post).toHaveBeenCalledWith('/data/restore', { body: { source: chosen } })
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(await screen.findByText('Your backup was restored.')).toBeInTheDocument()
})

test.each([restore, deleteAll])('cancelling "%s" changes nothing', async (name) => {
  const post = show(ok)
  await ready()
  await click(name)
  await click('Cancel')
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(post).not.toHaveBeenCalled()
  expect(autostart.disable).not.toHaveBeenCalled()
  expect(button(name)).toBeEnabled()
})

test('closes a question on Escape, changing nothing', async () => {
  const post = show(ok)
  await ready()
  await click(deleteAll)
  await act(async () => void fireEvent.keyDown(button('Cancel'), { key: 'Escape' }))
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(post).not.toHaveBeenCalled()
})

test.each([
  'A backup cannot be restored over data written by a newer version of the app.',
  'A backup cannot be restored while a recording is in progress.',
  'This file is not a complete, readable backup.',
])('shows why a restore was refused: %s', async (error) => {
  show(ok, returning({ ok: false, error }))
  await ready()
  await click(restore)
  await click('Replace my data')
  expect(screen.getByRole('alert')).toHaveTextContent(error)
})

test.each([
  ['backup', backUp, undefined],
  ['restore', restore, 'Replace my data'],
])('shows the core’s message when a %s cannot run', async (_, name, confirm) => {
  show(ok, refusing('Files cannot be used because there is no data folder.'))
  await ready()
  await click(name)
  if (confirm) await click(confirm)
  expect(screen.getByRole('alert')).toHaveTextContent('there is no data folder')
})

test.each([
  ['backup', backUp, undefined, 'whether the backup was saved'],
  ['restore', restore, 'Replace my data', 'whether the backup was restored'],
])('says that the outcome of a %s is unknown when no answer comes', async (_, name, confirm, text) => {
  show(ok, () => Promise.reject(new Error('raw')))
  await ready()
  await click(name)
  if (confirm) await click(confirm)
  expect(screen.getByRole('alert')).toHaveTextContent(text)
  expect(screen.getByRole('alert')).not.toHaveTextContent('raw')
})

const deleted = (result: Partial<DeleteResult>) =>
  returning({ ok: true, remaining: [], credentials_remain: false, credentials_problem: null, ...result })

async function confirmDelete(post: () => Promise<unknown>) {
  const sent = show(ok, post)
  await ready()
  await click(deleteAll)
  await click('Delete everything')
  return sent
}

test('asks before deleting', async () => {
  const post = show(ok)
  await ready()
  await click(deleteAll)
  const dialog = screen.getByRole('alertdialog')
  expect(dialog).toHaveTextContent('cannot be undone')
  expect(dialog).toHaveTextContent('Backups you saved outside the data folder are not touched')
  expect(button('Cancel')).toHaveFocus()
  expect(post).not.toHaveBeenCalled()
})

test('turns off start at login and reloads after deleting everything', async () => {
  const post = await confirmDelete(deleted({}))
  expect(post).toHaveBeenCalledWith('/data/delete', { body: { confirm: true } })
  expect(autostart.disable).toHaveBeenCalled()
  expect(reloadApp).toHaveBeenCalled()
})

test('reloads when there was no start at login to turn off', async () => {
  // The plugin can refuse to remove an entry that is not there.
  vi.mocked(autostart.disable).mockRejectedValue(new Error('not found'))
  await confirmDelete(deleted({}))
  expect(reloadApp).toHaveBeenCalled()
})

test('lists what could not be deleted, and does not reload', async () => {
  await confirmDelete(
    deleted({
      ok: false,
      remaining: ['files/standup.flac', 'logs/core.log'],
      credentials_remain: true,
      credentials_problem: 'The keyring is locked.',
    }),
  )
  const alert = screen.getByRole('alert')
  expect(alert).toHaveTextContent('Not everything was deleted')
  expect(within(alert).getByText('files/standup.flac')).toBeInTheDocument()
  expect(within(alert).getByText('logs/core.log')).toBeInTheDocument()
  expect(alert).toHaveTextContent('credentials remain')
  expect(alert).toHaveTextContent('The keyring is locked.')
  expect(autostart.disable).toHaveBeenCalled()
  expect(reloadApp).not.toHaveBeenCalled()
})

test('says when the data folder could not be searched', async () => {
  await confirmDelete(deleted({ ok: false, remaining: ['.'] }))
  expect(screen.getByRole('alert')).toHaveTextContent('could not be searched')
})

test.each([
  ['it stays on', true],
  ['it cannot be read', undefined],
])('reports that start at login was not turned off: %s', async (_, enabled) => {
  vi.mocked(autostart.disable).mockRejectedValue(new Error('raw'))
  if (enabled === undefined) vi.mocked(autostart.isEnabled).mockRejectedValue(new Error('raw'))
  else vi.mocked(autostart.isEnabled).mockResolvedValue(enabled)
  await confirmDelete(deleted({}))
  expect(screen.getByRole('alert')).toHaveTextContent('Start at login could not be turned off')
  expect(reloadApp).not.toHaveBeenCalled()
})

test('changes nothing when the core refuses to delete', async () => {
  await confirmDelete(refusing('Data cannot be deleted while a recording is in progress.'))
  expect(screen.getByRole('alert')).toHaveTextContent('recording is in progress')
  expect(autostart.disable).not.toHaveBeenCalled()
  expect(reloadApp).not.toHaveBeenCalled()
})

test.each([
  ['no answer', () => Promise.reject(new Error('raw'))],
  ['an answer that is not the core’s own', async () => ({ data: undefined, error: 'raw' })],
])('still turns off start at login when the outcome is unknown: %s', async (_, post) => {
  await confirmDelete(post)
  expect(screen.getByRole('alert')).toHaveTextContent('not known what was deleted')
  expect(screen.getByRole('alert')).not.toHaveTextContent('raw')
  expect(autostart.disable).toHaveBeenCalled()
  expect(reloadApp).not.toHaveBeenCalled()
})

test('shows progress and allows nothing else until the answer comes, however long', async () => {
  let answer: (value: unknown) => void = () => {}
  const post = show(ok, () => new Promise((resolve) => (answer = resolve)))
  await ready()
  await click(backUp)
  expect(screen.getByRole('status')).toHaveTextContent('Saving a backup')
  expect(screen.getByRole('progressbar')).toBeInTheDocument()
  expect(screen.getByRole('progressbar', { name: 'Saving a backup…' })).toBeInTheDocument()
  for (const name of [backUp, restore, deleteAll]) expect(button(name)).toBeDisabled()
  vi.useFakeTimers()
  await act(() => vi.advanceTimersByTimeAsync(60 * 60 * 1000))
  vi.useRealTimers()
  expect(screen.getByRole('status')).toHaveTextContent('Saving a backup')
  await act(async () => answer({ data: { ok: true, error: null, missing: [] } }))
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  for (const name of [backUp, restore, deleteAll]) expect(button(name)).toBeEnabled()
  expect(post).toHaveBeenCalledTimes(1)
})

test('an action that throws ends as a failure and frees the buttons for another try', async () => {
  const post = show(ok, () => {
    throw new Error('raw')
  })
  await ready()
  await click(backUp)
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be completed')
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  for (const name of [backUp, restore, deleteAll]) expect(button(name)).toBeEnabled()
  await click('Dismiss')
  await click(backUp)
  expect(post).toHaveBeenCalledTimes(2)
})

test('confirmation opens with focus on Cancel', async () => {
  show(ok)
  await ready()
  await click(deleteAll)
  expect(screen.getByRole('alertdialog')).toBeInTheDocument()
  expect(button('Cancel')).toHaveFocus()
})

test('Escape closes the confirmation without confirming', async () => {
  const post = show(ok)
  await ready()
  await click(deleteAll)
  await act(async () => void fireEvent.keyDown(button('Cancel'), { key: 'Escape' }))
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(post).not.toHaveBeenCalled()
  expect(autostart.disable).not.toHaveBeenCalled()
})

test('Confirm is disabled while disabled', () => {
  const onConfirm = vi.fn()
  renderWithProviders(
    <Confirmation title="Sure?" action="Do it" disabled onConfirm={onConfirm} onCancel={vi.fn()}>
      <p>Really.</p>
    </Confirmation>,
  )
  expect(button('Do it')).toBeDisabled()
  fireEvent.click(button('Do it'))
  expect(onConfirm).not.toHaveBeenCalled()
})
