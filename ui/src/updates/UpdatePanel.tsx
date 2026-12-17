import { Box, Button, Stack, Text } from '@chakra-ui/react'
import InstallControls from './InstallControls'
import { useCheckNow, useUpdates } from './queries'
import { useUpdatesStore, type UpdatesView } from './store'
import { useAvailable } from './useAvailable'

/** What the user is told about a newer version. The notes are untrusted, so they are text, never markup. */
export function UpdateNotes({ version, notes }: { version: string; notes: string | null }) {
  return (
    <Stack as="section" aria-label="Update available" gap="2">
      <Text>Version {version} is available.</Text>
      {notes ? (
        <Box as="pre" whiteSpace="pre-wrap">
          {notes}
        </Box>
      ) : (
        <Text>No release notes were provided.</Text>
      )}
    </Stack>
  )
}

/** The panel for a given view of the core, which is undefined while there is none to ask. */
export function UpdatePanelView({
  view,
  onCheck,
  coreFree = false,
}: {
  view: UpdatesView | undefined
  onCheck: () => void
  /** There is no core to ask, so the last successful check is unknown and not shown. */
  coreFree?: boolean
}) {
  const status = useUpdatesStore((s) => s.status)
  const available = useAvailable(view)
  const last = view?.last_success ? new Date(view.last_success).toLocaleString() : undefined
  return (
    <Stack as="section" aria-label="Updates" gap="3" alignItems="flex-start">
      <Button size="sm" disabled={status === 'checking'} onClick={onCheck}>
        Check for updates
      </Button>
      {status === 'checking' && <Text role="status">Checking for updates…</Text>}
      {status === 'upToDate' && !available && <Text role="status">Meet Scribe is up to date.</Text>}
      {status === 'failed' && <Text role="alert">The update check failed. Meet Scribe may not be up to date.</Text>}
      {available && <UpdateNotes {...available} />}
      {available && <InstallControls view={view} version={available.version} />}
      {!coreFree && <Text>{last ? `Last successful check: ${last}` : 'No check has succeeded yet.'}</Text>}
    </Stack>
  )
}

/** Checking, what came of it, and any newer version. Needs a running core. */
export default function UpdatePanel() {
  const updates = useUpdates()
  const checkNow = useCheckNow()
  return <UpdatePanelView view={updates.data} onCheck={() => checkNow.mutate()} />
}

/**
 * For when there is no core to ask: the updater alone, which may be what repairs it, so Install stays.
 * Known limitation: the install type is unknown without the core, so deb/unknown installs see Install too
 * and the plugin / startInstall gating decides what happens.
 */
export function CoreFreeUpdatePanel() {
  return <UpdatePanelView coreFree view={undefined} onCheck={() => void useUpdatesStore.getState().checkNow()} />
}
