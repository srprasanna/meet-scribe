import { Box, Button, Code, Heading, HStack, Input, Stack, Text } from '@chakra-ui/react'
import { useEffect, useId, useState, type FormEvent } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'
import { Alert } from '../components/ui/alert'
import { Field as LabelledField } from '../components/ui/field'
import Confirmation from '../Confirmation'
import { operationOn, remove, save, testConnection, type Outcome, type Running } from '../provider-operations'

type Vendor = components['schemas']['VendorInfo']
type FieldInfo = components['schemas']['FieldInfo']

const underway = { save: 'Saving…', remove: 'Removing…', test: 'Testing the connection…' }
const finished = { save: 'Saved.', remove: 'Removed.', test: '' }

/** One vendor's credentials. What is typed lasts no longer than the page. */
export default function VendorSettings({ vendor, onChanged }: { vendor: Vendor; onChanged: () => void }) {
  const core = useCore()
  const heading = useId()
  // Only the fields that have been typed in; the others show what is saved.
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [running, setRunning] = useState<Running | undefined>(() => operationOn(core, vendor.id))
  const [outcome, setOutcome] = useState<Outcome>()
  const [asking, setAsking] = useState(false)

  useEffect(() => {
    if (!running) return
    let gone = false
    void running.done.then((done) => {
      if (gone) return
      setRunning(undefined)
      setOutcome(done)
      if (done.operation === 'test') return
      if (!done.error) setDraft({})
      onChanged()
    })
    return () => {
      gone = true
    }
  }, [running, onChanged])

  const begin = (started: Running) => {
    setOutcome(undefined)
    setRunning(started)
  }
  const value = (field: FieldInfo) => draft[field.id] ?? (field.secret ? '' : (vendor.values[field.id] ?? ''))
  const submit = (event: FormEvent) => {
    event.preventDefault()
    begin(save(core, vendor.id, Object.fromEntries(vendor.fields.map((field) => [field.id, value(field)]))))
  }

  const busy = running !== undefined
  const stored = vendor.configured || Object.keys(vendor.values).length > 0 || Object.keys(vendor.masked).length > 0
  const result = busy ? undefined : outcome ? outcome.result : vendor.test
  const missing = vendor.fields.filter((field) => outcome?.missing?.includes(field.id)).map((field) => field.label)

  return (
    <Stack as="section" aria-labelledby={heading} gap="3" borderWidth="1px" borderColor="border" borderRadius="md" p="4">
      <Heading as="h5" id={heading} size="sm">
        {vendor.name}
      </Heading>
      {vendor.capabilities.length > 0 && <Text>Capabilities: {vendor.capabilities.join(', ')}</Text>}
      <Text>{vendor.configured ? 'Configured' : 'Not configured'}</Text>
      {vendor.configured && vendor.fields.some((field) => field.secret) && (
        <Text>To replace the credentials, enter the secrets again. An optional secret left empty is removed.</Text>
      )}
      {/* The core says which values are missing, so the browser does not check first. */}
      <Stack asChild gap="3">
        <form noValidate onSubmit={submit}>
          {vendor.fields.map((field) => (
            <Box key={field.id}>
              <LabelledField label={`${field.label}${field.required ? '' : ' (optional)'}`}>
                <Input
                  type={field.secret ? 'password' : 'text'}
                  autoComplete="off"
                  spellCheck={false}
                  required={field.required}
                  disabled={busy}
                  value={value(field)}
                  onChange={(event) => setDraft({ ...draft, [field.id]: event.target.value })}
                />
              </LabelledField>
              {field.id in vendor.masked &&
                (vendor.masked[field.id] ? (
                  <Text as="span">
                    Saved: <Code>{vendor.masked[field.id]}</Code>
                  </Text>
                ) : (
                  <Text as="span">
                    A secret is saved but could not be read. Unlock your credential store and try again. If it still cannot
                    be read, remove these credentials and add them again.
                  </Text>
                ))}
            </Box>
          ))}
          <HStack gap="2">
            <Button type="submit" disabled={busy}>
              Save
            </Button>
            {vendor.configured && (
              <Button type="button" variant="outline" disabled={busy} onClick={() => begin(testConnection(core, vendor.id))}>
                Test connection
              </Button>
            )}
            {stored && (
              <Button type="button" variant="outline" disabled={busy || asking} onClick={() => setAsking(true)}>
                Remove…
              </Button>
            )}
          </HStack>
        </form>
      </Stack>
      {asking && (
        <Confirmation
          title={`Remove the credentials for ${vendor.name}?`}
          action="Remove credentials"
          disabled={busy}
          onCancel={() => setAsking(false)}
          onConfirm={() => {
            setAsking(false)
            begin(remove(core, vendor.id))
          }}
        >
          <Text>Its secrets are deleted from your credential store, with the other values saved for it.</Text>
        </Confirmation>
      )}
      {running && <Text role="status">{underway[running.operation]}</Text>}
      {outcome?.error && (
        <Alert role="alert" status="error" bg="bg.banner" borderColor="border.banner" borderWidth="1px">
          {outcome.error}
          {missing.length > 0 && ` Fill in: ${missing.join(', ')}.`}
        </Alert>
      )}
      {outcome && !outcome.error && finished[outcome.operation] && <Text role="status">{finished[outcome.operation]}</Text>}
      {result && (
        <Alert
          role={result.status === 'ok' ? 'status' : 'alert'}
          status={result.status === 'ok' ? 'success' : 'error'}
          bg="bg.banner"
          borderColor="border.banner"
          borderWidth="1px"
        >
          {result.message}
          {result.status === 'unreadable' && ' If this continues, remove them and add them again.'}
        </Alert>
      )}
    </Stack>
  )
}
