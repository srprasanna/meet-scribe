import { CoreApiError } from '../api/query-client'

// Control (Cc) and format (Cf) characters, which include bidi overrides, zero-width and BEL, and
// surrogates with no partner (Cs, which in unicode mode only matches unpaired ones): the set the core rejects in its own text.
const INVISIBLE = /[\p{Cc}\p{Cf}\p{Cs}]/gu
// Tab and line breaks only separate words; they become one space, so lines do not run together.
const BREAKS = /[\t\n\r]+/g

/**
 * Names and addresses come from a vendor and have no length limit in the API: shown as plain text,
 * without control or invisible characters, and cut to `max` code points.
 */
export function boundedText(text: string, max = 200): string {
  const plain = text.replace(BREAKS, ' ').replace(INVISIBLE, '')
  const chars = Array.from(plain)
  return chars.length <= max ? plain : `${chars.slice(0, max - 1).join('')}…`
}

/** What to tell the user about a failed request: the core's own fixed text, else a generic one. */
export function messageOf(error: unknown): string {
  return error instanceof CoreApiError && error.detail ? error.detail : 'Something went wrong. Try again.'
}
