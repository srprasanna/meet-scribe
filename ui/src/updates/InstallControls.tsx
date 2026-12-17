import { Box, Button, HStack, Link, Stack, Text } from '@chakra-ui/react'
import { RELEASES_URL, openReleases } from '../api/updates'
import { useUpdatesStore, type UpdatesView } from './store'

export function ReleasesLink() {
  return (
    <Link
      href={RELEASES_URL}
      onClick={(e) => {
        // The webview does not open links itself: the shell does, and only for this address.
        e.preventDefault()
        void openReleases().catch(() => {})
      }}
    >
      {RELEASES_URL}
    </Link>
  )
}

/** What the user can do about the update found: install it, wait, or get it by hand. */
export default function InstallControls({ view, version }: { view: UpdatesView | undefined; version: string }) {
  const update = useUpdatesStore((s) => s.update)
  const install = useUpdatesStore((s) => s.install)
  const startInstall = useUpdatesStore((s) => s.startInstall)
  const postpone = useUpdatesStore((s) => s.postpone)
  if (view && !view.self_updating) {
    if (view.install_type !== 'deb') {
      return (
        <Text>
          Meet Scribe cannot update this copy itself. Get the new version from <ReleasesLink />.
        </Text>
      )
    }
    return (
      <Stack as="section" aria-label="Install the update" gap="2">
        <Text>
          This copy was installed from a Debian package, so Meet Scribe does not update it. Download the new package
          from <ReleasesLink />, then install it with:
        </Text>
        <Box as="pre">sudo apt install ./&lt;file&gt;.deb</Box>
      </Stack>
    )
  }
  if (!update) return <Text>Check for updates to install this version.</Text>
  // Installed already: only a restart is left, which the user does.
  if (install.phase === 'failed' && install.step === 'restart') {
    return <Text role="alert">Installed; restart Meet Scribe to use the new version. ({install.message})</Text>
  }
  const busy = install.phase === 'downloading' || install.phase === 'installing'
  // With the core running, it decides; waiting means it must be asked again, which clicking does.
  const blocked = view && !view.install_allowed && install.phase !== 'waiting'
  return (
    <Stack as="section" aria-label="Install the update" gap="2" alignItems="flex-start">
      {install.phase === 'downloading' && (
        <Text role="status">Downloading the update{install.percent === undefined ? '…' : ` (${install.percent}%)…`}</Text>
      )}
      {install.phase === 'waiting' && (
        <Text role="status">
          The update is downloaded but not installed. {install.reason} Install it when you are ready.
        </Text>
      )}
      {install.phase === 'failed' && install.step !== 'restart' && (
        <Stack role="alert" gap="1">
          <Text>
            {install.step === 'download'
              ? 'The update could not be downloaded or did not pass verification, so nothing was installed.'
              : 'The update could not be installed.'}{' '}
            Meet Scribe keeps working as it is. ({install.message})
          </Text>
          {install.step === 'install' && (
            <Text>
              If this keeps happening, get the new version from <ReleasesLink />.
            </Text>
          )}
        </Stack>
      )}
      {blocked && view.blocked_reason && <Text role="status">{view.blocked_reason}</Text>}
      <HStack gap="2">
        <Button size="sm" disabled={busy || !!blocked} onClick={() => void startInstall()}>
          {install.phase === 'failed' ? 'Try again' : 'Install'}
        </Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => postpone(version)}>
          Later
        </Button>
      </HStack>
    </Stack>
  )
}
