import { useCallback, useEffect, useRef, useState } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'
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
    <>
      {storeProblem && <p role="alert">{storeProblem}</p>}
      {!kinds && <p>Loading providers…</p>}
      {kinds === 'failed' && <p role="alert">Could not load the providers.</p>}
      {Array.isArray(kinds) &&
        kinds.map(({ kind, vendors }) => (
          <section key={kind}>
            <h4>{titles[kind]}</h4>
            {vendors.length === 0 && <p>No providers available yet</p>}
            {vendors.map((vendor) => (
              <VendorSettings key={vendor.id} vendor={vendor} onChanged={load} />
            ))}
          </section>
        ))}
    </>
  )
}
