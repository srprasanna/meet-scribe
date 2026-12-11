import type { components } from '../api/schema'
import ResumeSetup from '../onboarding/ResumeSetup'
import StartAtLogin from '../StartAtLogin'
import DataPage from './DataPage'
import DiagnosticsPage from './DiagnosticsPage'
import ProvidersPage from './ProvidersPage'
import UpdatesPage from './UpdatesPage'

const sections = [
  { page: '/settings/data', name: 'Data' },
  { page: '/settings/providers', name: 'Providers' },
  { page: '/settings/updates', name: 'Updates' },
  { page: '/settings/diagnostics', name: 'Diagnostics' },
]

export default function SettingsPage({
  page,
  onNavigate,
  onResumeSetup,
}: {
  page: string
  onNavigate: (page: string) => void
  onResumeSetup: (view: components['schemas']['OnboardingView']) => void
}) {
  const section = sections.find((s) => s.page === page)
  return (
    <>
      <h2>Settings</h2>
      <nav aria-label="Settings">
        {sections.map((s) => (
          <button
            key={s.page}
            type="button"
            aria-current={s.page === page ? 'page' : undefined}
            onClick={() => onNavigate(s.page)}
          >
            {s.name}
          </button>
        ))}
      </nav>
      {section ? (
        <h3>{section.name}</h3>
      ) : (
        <>
          <StartAtLogin />
          <p>
            <ResumeSetup label="Resume setup" onResume={onResumeSetup} />
          </p>
        </>
      )}
      {page === '/settings/data' && <DataPage heading="h4" manage />}
      {page === '/settings/providers' && <ProvidersPage />}
      {page === '/settings/updates' && <UpdatesPage />}
      {page === '/settings/diagnostics' && <DiagnosticsPage />}
    </>
  )
}
