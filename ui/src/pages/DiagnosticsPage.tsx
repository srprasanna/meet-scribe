import { Button, Code, DataList, HStack, Stack, Text } from '@chakra-ui/react'
import { useState } from 'react'
import { coreError, useCore } from '../api/client'
import { CoreApiError } from '../api/query-client'
import { getCoreStatus, pickSave } from '../api/shell'
import { Banner } from '../components/Banner'
import { useSystemInfo } from '../diagnostics/queries'

type Note = { kind: 'status' | 'alert'; text: string; path?: string }

function bundleName() {
  const now = new Date()
  const two = (n: number) => String(n).padStart(2, '0')
  return `meet-scribe-diagnostics-${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}.zip`
}

/** What the app is built for and what it runs on: they differ for an x64 build on an ARM64 computer. */
function Architectures() {
  const system = useSystemInfo()
  if (system.error) {
    return (
      <Banner role="alert" status="error">
        {system.error instanceof CoreApiError ? system.error.detail : 'The architecture could not be read.'}
      </Banner>
    )
  }
  if (!system.data) return null
  const facts = [
    ['App architecture', system.data.app_architecture],
    ['Computer architecture', system.data.computer_architecture ?? 'Unknown'],
  ]
  return (
    <DataList.Root orientation="horizontal">
      {facts.map(([label, value]) => (
        <DataList.Item key={label}>
          <DataList.ItemLabel>{label}</DataList.ItemLabel>
          <DataList.ItemValue>{value}</DataList.ItemValue>
        </DataList.Item>
      ))}
    </DataList.Root>
  )
}

/** Opening the log folder and exporting a diagnostics bundle. Nothing is sent anywhere. */
export default function DiagnosticsPage() {
  const core = useCore()
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note>()

  const run = async (action: () => Promise<Note | undefined>) => {
    setBusy(true)
    setNote(undefined)
    try {
      setNote(await action())
    } catch {
      setNote({ kind: 'alert', text: 'There was no answer from the core.' })
    } finally {
      setBusy(false)
    }
  }

  const openLogs = () =>
    run(async () => {
      const result = await core.POST('/diagnostics/open-logs')
      const data = result.data
      if (!data) return { kind: 'alert', text: coreError(result.error)?.detail ?? 'The log folder could not be found.' }
      if (data.opened) return undefined
      return { kind: 'alert', text: 'The log folder could not be opened. It is at ', path: data.path }
    })

  const exportBundle = () =>
    run(async () => {
      let destination: string | null
      try {
        destination = await pickSave(bundleName())
      } catch {
        return { kind: 'alert', text: 'Could not open the file chooser.' }
      }
      if (!destination) return undefined
      // Only the state: it is shown in the bundle, and the rest of a status may hold paths.
      const status = await getCoreStatus().catch(() => undefined)
      const result = await core.POST('/diagnostics/export', {
        body: { destination, core_status: status?.state ?? 'unknown' },
      })
      const data = result.data
      if (!data) return { kind: 'alert', text: coreError(result.error)?.detail ?? 'The bundle was not saved.' }
      if (data.ok) return { kind: 'status', text: 'Your diagnostics bundle was saved.' }
      return { kind: 'alert', text: data.error ?? 'The bundle was not saved.' }
    })

  return (
    <Stack gap="4" align="flex-start">
      <Text>
        Meet Scribe keeps logs on this computer only. It collects no telemetry, usage analytics or crash reports, and
        sends nothing anywhere.
      </Text>
      <Architectures />
      <HStack gap="2">
        <Button disabled={busy} onClick={() => void openLogs()}>
          Open log folder
        </Button>
        <Button disabled={busy} onClick={() => void exportBundle()}>
          Export diagnostics…
        </Button>
      </HStack>
      <Text>
        A bundle holds recent log entries, versions, the architecture of the app and the computer, install type and
        core status. It leaves out your database, recordings, secrets and meeting file paths, and your home folder is
        replaced with a placeholder. You choose where it is saved and whether to share it.
      </Text>
      {note && (
        <Banner
          role={note.kind}
          status={note.kind === 'alert' ? 'error' : 'success'}
        >
          {note.text}
          {note.path && <Code>{note.path}</Code>}
        </Banner>
      )}
    </Stack>
  )
}
