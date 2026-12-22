import { Button, Code, Collapsible, HStack, Input, Stack, Text } from '@chakra-ui/react'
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
  /** Whether "use my own app registration" is open, for a vendor with a built-in registration. */
  ownOpen: boolean
  onOwnOpenChange: (open: boolean) => void
  onSubmit: (choice: { useOwn: boolean; values: Record<string, string> }) => void
}

/**
 * How to connect an account of one vendor. With a built-in registration, one button connects and
 * the user's own registration is under a disclosure; without one, only the own registration is
 * offered. Its values are the fields the vendor declares. Nothing is pre-filled: a secret is typed
 * here and never shown again. Invalid input starts nothing.
 */
export default function RegistrationForm({ vendor, busy, error, ownOpen, onOwnOpenChange, onSubmit }: Props) {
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
    onSubmit({ useOwn: true, values: Object.fromEntries(Object.entries(result.data).filter(([, value]) => value !== '')) })
    // A secret is typed once: it does not stay in the form after it has been sent.
    setDraft(Object.fromEntries(Object.entries(draft).filter(([id]) => !vendor.registration.some((f) => f.id === id && f.secret))))
  }

  const failure = error && (
    <Banner role="alert" status="error">
      {error}
    </Banner>
  )

  const own = (
    <Stack asChild gap="3">
      <form noValidate aria-label={`${vendor.name} app registration`} onSubmit={submit}>
        <Text>Sign in with your own app registration. Your browser opens to sign in.</Text>
        {vendor.registration.map((field) => (
          <Field
            key={field.id}
            label={field.required ? field.label : `${field.label} (optional)`}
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
        ))}
        {failure}
        <HStack gap="3" alignItems="flex-start" flexWrap="wrap">
          <Button type="submit" colorPalette="blue" disabled={busy}>
            Sign in with {vendor.name}
          </Button>
          {!vendor.builtin_registration && <SetupGuideButton />}
        </HStack>
      </form>
    </Stack>
  )

  if (!vendor.builtin_registration) {
    return (
      <Stack gap="3">
        <Text>This build has no built-in registration for {vendor.name}. Use your own app registration.</Text>
        {own}
      </Stack>
    )
  }

  return (
    <Stack gap="3">
      <Text>Meet Scribe's own registration is used: nothing to set up. Your browser opens to sign in.</Text>
      {/* While the own form is open, an error is shown there, beside its button. */}
      {!ownOpen && failure}
      <HStack gap="3" alignItems="flex-start" flexWrap="wrap">
        <Button
          type="button"
          colorPalette="blue"
          disabled={busy}
          onClick={() => onSubmit({ useOwn: false, values: {} })}
        >
          Connect {vendor.name}
        </Button>
        <SetupGuideButton />
      </HStack>
      <Collapsible.Root lazyMount unmountOnExit open={ownOpen} onOpenChange={(details) => onOwnOpenChange(details.open)}>
        <Collapsible.Trigger asChild>
          <Button type="button" variant="ghost" size="sm">
            Advanced: use my own app registration
          </Button>
        </Collapsible.Trigger>
        <Collapsible.Content>
          <Stack pt="3">{own}</Stack>
        </Collapsible.Content>
      </Collapsible.Root>
    </Stack>
  )
}
