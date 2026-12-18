import { describe, expect, it } from 'vitest'
import { registrationSchema } from './registration'
import { google, GUID, microsoft } from './test-helpers'

const ok = (vendor: typeof microsoft, values: Record<string, string>) =>
  registrationSchema(vendor).safeParse(values)
const messages = (vendor: typeof microsoft, values: Record<string, string>) => {
  const result = ok(vendor, values)
  return result.success ? [] : result.error.issues.map((i) => `${String(i.path[0])}: ${i.message}`)
}

describe('registrationSchema', () => {
  it('requires the declared required fields', () => {
    expect(messages(microsoft, { client_id: '', authority: '' })).toEqual([
      'client_id: Application (client) ID is required.',
    ])
    expect(messages(google, { client_id: ' ', client_secret: '' })).toEqual([
      'client_id: Client ID is required.',
      'client_secret: Client secret is required.',
    ])
  })

  it('accepts a Microsoft client ID that is a GUID, trimmed, and an empty optional authority', () => {
    const result = ok(microsoft, { client_id: ` ${GUID} `, authority: '' })
    expect(result.success && result.data).toEqual({ client_id: GUID, authority: '' })
  })

  it('rejects a Microsoft client ID that is not a GUID', () => {
    expect(messages(microsoft, { client_id: 'not-a-guid' })).toEqual([
      'client_id: Application (client) ID must look like 00000000-0000-0000-0000-000000000000.',
    ])
  })

  it.each(['common', 'organizations', 'consumers', GUID, 'contoso.onmicrosoft.com'])(
    'accepts the authority %s',
    (authority) => {
      expect(ok(microsoft, { client_id: GUID, authority }).success).toBe(true)
    },
  )

  it.each(['contoso', 'a/b', 'evil.com/x', 'a@b.com', '..', '-x.com', 'x'.repeat(64) + '.com'])(
    'rejects the authority %s',
    (authority) => {
      expect(messages(microsoft, { client_id: GUID, authority })).toEqual([
        'authority: Authority must be common, organizations, consumers, a tenant ID or a domain name.',
      ])
    },
  )

  it('does not apply the GUID rule to Google', () => {
    expect(ok(google, { client_id: 'abc.apps.googleusercontent.com', client_secret: 's' }).success).toBe(true)
  })

  it('bounds a value to 2048 characters', () => {
    expect(ok(google, { client_id: 'a'.repeat(2048), client_secret: 's' }).success).toBe(true)
    expect(messages(google, { client_id: 'a'.repeat(2049), client_secret: 's' })).toEqual([
      'client_id: Client ID is too long.',
    ])
  })

  it.each(['a\nb', 'a\u0000b', 'a\u202eb', 'a\u200bb', 'a\u2028b'])(
    'rejects control, bidi, format and separator characters (%j)',
    (value) => {
      expect(messages(google, { client_id: value, client_secret: 's' })).toEqual([
        'client_id: Client ID has a character that is not allowed.',
      ])
    },
  )

  it('makes every value optional when the app has a registration of its own, but still checks what is given', () => {
    const builtin = { ...microsoft, builtin_registration: true }
    expect(ok(builtin, { client_id: '', authority: '' }).success).toBe(true)
    expect(ok(builtin, { client_id: 'nope' }).success).toBe(false)
  })

  it('allows at most 16 values', () => {
    const many = {
      ...google,
      registration: Array.from({ length: 17 }, (_, i) => ({
        id: `f${i}`,
        label: `F${i}`,
        secret: false,
        required: false,
      })),
    }
    const values = Object.fromEntries(many.registration.map((f) => [f.id, 'x']))
    expect(ok(many, values).success).toBe(false)
  })
})
