import { Box, Button, Stack, Text } from '@chakra-ui/react'
import InstallControls from './InstallControls'
import { useUpdatesStore } from './store'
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

/** Checking, what came of it, and any newer version. Needs no running core. */
export default function UpdatePanel() {
  const status = useUpdatesStore((s) => s.status)
  const view = useUpdatesStore((s) => s.view)
  const checkNow = useUpdatesStore((s) => s.checkNow)
  const available = useAvailable()
  const last = view?.last_success ? new Date(view.last_success).toLocaleString() : undefined
  return (
    <Stack as="section" aria-label="Updates" gap="3" alignItems="flex-start">
      <Button size="sm" disabled={status === 'checking'} onClick={() => void checkNow()}>
        Check for updates
      </Button>
      {status === 'checking' && <Text role="status">Checking for updates…</Text>}
      {status === 'upToDate' && !available && <Text role="status">Meet Scribe is up to date.</Text>}
      {status === 'failed' && <Text role="alert">The update check failed. Meet Scribe may not be up to date.</Text>}
      {available && <UpdateNotes {...available} />}
      {available && <InstallControls />}
      <Text>{last ? `Last successful check: ${last}` : 'No check has succeeded yet.'}</Text>
    </Stack>
  )
}
