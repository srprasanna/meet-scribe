/**
 * Saving, removing and testing a vendor's credentials. One at a time for each vendor, and held
 * outside the page: a test takes up to 30 seconds, and leaving the page must not allow another.
 */
import { coreError, type CoreClient } from './api/client'
import type { components } from './api/schema'

export type Operation = 'save' | 'remove' | 'test'
export type Outcome = {
  operation: Operation
  /** Of a test that the core answered. */
  result?: components['schemas']['ConnectionResult']
  /** Why the core did not do what was asked, or that it is not known whether it did. */
  error?: string
  /** The ids of required values that were not given. */
  missing?: string[]
}
export type Running = { operation: Operation; done: Promise<Outcome> }

const running = new WeakMap<CoreClient, Map<string, Running>>()

export const operationOn = (core: CoreClient, vendor: string) => running.get(core)?.get(vendor)

/** Returns the operation already under way for the vendor, if there is one. */
function start(core: CoreClient, vendor: string, operation: Operation, work: () => Promise<Outcome>): Running {
  const vendors = running.get(core) ?? new Map<string, Running>()
  running.set(core, vendors)
  const current = vendors.get(vendor)
  if (current) return current
  const started = { operation, done: work().finally(() => vendors.delete(vendor)) }
  vendors.set(vendor, started)
  return started
}

function failure(operation: Operation, error: unknown, unknown: string): Outcome {
  const known = coreError(error)
  if (!known) return { operation, error: `There was no answer from the core, so it is not known ${unknown}.` }
  return { operation, error: known.detail, missing: known.missing }
}

const at = (vendor: string) => ({ params: { path: { vendor_id: vendor } } })

export const save = (core: CoreClient, vendor: string, values: Record<string, string>) =>
  start(core, vendor, 'save', async () => {
    const answer = await core
      .PUT('/providers/{vendor_id}/credentials', { ...at(vendor), body: { values } })
      .catch(() => undefined)
    if (answer?.response.ok) return { operation: 'save' }
    return failure('save', answer?.error, 'whether the credentials were saved')
  })

export const remove = (core: CoreClient, vendor: string) =>
  start(core, vendor, 'remove', async () => {
    const answer = await core.DELETE('/providers/{vendor_id}/credentials', at(vendor)).catch(() => undefined)
    if (answer?.response.ok) return { operation: 'remove' }
    return failure('remove', answer?.error, 'whether the credentials were removed')
  })

export const testConnection = (core: CoreClient, vendor: string) =>
  start(core, vendor, 'test', async () => {
    const answer = await core.POST('/providers/{vendor_id}/test', at(vendor)).catch(() => undefined)
    if (answer?.data) return { operation: 'test', result: answer.data }
    return failure('test', answer?.error, 'how the test went')
  })
