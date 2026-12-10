import { useEffect, useState } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'

type DataInfo = components['schemas']['DataInfo']

const titles: Record<Exclude<DataInfo['state'], 'ok'>, string> = {
  unwritable: 'Your data folder cannot be used',
  newer: 'Update Meet Scribe to use your data',
  damaged: 'Your data is damaged',
  upgradeFailed: 'Your data could not be upgraded',
}

export default function DataPage() {
  const core = useCore()
  const [info, setInfo] = useState<DataInfo | 'failed'>()

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      const result = await core.GET('/data').catch(() => undefined)
      if (!cancelled) setInfo(result?.data ?? 'failed')
    })()
    return () => {
      cancelled = true
    }
  }, [core])

  if (!info) return null
  if (info === 'failed') return <p role="alert">Could not find out the state of your data.</p>
  if (info.state === 'ok') {
    return (
      <section>
        <h2>Your data</h2>
        <p>
          Kept on this computer in <code>{info.folder}</code>
        </p>
      </section>
    )
  }
  return (
    <section role="alert">
      <h2>{titles[info.state]}</h2>
      <p>{info.problem}</p>
      {info.folder && (
        <p>
          Data folder: <code>{info.folder}</code>
        </p>
      )}
    </section>
  )
}
