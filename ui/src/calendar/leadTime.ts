import { z } from 'zod'

export const LEAD_MESSAGE = 'Enter a whole number of minutes from 0 to 60.'

/**
 * The lead time as typed: digits only (so `''`, `' '`, `1e1`, `2.5`, `-1` and `2abc` are refused,
 * which plain number coercion would let through), then a whole number from 0 to 60 (`z.coerce.number()` alone accepts all of those).
 */
export const leadTimeSchema = z
  .string()
  .trim()
  .regex(/^[0-9]+$/, LEAD_MESSAGE)
  .transform(Number)
  .pipe(z.number().int(LEAD_MESSAGE).min(0, LEAD_MESSAGE).max(60, LEAD_MESSAGE))
