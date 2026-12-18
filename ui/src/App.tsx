import { Button, Container, Heading, HStack, Stack, Text } from '@chakra-ui/react'
import { useEffect, useState } from 'react'
import CoreGate from './CoreGate'
import { useCore, watchDataUnavailable } from './api/client'
import type { components } from './api/schema'
import { onNavigate } from './api/shell'
import { Banner } from './components/Banner'
import AgendaPage from './calendar/AgendaPage'
import { DataActionsProvider } from './DataActions'
import { useDataActions } from './data-actions'
import OnboardingFlow from './onboarding/OnboardingFlow'
import ResumeSetup from './onboarding/ResumeSetup'
import NoticeBanner from './notifications/NoticeBanner'
import { STEP_COMPONENTS } from './onboarding/steps'
import DataPage from './pages/DataPage'
import SettingsPage from './pages/SettingsPage'
import { useUpdates } from './updates/queries'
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
  const updates = useUpdates()
  const available = useAvailable(updates.data)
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

  if (check.kind === 'checking') return <Text>Connecting to core…</Text>
  if (check.kind === 'error') return <Text role="alert">Core unavailable: {check.message}</Text>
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
  const inAgenda = page === '/agenda' || page.startsWith('/agenda?')
  const newSteps = onboarding?.new_steps.filter((id) => STEP_COMPONENTS[id]) ?? []
  return (
    <>
      <HStack as="nav" aria-label="Main" gap="2" mb="4">
        <Button type="button" aria-current={inSettings || inAgenda ? undefined : 'page'} onClick={() => onPage('/')}>
          Home
        </Button>
        <Button type="button" aria-current={inAgenda ? 'page' : undefined} onClick={() => onPage('/agenda')}>
          Agenda
        </Button>
        <Button type="button" aria-current={inSettings ? 'page' : undefined} onClick={() => onPage('/settings')}>
          Settings
        </Button>
      </HStack>
      {newSteps.length > 0 && (
        <Banner role="status" status="info" mb="4">
          <Stack gap="2" align="flex-start">
            <Text>{newSteps.length === 1 ? 'A new setup step is available.' : 'New setup steps are available.'}</Text>
            <ResumeSetup label="Open setup" onResume={resume} />
          </Stack>
        </Banner>
      )}
      <NoticeBanner />
      {available && available.version !== postponed && page !== '/settings/updates' && (
        <Banner role="status" status="info" mb="4">
          <Stack gap="2" align="flex-start">
            <Text>Version {available.version} of Meet Scribe is available.</Text>
            <HStack gap="2">
              <Button type="button" onClick={() => onPage('/settings/updates')}>
                See what changed
              </Button>
              <Button type="button" onClick={() => postpone(available.version)}>
                Later
              </Button>
            </HStack>
          </Stack>
        </Banner>
      )}
      {inSettings ? (
        <SettingsPage page={page} onNavigate={onPage} onResumeSetup={resume} />
      ) : inAgenda ? (
        <AgendaPage page={page} onNavigate={onPage} />
      ) : (
        <>
          <Text>Core {check.version} connected</Text>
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
    const subscription = onNavigate(({ page: requested, install }) => {
      setPage(requested)
      setSetup('away')
      // Consent comes with the click on the notification's Install; the install still asks the core first.
      if (install) void useUpdatesStore.getState().requestInstall()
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
    <Container as="main" maxW="4xl" py="6">
      <Heading as="h1" size="2xl" mb="4">
        Meet Scribe
      </Heading>
      <DataActionsProvider>
        <Window />
      </DataActionsProvider>
    </Container>
  )
}
