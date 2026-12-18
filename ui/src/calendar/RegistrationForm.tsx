import { Button, Code, HStack, Input, Stack, Text } from '@chakra-ui/react'
import { useRef, useState, type FormEvent } from 'react'
import { Field } from '@/components/ui/field'
import { Banner } from '../components/Banner'
import type { components } from '../api/schema'
import { registrationSchema } from './registration'
import SetupGuideButton from './SetupGuideButton'

type Vendor = components['schemas']['CalendarVendorInfo']

type Props = {
  vendor: Vendor
  busy: boolean
  /** The core's text for a sign-in that could not start. */
  error: string | null
  onSubmit: (values: Record<string, string>) => void
}

/**
 * The app registration values for one vendor, from the fields it declares. Nothing is pre-filled:
 * a secret is typed here and never shown again. Invalid input starts nothing.
 */
export default function RegistrationForm({ vendor, busy, error, onSubmit }: Props) {
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [problems, setProblems] = useState<Record<string, string>>({})
  const inputs = useRef<Record<string, HTMLInputElement | null>>({})

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const typed = Object.fromEntries(vendor.registration.map((f) => [f.id, draft[f.id] ?? '']))
    const result = registrationSchema(vendor).safeParse(typed)
    if (!result.success) {
      const found: Record<string, string> = {}
      for (const issue of result.error.issues) {
        const key = String(issue.path[0] ?? '')
        found[key] ??= issue.message
      }
      setProblems(found)
      // To the first field with a problem, in the order the vendor declares them.
      const first = vendor.registration.find((f) => found[f.id] !== undefined)
      if (first) inputs.current[first.id]?.focus()
      return
    }
    setProblems({})
    onSubmit(Object.fromEntries(Object.entries(result.data).filter(([, value]) => value !== '')))
    // A secret is typed once: it does not stay in the form after it has been sent.
    setDraft(Object.fromEntries(Object.entries(draft).filter(([id]) => !vendor.registration.some((f) => f.id === id && f.secret))))
  }

  return (
    <Stack asChild gap="3">
      <form noValidate aria-label={`${vendor.name} app registration`} onSubmit={submit}>
        <Text>
          Sign in with your own app registration. {vendor.builtin_registration && 'The values below are optional. '}
          Your browser opens to sign in.
        </Text>
        {vendor.registration.map((field) => {
          const required = field.required && !vendor.builtin_registration
          return (
            <Field
              key={field.id}
              label={required ? field.label : `${field.label} (optional)`}
              invalid={problems[field.id] !== undefined}
              errorText={problems[field.id]}
              helperText={
                vendor.id === 'microsoft' && field.id === 'client_id' ? (
                  <>
                    Add <Code>http://127.0.0.1</Code> as a Mobile and desktop redirect
                  </>
                ) : undefined
              }
            >
              <Input
                ref={(element) => {
                  inputs.current[field.id] = element
                }}
                type={field.secret ? 'password' : 'text'}
                autoComplete="off"
                spellCheck={false}
                disabled={busy}
                value={draft[field.id] ?? ''}
                onChange={(event) => setDraft({ ...draft, [field.id]: event.target.value })}
              />
            </Field>
          )
        })}
        {error && (
          <Banner role="alert" status="error">
            {error}
          </Banner>
        )}
        <HStack gap="3" alignItems="flex-start" flexWrap="wrap">
          <Button type="submit" colorPalette="blue" disabled={busy}>
            Sign in with {vendor.name}
          </Button>
          <SetupGuideButton />
        </HStack>
      </form>
    </Stack>
  )
}
