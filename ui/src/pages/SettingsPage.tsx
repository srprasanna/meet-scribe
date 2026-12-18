import { Box, Button, Heading, HStack, Stack } from '@chakra-ui/react'
import type { components } from '../api/schema'
import AccountSettings from '../calendar/AccountSettings'
import ReminderSettings from '../calendar/ReminderSettings'
import RulesList from '../calendar/RulesList'
import NotificationSettings from '../notifications/NotificationSettings'
import ResumeSetup from '../onboarding/ResumeSetup'
import StartAtLogin from '../StartAtLogin'
import DataPage from './DataPage'
import DiagnosticsPage from './DiagnosticsPage'
import ProvidersPage from './ProvidersPage'
import UpdatesPage from './UpdatesPage'

const sections = [
  { page: '/settings/data', name: 'Data' },
  { page: '/settings/providers', name: 'Providers' },
  { page: '/settings/calendars', name: 'Calendars' },
  { page: '/settings/reminders', name: 'Reminders' },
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
      <Heading as="h2" size="xl" mb="3">
        Settings
      </Heading>
      <HStack as="nav" aria-label="Settings" gap="2" mb="4">
        {sections.map((s) => (
          <Button
            key={s.page}
            type="button"
            aria-current={s.page === page ? 'page' : undefined}
            onClick={() => onNavigate(s.page)}
          >
            {s.name}
          </Button>
        ))}
      </HStack>
      {section ? (
        <Heading as="h3" size="lg" mb="3">
          {section.name}
        </Heading>
      ) : (
        <>
          <StartAtLogin />
          <NotificationSettings />
          <Box my="3">
            <ResumeSetup label="Resume setup" onResume={onResumeSetup} />
          </Box>
        </>
      )}
      {page === '/settings/data' && <DataPage heading="h4" manage />}
      {page === '/settings/providers' && <ProvidersPage />}
      {page === '/settings/calendars' && <AccountSettings />}
      {page === '/settings/reminders' && (
        <Stack gap="4">
          <ReminderSettings />
          <Heading as="h4" size="md">
            Rules
          </Heading>
          <RulesList />
        </Stack>
      )}
      {page === '/settings/updates' && <UpdatesPage />}
      {page === '/settings/diagnostics' && <DiagnosticsPage />}
    </>
  )
}
