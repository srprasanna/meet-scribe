import { useEffect, useState } from 'react'
import CoreGate from './CoreGate'
import { useCore, watchDataUnavailable } from './api/client'
import type { components } from './api/schema'
import { onNavigate } from './api/shell'
import { DataActionsProvider } from './DataActions'
import { useDataActions } from './data-actions'
import OnboardingFlow from './onboarding/OnboardingFlow'
import ResumeSetup from './onboarding/ResumeSetup'
import { STEP_COMPONENTS } from './onboarding/steps'
import DataPage from './pages/DataPage'
import SettingsPage from './pages/SettingsPage'
import { useUpdatesStore } from './updates/store'
import { useAvailable } from './updates/useAvailable'

type DataState = components['schemas']['DataState']
type OnboardingView = components['schemas']['OnboardingView']

/**
 * Whether the setup flow is shown. "auto": as the core asks. "resumed": the user asked for it.
 * "away": not, because the user left it or went to another page.
 */
type Setup = 'auto' | 'resumed' | 'away'

type PagesProps = {
  page: string
  onPage: (page: string) => void
  setup: Setup
  onSetup: (setup: Setup) => void
}

type Check = { kind: 'checking' } | { kind: 'ok'; version: string } | { kind: 'error'; message: string }

/** Everything that needs a running core. Mounted again for each core, so it checks again. */
function Pages({ page, onPage, setup, onSetup }: PagesProps) {
  const core = useCore()
  const available = useAvailable()
  const postponed = useUpdatesStore((s) => s.postponed)
  const postpone = useUpdatesStore((s) => s.postpone)
  const [check, setCheck] = useState<Check>({ kind: 'checking' })
  const [dataState, setDataState] = useState<DataState>()
  const [onboarding, setOnboarding] = useState<OnboardingView>()

  useEffect(() => {
    let cancelled = false
    const readData = async () => {
      const { data } = await core.GET('/data')
      if (!data) throw new Error('data check failed')
      if (!cancelled) setDataState(data.state)
      return data.state
    }
    // Should the re-read fail, the request that met the problem still reports it.
    const unwatch = watchDataUnavailable(core, () => void readData().catch(() => {}))
    ;(async () => {
      try {
        // Asked first: nothing else may be offered while the data cannot be used.
        const state = await readData()
        // Never setup's failure: the user must still reach the app.
        if (state === 'ok') {
          const answer = await core.GET('/onboarding').catch(() => undefined)
          if (!cancelled) setOnboarding(answer?.data)
        }
        const health = await core.GET('/health')
        if (!health.data) throw new Error('health check failed')
        if (!cancelled) setCheck({ kind: 'ok', version: health.data.version })
      } catch (e) {
        if (!cancelled) setCheck({ kind: 'error', message: e instanceof Error ? e.message : String(e) })
      }
    })()
    return () => {
      cancelled = true
      unwatch()
    }
  }, [core])

  if (check.kind === 'checking') return <p>Connecting to core…</p>
  if (check.kind === 'error') return <p role="alert">Core unavailable: {check.message}</p>
  if (dataState !== 'ok') return <DataPage key="alert" />
  // Setup comes first, but only the data alert, above, is before it.
  if (onboarding && (setup === 'resumed' || (setup === 'auto' && onboarding.open))) {
    return <OnboardingFlow view={onboarding} onView={setOnboarding} onClose={() => onSetup('away')} />
  }
  const resume = (view: OnboardingView) => {
    setOnboarding(view)
    onSetup('resumed')
  }
  const inSettings = page.startsWith('/settings')
  const newSteps = onboarding?.new_steps.filter((id) => STEP_COMPONENTS[id]) ?? []
  return (
    <>
      <nav aria-label="Main">
        <button type="button" aria-current={inSettings ? undefined : 'page'} onClick={() => onPage('/')}>
          Home
        </button>
        <button type="button" aria-current={inSettings ? 'page' : undefined} onClick={() => onPage('/settings')}>
          Settings
        </button>
      </nav>
      {newSteps.length > 0 && (
        <section role="status">
          <p>{newSteps.length === 1 ? 'A new setup step is available.' : 'New setup steps are available.'}</p>
          <ResumeSetup label="Open setup" onResume={resume} />
        </section>
      )}
      {available && available.version !== postponed && page !== '/settings/updates' && (
        <section role="status">
          <p>Version {available.version} of Meet Scribe is available.</p>
          <button type="button" onClick={() => onPage('/settings/updates')}>
            See what changed
          </button>{' '}
          <button type="button" onClick={postpone}>
            Later
          </button>
        </section>
      )}
      {inSettings ? (
        <SettingsPage page={page} onNavigate={onPage} onResumeSetup={resume} />
      ) : (
        <>
          <p>Core {check.version} connected</p>
          <DataPage />
        </>
      )}
    </>
  )
}

/** Mounted again when the data may have changed, so that everything reads it again. */
function CurrentPages(props: PagesProps) {
  const { version } = useDataActions()
  return <Pages key={version} {...props} />
}

/** Which page, and whether setup is in the way. Held above the core gate, so neither is lost with it. */
function Window() {
  const { version } = useDataActions()
  const [page, setPage] = useState('/')
  const [setup, setSetup] = useState<Setup>('auto')
  // New data starts setup afresh: after delete all it is a first run, and a restore brings its own.
  const [dataVersion, setDataVersion] = useState(version)
  if (dataVersion !== version) {
    setDataVersion(version)
    setSetup('auto')
  }

  useEffect(() => {
    // A page asked for by the shell, from the tray for one, comes before setup, which stays open
    // for the next start.
    const subscription = onNavigate((requested) => {
      setPage(requested)
      setSetup('away')
    })
    return () => {
      // A failure to listen means there is no shell, which CoreGate reports.
      subscription.then(
        (unlisten) => unlisten(),
        () => {},
      )
    }
  }, [])

  return (
    <CoreGate>
      <CurrentPages page={page} onPage={setPage} setup={setup} onSetup={setSetup} />
    </CoreGate>
  )
}

export default function App() {
  return (
    <main>
      <h1>Meet Scribe</h1>
      <DataActionsProvider>
        <Window />
      </DataActionsProvider>
    </main>
  )
}
