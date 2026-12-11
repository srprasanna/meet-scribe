import { RELEASES_URL, openReleases } from '../api/updates'
import { useUpdatesStore } from './store'

export function ReleasesLink() {
  return (
    <a
      href={RELEASES_URL}
      onClick={(e) => {
        // The webview does not open links itself: the shell does, and only for this address.
        e.preventDefault()
        void openReleases().catch(() => {})
      }}
    >
      {RELEASES_URL}
    </a>
  )
}

/** What the user can do about the update found: install it, wait, or get it by hand. */
export default function InstallControls() {
  const view = useUpdatesStore((s) => s.view)
  const update = useUpdatesStore((s) => s.update)
  const install = useUpdatesStore((s) => s.install)
  const startInstall = useUpdatesStore((s) => s.startInstall)
  const postpone = useUpdatesStore((s) => s.postpone)
  if (view && !view.self_updating) {
    if (view.install_type !== 'deb') {
      return (
        <p>
          Meet Scribe cannot update this copy itself. Get the new version from <ReleasesLink />.
        </p>
      )
    }
    return (
      <section aria-label="Install the update">
        <p>
          This copy was installed from a Debian package, so Meet Scribe does not update it. Download the new package
          from <ReleasesLink />, then install it with:
        </p>
        <pre>sudo apt install ./&lt;file&gt;.deb</pre>
      </section>
    )
  }
  if (!update) return <p>Check for updates to install this version.</p>
  // Installed already: only a restart is left, which the user does.
  if (install.phase === 'failed' && install.step === 'restart') {
    return <p role="alert">Installed; restart Meet Scribe to use the new version. ({install.message})</p>
  }
  const busy = install.phase === 'downloading' || install.phase === 'installing'
  // With the core running, it decides; waiting means it must be asked again, which clicking does.
  const blocked = view && !view.install_allowed && install.phase !== 'waiting'
  return (
    <section aria-label="Install the update">
      {install.phase === 'downloading' && (
        <p role="status">Downloading the update{install.percent === undefined ? '…' : ` (${install.percent}%)…`}</p>
      )}
      {install.phase === 'waiting' && (
        <p role="status">The update is downloaded but not installed. {install.reason} Install it when you are ready.</p>
      )}
      {install.phase === 'failed' && install.step !== 'restart' && (
        <div role="alert">
          <p>
            {install.step === 'download'
              ? 'The update could not be downloaded or did not pass verification, so nothing was installed.'
              : 'The update could not be installed.'}{' '}
            Meet Scribe keeps working as it is. ({install.message})
          </p>
          {install.step === 'install' && (
            <p>
              If this keeps happening, get the new version from <ReleasesLink />.
            </p>
          )}
        </div>
      )}
      {blocked && view.blocked_reason && <p role="status">{view.blocked_reason}</p>}
      <button type="button" disabled={busy || !!blocked} onClick={() => void startInstall()}>
        {install.phase === 'failed' ? 'Try again' : 'Install'}
      </button>{' '}
      <button type="button" disabled={busy} onClick={postpone}>
        Later
      </button>
    </section>
  )
}
