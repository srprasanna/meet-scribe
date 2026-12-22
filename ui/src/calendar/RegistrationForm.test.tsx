import { fireEvent, screen, within } from '@testing-library/react'
import { useState, type ComponentProps } from 'react'
import { beforeEach, expect, it, vi } from 'vitest'
import { renderWithProviders } from '../test-utils'
import * as q from './queries'
import RegistrationForm from './RegistrationForm'
import { google, GUID, microsoft, mutation } from './test-helpers'

vi.mock('./queries')

type FormProps = Omit<ComponentProps<typeof RegistrationForm>, 'ownOpen' | 'onOwnOpenChange' | 'focusOwn' | 'onOwnFocused'>

/** The form with an owner for whether the own-registration part is open, as `CalendarConnect` is. */
function Form(props: FormProps) {
  const [ownOpen, setOwnOpen] = useState(false)
  return (
    <RegistrationForm
      {...props}
      ownOpen={ownOpen}
      onOwnOpenChange={setOwnOpen}
      focusOwn={false}
      onOwnFocused={() => {}}
    />
  )
}

const builtinMicrosoft = { ...microsoft, builtin_registration: true }
const advanced = () => screen.getByRole('button', { name: 'Advanced: use my own app registration' })
const guide = { name: 'How to set up an app registration' }

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(q.useOpenSetupGuide).mockReturnValue(mutation() as never)
})

const type = (label: RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })

it('labels every declared field and puts the redirect hint beside the Microsoft client ID', () => {
  renderWithProviders(<Form vendor={microsoft} busy={false} error={null} onSubmit={vi.fn()} />)
  const clientId = screen.getByLabelText(/Application \(client\) ID/)
  expect(screen.getByLabelText(/Authority/)).toBeInTheDocument()
  const hint = screen.getByText(/as a Mobile and desktop redirect/)
  expect(hint).toHaveTextContent('Add http://127.0.0.1 as a Mobile and desktop redirect')
  expect(clientId).toHaveAccessibleDescription(/as a Mobile and desktop redirect/)
})

it('has no redirect hint for Google, and its client secret is a password field', () => {
  renderWithProviders(<Form vendor={google} busy={false} error={null} onSubmit={vi.fn()} />)
  expect(screen.queryByText(/Mobile and desktop redirect/)).not.toBeInTheDocument()
  const secret = screen.getByLabelText(/Client secret/)
  expect(secret).toHaveAttribute('type', 'password')
  expect(secret).toHaveValue('')
  expect(screen.getByLabelText(/Client ID/)).toHaveAttribute('type', 'text')
})

it('shows the error of a missing or invalid value and starts nothing', () => {
  const onSubmit = vi.fn()
  renderWithProviders(<Form vendor={microsoft} busy={false} error={null} onSubmit={onSubmit} />)
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
  expect(screen.getByText('Application (client) ID is required.')).toBeInTheDocument()
  expect(screen.getByLabelText(/Application \(client\) ID/)).toBeInvalid()
  type(/^Application \(client\) ID$/, 'nope')
  type(/^Authority/, 'a/b')
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
  expect(screen.getByText(/must look like 00000000/)).toBeInTheDocument()
  expect(screen.getByText(/Authority must be common/)).toBeInTheDocument()
  expect(onSubmit).not.toHaveBeenCalled()
})

it('starts the sign-in with the trimmed values, leaving out empty ones', () => {
  const onSubmit = vi.fn()
  renderWithProviders(<Form vendor={microsoft} busy={false} error={null} onSubmit={onSubmit} />)
  type(/^Application \(client\) ID$/, `  ${GUID} `)
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with Microsoft 365' }))
  expect(onSubmit).toHaveBeenCalledWith({ useOwn: true, values: { client_id: GUID } })
})

it('clears a typed secret after a successful submit, and keeps the other values', () => {
  renderWithProviders(<Form vendor={google} busy={false} error={null} onSubmit={vi.fn()} />)
  type(/^Client ID$/, 'cid')
  type(/^Client secret$/, 'hunter2')
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with Google Calendar' }))
  expect(screen.getByLabelText(/Client secret/)).toHaveValue('')
  expect(screen.getByLabelText(/^Client ID$/)).toHaveValue('cid')
})

it('keeps the secret when the input was invalid, and moves focus to the first invalid field', () => {
  renderWithProviders(<Form vendor={google} busy={false} error={null} onSubmit={vi.fn()} />)
  type(/^Client secret$/, 'hunter2')
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with Google Calendar' }))
  expect(screen.getByLabelText(/^Client ID$/)).toHaveFocus()
  expect(screen.getByLabelText(/Client secret/)).toHaveValue('hunter2')
})

it('disables the button while a sign-in starts and shows the core error', () => {
  renderWithProviders(
    <Form vendor={google} busy error="The app registration was refused." onSubmit={vi.fn()} />,
  )
  expect(screen.getByRole('button', { name: 'Sign in with Google Calendar' })).toBeDisabled()
  expect(screen.getByRole('alert')).toHaveTextContent('The app registration was refused.')
})

it('has the setup guide button', () => {
  renderWithProviders(<Form vendor={google} busy={false} error={null} onSubmit={vi.fn()} />)
  const form = screen.getByRole('form', { name: 'Google Calendar app registration' })
  expect(within(form).getByRole('button', { name: 'How to set up an app registration' })).toBeInTheDocument()
})

it('offers only Connect for a built-in registration, and asks for no value', () => {
  const onSubmit = vi.fn()
  renderWithProviders(<Form vendor={builtinMicrosoft} busy={false} error={null} onSubmit={onSubmit} />)
  expect(
    screen.getByText("Meet Scribe's own registration is used: nothing to set up. Your browser opens to sign in."),
  ).toBeInTheDocument()
  expect(screen.queryByRole('textbox', { name: /Application \(client\) ID/ })).not.toBeInTheDocument()
  expect(screen.queryByText(/has no built-in registration/)).not.toBeInTheDocument()
  expect(advanced()).toHaveAttribute('aria-expanded', 'false')
  expect(screen.getByRole('button', guide)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Connect Microsoft 365' }))
  expect(onSubmit).toHaveBeenCalledWith({ useOwn: false, values: {} })
})

it('asks for the own registration under Advanced, and never falls back to the built-in one', async () => {
  const onSubmit = vi.fn()
  renderWithProviders(<Form vendor={builtinMicrosoft} busy={false} error={null} onSubmit={onSubmit} />)
  fireEvent.click(advanced())
  const signIn = await screen.findByRole('button', { name: 'Sign in with Microsoft 365' })
  expect(advanced()).toHaveAttribute('aria-expanded', 'true')
  // One guide button, not one for each part.
  expect(screen.getAllByRole('button', guide)).toHaveLength(1)
  fireEvent.click(signIn)
  expect(screen.getByText('Application (client) ID is required.')).toBeInTheDocument()
  expect(onSubmit).not.toHaveBeenCalled()
  type(/^Application \(client\) ID$/, GUID)
  fireEvent.click(signIn)
  expect(onSubmit).toHaveBeenCalledWith({ useOwn: true, values: { client_id: GUID } })
})

it('shows the core error of a built-in sign-in, and disables Connect while one starts', () => {
  renderWithProviders(<Form vendor={builtinMicrosoft} busy error="It could not start." onSubmit={vi.fn()} />)
  expect(screen.getByRole('button', { name: 'Connect Microsoft 365' })).toBeDisabled()
  expect(screen.getByRole('alert')).toHaveTextContent('It could not start.')
})

it('says when this build has no built-in registration', () => {
  renderWithProviders(<Form vendor={microsoft} busy={false} error={null} onSubmit={vi.fn()} />)
  expect(
    screen.getByText('This build has no built-in registration for Microsoft 365. Use your own app registration.'),
  ).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Connect Microsoft 365' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Advanced/ })).not.toBeInTheDocument()
  expect(screen.getByRole('button', guide)).toBeInTheDocument()
})
