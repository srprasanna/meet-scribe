import { act, fireEvent, screen } from '@testing-library/react'
import { StrictMode } from 'react'
import { vi } from 'vitest'
import StartAtLogin from './StartAtLogin'
import { autostart } from './api/shell'
import { renderWithProviders } from './test-utils'

vi.mock('./api/shell')

/** A fake login entry, standing for what the OS will do. */
function fakeEntry(initial = false) {
  const entry = { on: initial }
  vi.mocked(autostart.isEnabled).mockImplementation(async () => entry.on)
  vi.mocked(autostart.enable).mockImplementation(async () => void (entry.on = true))
  vi.mocked(autostart.disable).mockImplementation(async () => void (entry.on = false))
  return entry
}

beforeEach(() => vi.resetAllMocks())

const toggle = () => screen.findByRole('checkbox', { name: 'Start Meet Scribe when you sign in' })
const refocus = () => act(async () => void window.dispatchEvent(new Event('focus')))

test.each([false, true])('shows the state of the OS: %s, changing nothing', async (on) => {
  fakeEntry(on)
  await act(async () =>
    renderWithProviders(
      <StrictMode>
        <StartAtLogin />
      </StrictMode>,
    ),
  )
  expect(await toggle()).toHaveProperty('checked', on)
  expect(autostart.enable).not.toHaveBeenCalled()
  expect(autostart.disable).not.toHaveBeenCalled()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('turns it on and off, reporting success', async () => {
  const entry = fakeEntry()
  const onResult = vi.fn()
  renderWithProviders(<StartAtLogin onResult={onResult} />)
  const box = await toggle()
  await act(async () => fireEvent.click(box))
  expect(entry.on).toBe(true)
  expect(box).toBeChecked()
  await act(async () => fireEvent.click(box))
  expect(entry.on).toBe(false)
  expect(box).not.toBeChecked()
  expect(onResult.mock.calls).toEqual([[true], [true]])
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test.each([
  ['enable', false, 'on'],
  ['disable', true, 'off'],
] as const)('says so and keeps the previous value when %s is refused', async (call, before, word) => {
  fakeEntry(before)
  vi.mocked(autostart[call]).mockRejectedValue('os error 5')
  const onResult = vi.fn()
  renderWithProviders(<StartAtLogin onResult={onResult} />)
  const box = await toggle()
  await act(async () => fireEvent.click(box))
  const alert = screen.getByRole('alert')
  expect(alert).toHaveTextContent(`Could not turn start at login ${word}.`)
  expect(alert).not.toHaveTextContent('os error')
  expect(box).toHaveProperty('checked', before)
  expect(onResult.mock.calls).toEqual([[false]])
})

test('treats a change the OS did not take as a failure', async () => {
  fakeEntry()
  vi.mocked(autostart.enable).mockResolvedValue()
  const onResult = vi.fn()
  renderWithProviders(<StartAtLogin onResult={onResult} />)
  const box = await toggle()
  await act(async () => fireEvent.click(box))
  expect(screen.getByRole('alert')).toHaveTextContent('Could not turn start at login on.')
  expect(box).not.toBeChecked()
  expect(onResult.mock.calls).toEqual([[false]])
})

test('offers no toggle when the state cannot be read, until it can', async () => {
  fakeEntry(true)
  vi.mocked(autostart.isEnabled).mockRejectedValueOnce('os error 5')
  renderWithProviders(<StartAtLogin />)
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('Could not check whether Meet Scribe starts when you sign in.')
  expect(alert).not.toHaveTextContent('os error')
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  await refocus()
  expect(await toggle()).toBeChecked()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

test('claims no state when it cannot be confirmed after a change', async () => {
  fakeEntry()
  const onResult = vi.fn()
  renderWithProviders(<StartAtLogin onResult={onResult} />)
  const box = await toggle()
  vi.mocked(autostart.isEnabled).mockRejectedValue('os error 5')
  await act(async () => fireEvent.click(box))
  expect(screen.getByRole('alert')).toHaveTextContent('Could not turn start at login on.')
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  expect(onResult.mock.calls).toEqual([[false]])
})

test('reads the state again when the window regains focus', async () => {
  const entry = fakeEntry(true)
  renderWithProviders(<StartAtLogin />)
  const box = await toggle()
  entry.on = false // turned off with the OS's own tools
  await refocus()
  expect(box).not.toBeChecked()
})

test('cannot be changed again, or re-read, while a change is under way', async () => {
  fakeEntry()
  let finish = () => {}
  vi.mocked(autostart.enable).mockReturnValue(new Promise<void>((resolve) => (finish = resolve)))
  renderWithProviders(<StartAtLogin />)
  const box = await toggle()
  await act(async () => fireEvent.click(box))
  expect(box).toBeDisabled()
  const reads = vi.mocked(autostart.isEnabled).mock.calls.length
  await refocus()
  expect(autostart.isEnabled).toHaveBeenCalledTimes(reads)
  await act(async () => finish())
  expect(box).toBeEnabled()
})

test('ignores an answer that is older than the one shown', async () => {
  fakeEntry()
  renderWithProviders(<StartAtLogin />)
  const box = await toggle()
  let answer: (on: boolean) => void = () => {}
  vi.mocked(autostart.isEnabled).mockReturnValueOnce(new Promise<boolean>((resolve) => (answer = resolve)))
  await refocus()
  await refocus()
  await act(async () => answer(true))
  expect(box).not.toBeChecked()
})

test('stops listening for focus when it goes away', async () => {
  fakeEntry()
  const view = renderWithProviders(<StartAtLogin />)
  await toggle()
  view.unmount()
  vi.mocked(autostart.isEnabled).mockClear()
  await refocus()
  expect(autostart.isEnabled).not.toHaveBeenCalled()
})
