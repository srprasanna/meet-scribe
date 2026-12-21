import { Heading, Stack, Text } from '@chakra-ui/react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'
import { Banner } from '../components/Banner'
import VendorSettings from './VendorSettings'

type Kind = components['schemas']['KindInfo']

const titles: Record<Kind['kind'], string> = {
  transcription: 'Transcription',
  llm: 'Language models',
  calendar: 'Calendars',
}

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
        <Banner role="alert" status="error">
          {storeProblem}
        </Banner>
      )}
      {!kinds && <Text>Loading providers…</Text>}
      {kinds === 'failed' && (
        <Banner role="alert" status="error">
          Could not load the providers.
        </Banner>
      )}
      {Array.isArray(kinds) &&
        kinds.map(({ kind, vendors }) => {
          // A vendor that signs in (OAuth) has no keys to save: its accounts are in Settings › Calendars.
          const keyVendors = vendors.filter((vendor) => vendor.auth !== 'sign_in')
          const signsIn = keyVendors.length < vendors.length
          return (
            <Stack as="section" gap="4" key={kind}>
              <Heading as="h4" size="md">
                {titles[kind]}
              </Heading>
              {vendors.length === 0 && <Text>No providers available yet</Text>}
              {signsIn && <Text>Accounts for these are connected under Settings › Calendars.</Text>}
              {keyVendors.map((vendor) => (
                <VendorSettings key={vendor.id} vendor={vendor} onChanged={load} />
              ))}
            </Stack>
          )
        })}
    </Stack>
  )
}
