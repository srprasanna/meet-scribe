import { CoreApiError } from '../api/query-client'

/** Names and addresses come from a vendor and have no length limit in the API: cut them for display. */
export function boundedText(text: string, max = 200): string {
  const chars = Array.from(text)
  return chars.length <= max ? text : `${chars.slice(0, max - 1).join('')}…`
}

/** What to tell the user about a failed request: the core's own fixed text, else a generic one. */
export function messageOf(error: unknown): string {
  return error instanceof CoreApiError && error.detail ? error.detail : 'Something went wrong. Try again.'
}
