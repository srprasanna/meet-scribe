import { z } from 'zod'

/** An app path the shell asks for: short, absolute, not scheme-relative. The query may only be `install=1`. */
const target = z
  .string()
  .max(200)
  .refine((s) => s.startsWith('/') && !s.startsWith('//'))

export type NavigateTarget = { page: string; install: boolean }

/** What the shell asked for, or null if it is not a target this window follows. */
export function parseNavigateTarget(raw: unknown): NavigateTarget | null {
  const parsed = target.safeParse(raw)
  if (!parsed.success) return null
  const [page = '', query, ...rest] = parsed.data.split('?')
  if (rest.length > 0 || page === '') return null
  if (query === undefined) return { page, install: false }
  return query === 'install=1' ? { page, install: true } : null
}
