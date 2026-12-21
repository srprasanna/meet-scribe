import { z } from 'zod'
import type { components } from '../api/schema'

type Vendor = components['schemas']['CalendarVendorInfo']

/** The server's limits on a registration value (`checked_registration_values`). */
const MAX_VALUE = 2048
const MAX_VALUES = 16
/** Control, format (bidi, zero-width), private-use, unassigned, surrogate and separator characters: refused, as the core refuses them. */
const HIDDEN = /[\p{C}\p{Zl}\p{Zp}]/u
const GUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const LABEL = '[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
const DOMAIN = new RegExp(`^(?=.{1,253}$)${LABEL}(?:\\.${LABEL})+$`)

const isAuthority = (value: string) =>
  ['common', 'organizations', 'consumers'].includes(value) || GUID.test(value) || DOMAIN.test(value)

/**
 * The checks for a vendor's app registration values, built from the fields it declares. Values
 * are trimmed. Declared-required fields must not be empty (unless the app has a registration of
 * its own, then every value is optional but is still checked when given). Microsoft's client ID
 * must be a GUID and its authority `common`, `organizations`, `consumers`, a tenant GUID or a domain.
 */
export function registrationSchema(vendor: Vendor): z.ZodType<Record<string, string>> {
  const shape: Record<string, z.ZodType<string>> = {}
  for (const field of vendor.registration) {
    shape[field.id] = z
      .string()
      .trim()
      .superRefine((value, ctx) => {
        const issue = (message: string) => ctx.addIssue({ code: 'custom', message })
        if (value === '') {
          if (field.required && !vendor.builtin_registration) issue(`${field.label} is required.`)
          return
        }
        if (Array.from(value).length > MAX_VALUE) return issue(`${field.label} is too long.`)
        if (HIDDEN.test(value)) return issue(`${field.label} has a character that is not allowed.`)
        if (vendor.id === 'microsoft' && field.id === 'client_id' && !GUID.test(value)) {
          return issue(`${field.label} must look like 00000000-0000-0000-0000-000000000000.`)
        }
        if (vendor.id === 'microsoft' && field.id === 'authority' && !isAuthority(value)) {
          issue('Authority must be common, organizations, consumers, a tenant ID or a domain name.')
        }
      })
      .prefault('')
  }
  return z.object(shape).refine((values) => Object.values(values).filter(Boolean).length <= MAX_VALUES, {
    message: `At most ${MAX_VALUES} values.`,
  })
}
