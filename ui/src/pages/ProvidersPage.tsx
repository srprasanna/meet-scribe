import { Heading, Stack, Text } from '@chakra-ui/react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'
import { Alert } from '../components/ui/alert'
import VendorSettings from './VendorSettings'

type Kind = components['schemas']['KindInfo']

const titles: Record<Kind['kind'], string> = { transcription: 'Transcription', llm: 'Language models' }

export default function ProvidersPage() {
  const core = useCore()
  const [kinds, setKinds] = useState<Kind[] | 'failed'>()
  const [storeProblem, setStoreProblem] = useState<string | null>()
  // Only the answer to the newest question is shown.
  const newest = useRef(0)

  const load = useCallback(() => {
    const asked = ++newest.current
    // Apart, because listing can wait for the user to unlock the store.
    void core
      .GET('/credential-store')
      .catch(() => undefined)
      .then((answer) => asked === newest.current && setStoreProblem(answer?.data?.problem))
    void core
      .GET('/providers')
      .catch(() => undefined)
      .then((answer) => {
        if (asked !== newest.current) return
        // A list already shown is kept, with what was typed into it.
        setKinds((shown) => answer?.data?.kinds ?? (Array.isArray(shown) ? shown : 'failed'))
      })
  }, [core])

  useEffect(load, [load])

  return (
    <Stack gap="4">
      {storeProblem && (
        <Alert role="alert" status="error" bg="bg.banner" borderColor="border.banner" borderWidth="1px">
          {storeProblem}
        </Alert>
      )}
      {!kinds && <Text>Loading providers…</Text>}
      {kinds === 'failed' && (
        <Alert role="alert" status="error" bg="bg.banner" borderColor="border.banner" borderWidth="1px">
          Could not load the providers.
        </Alert>
      )}
      {Array.isArray(kinds) &&
        kinds.map(({ kind, vendors }) => (
          <Stack as="section" gap="4" key={kind}>
            <Heading as="h4" size="md">
              {titles[kind]}
            </Heading>
            {vendors.length === 0 && <Text>No providers available yet</Text>}
            {vendors.map((vendor) => (
              <VendorSettings key={vendor.id} vendor={vendor} onChanged={load} />
            ))}
          </Stack>
        ))}
    </Stack>
  )
}
