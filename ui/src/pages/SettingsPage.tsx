import StartAtLogin from '../StartAtLogin'
import DataPage from './DataPage'
import ProvidersPage from './ProvidersPage'

const sections = [
  { page: '/settings/data', name: 'Data' },
  { page: '/settings/providers', name: 'Providers' },
  { page: '/settings/updates', name: 'Updates' },
  { page: '/settings/diagnostics', name: 'Diagnostics' },
]

export default function SettingsPage({ page, onNavigate }: { page: string; onNavigate: (page: string) => void }) {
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
      {section ? <h3>{section.name}</h3> : <StartAtLogin />}
      {page === '/settings/data' && <DataPage heading="h4" manage />}
      {page === '/settings/providers' && <ProvidersPage />}
    </>
  )
}
