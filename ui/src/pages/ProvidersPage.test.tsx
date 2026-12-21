import { act, fireEvent, screen, within } from '@testing-library/react'
import createClient from 'openapi-fetch'
import { vi } from 'vitest'
import { CoreContext } from '../api/client'
import { createCoreClient } from '../api/core'
import type { components, paths } from '../api/schema'
import { renderWithProviders } from '../test-utils'
import ProvidersPage from './ProvidersPage'

type Vendor = components['schemas']['VendorInfo']
type Result = components['schemas']['ConnectionResult']

vi.mock('../api/core', () => ({ createCoreClient: vi.fn() }))

const mask = '••••••••wxyz'
const secret = 'sk-live-0123456789wxyz'

const blank: Vendor = {
  id: 'fake-llm',
  name: 'Fake LLM',
  capabilities: ['summaries', 'action items'],
  auth: 'fields',
  fields: [
    { id: 'api_key', label: 'API key', secret: true, required: true },
    { id: 'proxy_key', label: 'Proxy key', secret: true, required: false },
    { id: 'region', label: 'Region', secret: false, required: true },
    { id: 'project', label: 'Project', secret: false, required: false },
  ],
  registration: [],
  configured: false,
  values: {},
  masked: {},
  test: null,
}
const saved: Vendor = {
  ...blank,
  configured: true,
  values: { region: 'eu', project: 'alpha' },
  masked: { api_key: mask },
}

type Call = { method: string; path: string; body: unknown }
type Reply = { status: number; body?: unknown } | 'lost'

/** A fake core over a real client. `vendor` is what it lists; `reply` answers everything else. */
function fakeCore(vendor?: Vendor) {
  const core = {
    vendor,
    problem: null as string | null,
    calendar: [] as Vendor[],
    listFails: false,
    calls: [] as Call[],
    reply: (() => ({ status: 204 })) as (call: Call) => Reply | Promise<Reply>,
  }
  const fetch = async (request: Request) => {
    const path = new URL(request.url).pathname
    if (request.method === 'GET' && path === '/credential-store') {
      return Response.json({ usable: core.problem === null, problem: core.problem })
    }
    if (request.method === 'GET') {
      if (core.listFails) return Response.json({}, { status: 503 })
      return Response.json({
        kinds: [
          { kind: 'transcription', vendors: [] },
          { kind: 'llm', vendors: core.vendor ? [core.vendor] : [] },
          ...(core.calendar.length > 0 ? [{ kind: 'calendar', vendors: core.calendar }] : []),
        ],
      })
    }
    const text = await request.text()
    const call = { method: request.method, path, body: text ? JSON.parse(text) : undefined }
    core.calls.push(call)
    const reply = await core.reply(call)
    if (reply === 'lost') throw new TypeError('connection lost')
    return reply.status === 204
      ? new Response(null, { status: 204 })
      : Response.json(reply.body, { status: reply.status })
  }
  vi.mocked(createCoreClient).mockReturnValue(createClient<paths>({ baseUrl: 'http://127.0.0.1:1', fetch }))
  return core
}

/** The page, which `leave` takes away and `back` shows again, for the same core. */
async function show() {
  const client = createCoreClient({ baseUrl: 'http://127.0.0.1:1', token: 't' })
  const page = (shown: boolean) => <CoreContext value={client}>{shown && <ProvidersPage />}</CoreContext>
  const view = await act(async () => renderWithProviders(page(true)))
  return {
    leave: () => act(async () => view.rerender(page(false))),
    back: () => act(async () => view.rerender(page(true))),
  }
}

const vendorRegion = () => screen.findByRole('region', { name: 'Fake LLM' })
const input = (label: string) => screen.getByLabelText<HTMLInputElement>(label, { exact: false })
const type = (label: string, value: string) => fireEvent.change(input(label), { target: { value } })
const button = (name: string) => screen.getByRole('button', { name })
const click = (name: string) => act(async () => void fireEvent.click(button(name)))

/** Holds the next answer until the test gives it. */
function held(core: ReturnType<typeof fakeCore>) {
  let answer: (reply: Reply) => void = () => {}
  core.reply = () => new Promise<Reply>((resolve) => (answer = resolve))
  return (reply: Reply) => act(async () => answer(reply))
}

test('says that no providers are available, for both kinds', async () => {
  fakeCore()
  await show()
  for (const name of ['Transcription', 'Language models']) {
    const heading = await screen.findByRole('heading', { name })
    expect(heading.parentElement).toHaveTextContent('No providers available yet')
  }
})

test('shows a vendor with its capabilities and a password field for each secret', async () => {
  fakeCore(blank)
  await show()
  const vendor = await vendorRegion()
  expect(vendor).toHaveTextContent('summaries, action items')
  expect(vendor).toHaveTextContent('Not configured')
  for (const label of ['API key', 'Proxy key']) {
    expect(input(label)).toHaveAttribute('type', 'password')
    expect(input(label)).toHaveAttribute('autocomplete', 'off')
  }
  expect(input('Region')).toHaveAttribute('type', 'text')
  expect(input('API key')).toBeRequired()
  expect(input('Project')).not.toBeRequired()
  expect(screen.queryByRole('button', { name: 'Test connection' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Remove…' })).not.toBeInTheDocument()
})

test('shows a saved secret only masked, with nothing to reveal or copy it', async () => {
  fakeCore(saved)
  await show()
  const vendor = await vendorRegion()
  expect(vendor).toHaveTextContent('Configured')
  expect(vendor).toHaveTextContent(mask)
  expect(input('API key')).toHaveValue('')
  expect(within(vendor).queryByRole('button', { name: /show|reveal|copy/i })).not.toBeInTheDocument()
  expect(within(vendor).queryByRole('checkbox')).not.toBeInTheDocument()
})

test('keeps the saved values that are not secret in the form, and says what a blank secret does', async () => {
  const core = fakeCore(saved)
  await show()
  const vendor = await vendorRegion()
  expect(input('Region')).toHaveValue('eu')
  expect(input('Project')).toHaveValue('alpha')
  expect(vendor).toHaveTextContent('enter the secrets again')
  expect(vendor).toHaveTextContent('An optional secret left empty is removed')
  type('API key', secret)
  await click('Save')
  expect(core.calls).toEqual([
    {
      method: 'PUT',
      path: '/providers/fake-llm/credentials',
      body: { values: { api_key: secret, proxy_key: '', region: 'eu', project: 'alpha' } },
    },
  ])
})

test('clears the secret fields once saved, and shows what the core then says', async () => {
  const core = fakeCore(blank)
  core.reply = () => {
    core.vendor = { ...saved, values: { region: 'us' } }
    return { status: 204 }
  }
  await show()
  await vendorRegion()
  type('API key', secret)
  type('Region', 'us')
  await click('Save')
  expect(input('API key')).toHaveValue('')
  expect(input('Region')).toHaveValue('us')
  expect(screen.getByText(mask, { exact: false })).toBeInTheDocument()
  expect(screen.getByRole('status')).toHaveTextContent('Saved')
  expect(document.body.innerHTML).not.toContain(secret)
})

test('forgets what was typed when the user leaves the page', async () => {
  fakeCore(blank)
  const page = await show()
  await vendorRegion()
  type('API key', secret)
  await page.leave()
  await page.back()
  await vendorRegion()
  expect(input('API key')).toHaveValue('')
})

test('names the values that are missing', async () => {
  const core = fakeCore(blank)
  core.reply = () => ({
    status: 422,
    body: { code: 'missing-fields', detail: 'Required values are missing.', missing: ['api_key', 'region'] },
  })
  await show()
  await vendorRegion()
  await click('Save')
  expect(screen.getByRole('alert')).toHaveTextContent('Required values are missing. Fill in: API key, Region.')
})

test.each([
  [{ status: 503, body: { code: 'store-locked', detail: 'The keyring is locked.', missing: [] } }, 'keyring is locked'],
  [{ status: 500, body: 'oops' }, 'not known whether the credentials were saved'],
  ['lost' as const, 'not known whether the credentials were saved'],
])('says what happened when saving fails: %o', async (reply, message) => {
  const core = fakeCore(blank)
  core.reply = () => reply
  await show()
  await vendorRegion()
  type('API key', secret)
  await click('Save')
  expect(screen.getByRole('alert')).toHaveTextContent(message)
  expect(input('API key')).toHaveValue(secret)
  expect(button('Save')).toBeEnabled()
})

test('says why the credential store cannot be used', async () => {
  const core = fakeCore(blank)
  core.problem = 'Windows Credential Manager is unavailable.'
  await show()
  expect(await screen.findByRole('alert')).toHaveTextContent('Windows Credential Manager is unavailable.')
})

test('says when the providers cannot be loaded', async () => {
  const core = fakeCore(blank)
  core.listFails = true
  await show()
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the providers.')
})

test('says to remove and add again when a saved secret cannot be read', async () => {
  fakeCore({ ...saved, masked: { api_key: null } })
  await show()
  const vendor = await vendorRegion()
  expect(vendor).toHaveTextContent('could not be read')
  expect(vendor).toHaveTextContent('remove these credentials and add them again')
})

const results: [Result, Result, Result, Result, Result] = [
  { status: 'ok', message: 'The connection works.' },
  { status: 'rejected', message: 'The vendor rejected the credentials.' },
  { status: 'unreachable', message: 'The vendor could not be reached.' },
  { status: 'vendorError', message: 'The vendor returned an error.' },
  { status: 'unreadable', message: 'The saved credentials could not be read, so nothing was sent.' },
]

test.each(results)('shows the result of a test: $status', async (result) => {
  const core = fakeCore(saved)
  core.reply = () => ({ status: 200, body: result })
  await show()
  await vendorRegion()
  await click('Test connection')
  expect(core.calls).toEqual([{ method: 'POST', path: '/providers/fake-llm/test', body: undefined }])
  const shown = screen.getByRole(result.status === 'ok' ? 'status' : 'alert')
  expect(shown).toHaveTextContent(result.message)
  if (result.status === 'unreadable') expect(shown).toHaveTextContent('remove them and add them again')
})

test.each(results)('shows a stored result: $status', async (result) => {
  fakeCore({ ...saved, test: result })
  await show()
  expect(await vendorRegion()).toHaveTextContent(result.message)
})

test('shows the result just returned over the stored one', async () => {
  const core = fakeCore({ ...saved, test: results[0] })
  core.reply = () => ({ status: 200, body: results[2] })
  await show()
  const vendor = await vendorRegion()
  await click('Test connection')
  expect(vendor).toHaveTextContent(results[2].message)
  expect(vendor).not.toHaveTextContent(results[0].message)
})

test('runs one test at a time, also after the user has been elsewhere', async () => {
  const core = fakeCore(saved)
  const answer = held(core)
  const page = await show()
  await vendorRegion()
  await click('Test connection')
  for (const name of ['Test connection', 'Save', 'Remove…']) expect(button(name)).toBeDisabled()
  expect(screen.getByRole('status')).toHaveTextContent('Testing')
  await page.leave()
  await page.back()
  await vendorRegion()
  expect(button('Test connection')).toBeDisabled()
  await answer({ status: 200, body: results[1] })
  expect(screen.getByRole('alert')).toHaveTextContent(results[1].message)
  expect(button('Test connection')).toBeEnabled()
  expect(core.calls).toHaveLength(1)
})

test('no longer shows a test result once the credentials are replaced', async () => {
  const core = fakeCore(saved)
  core.reply = () => ({ status: 200, body: results[0] })
  await show()
  const vendor = await vendorRegion()
  await click('Test connection')
  core.reply = () => ({ status: 204 })
  type('API key', secret)
  await click('Save')
  expect(vendor).not.toHaveTextContent(results[0].message)
})

test('asks before removing, and can be told not to', async () => {
  const core = fakeCore(saved)
  await show()
  await vendorRegion()
  await click('Remove…')
  expect(screen.getByRole('alertdialog')).toHaveTextContent('Fake LLM')
  expect(button('Cancel')).toHaveFocus()
  await click('Cancel')
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(core.calls).toEqual([])
})

test('removes the credentials and empties the form', async () => {
  const core = fakeCore(saved)
  core.reply = () => {
    core.vendor = blank
    return { status: 204 }
  }
  await show()
  const vendor = await vendorRegion()
  type('Region', 'ap')
  await click('Remove…')
  await click('Remove credentials')
  expect(core.calls).toEqual([{ method: 'DELETE', path: '/providers/fake-llm/credentials', body: undefined }])
  expect(vendor).toHaveTextContent('Not configured')
  expect(vendor).not.toHaveTextContent(mask)
  expect(input('Region')).toHaveValue('')
  expect(screen.getByRole('status')).toHaveTextContent('Removed')
})

test('keeps showing a vendor that could not be removed', async () => {
  const core = fakeCore(saved)
  core.reply = () => ({ status: 503, body: { code: 'store-locked', detail: 'The keyring is locked.', missing: [] } })
  await show()
  const vendor = await vendorRegion()
  await click('Remove…')
  await click('Remove credentials')
  expect(screen.getByRole('alert')).toHaveTextContent('The keyring is locked.')
  expect(vendor).toHaveTextContent(mask)
  expect(button('Remove…')).toBeEnabled()
})

test('offers no key fields or Save for a vendor that signs in, and says where its accounts are', async () => {
  const core = fakeCore(blank)
  core.calendar = [
    {
      ...blank,
      id: 'microsoft',
      name: 'Microsoft 365',
      auth: 'sign_in',
      fields: [],
      registration: [{ id: 'client_id', label: 'Application (client) ID', secret: false, required: true }],
    },
  ]
  await show()
  await vendorRegion()
  const section = (await screen.findByRole('heading', { name: 'Calendars' })).parentElement as HTMLElement
  expect(section).toHaveTextContent('connected under Settings › Calendars')
  expect(within(section).queryByRole('region', { name: 'Microsoft 365' })).not.toBeInTheDocument()
  expect(within(section).queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
  expect(within(section).queryByText('Not configured')).not.toBeInTheDocument()
  // The key vendor of another kind is unchanged.
  expect(button('Save')).toBeInTheDocument()
})
