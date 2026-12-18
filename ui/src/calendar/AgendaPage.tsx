import { Badge, Button, Card, Heading, HStack, Stack, Text, useRecipe } from '@chakra-ui/react'
import { useEffect, useState } from 'react'
import { platformBadgeRecipe } from '@/theme/system'
import type { components } from '../api/schema'
import { Banner } from '../components/Banner'
import { addDays, dayKey, groupByLocalDay, parseDay, startOfDay, type AgendaItem } from './agendaDays'
import RuleDialog from './RuleDialog'
import { useAccounts, useAgenda, useJoinMeeting, useMarkMeeting, useSkipMeeting } from './queries'
import StateAlert from './StateAlert'
import { boundedText, messageOf } from './text'

type Platform = components['schemas']['Platform']
type RuleAction = components['schemas']['RuleAction']

/** The days one screen of the agenda covers: the core's own default window, today and the 14 after. */
const WINDOW_DAYS = 14
const CALENDARS_PAGE = '/settings/calendars'

const PLATFORM_NAMES: Record<Platform, string> = {
  teams: 'Teams',
  meet: 'Google Meet',
  zoom: 'Zoom',
  webex: 'Webex',
  other: 'Other platform',
  none: 'No video link',
}

/** Rules say what applies; auto-record only ever marks the meeting for now. */
const RULE_NAMES: Record<RuleAction, string> = {
  always: 'Always remind',
  never: 'Never remind',
  auto_record: 'Auto-mark for recording',
}

const localZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone

const timeOf = (iso: string, zone: string) =>
  new Intl.DateTimeFormat('en-GB', { timeZone: zone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(
    new Date(iso),
  )

function dayHeading(day: string, today: string, zone: string): string {
  // Noon avoids any edge of the day when the date is only to be named.
  const name = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'UTC',
    weekday: 'long',
    day: 'numeric',
    month: 'long',
  }).format(new Date(`${day}T12:00:00Z`))
  if (day === today) return `Today, ${name}`
  if (day === dayKey(new Date(startOfDay(today, zone).getTime() + 36 * 3_600_000), zone)) return `Tomorrow, ${name}`
  return name
}

function Meeting({
  item,
  zone,
  onProblem,
}: {
  item: AgendaItem
  zone: string
  onProblem: (text: string | null) => void
}) {
  const [ruleOpen, setRuleOpen] = useState(false)
  const badge = useRecipe({ recipe: platformBadgeRecipe })
  const join = useJoinMeeting()
  const mark = useMarkMeeting()
  const skip = useSkipMeeting()
  // Titles come from a vendor and have no length limit in the API. They are text, never markup.
  const title = boundedText(item.title)
  const label = boundedText(item.title, 60)
  const markWord = item.marked_for_recording ? 'Unmark' : 'Mark'
  const skipWord = item.skipped ? 'Unskip' : 'Skip'
  const run = (task: Promise<unknown>) => {
    onProblem(null)
    task.catch((error: unknown) => onProblem(messageOf(error)))
  }
  return (
    <Card.Root as="li" variant="outline" aria-label={label}>
      <Card.Body gap="2">
        <HStack justifyContent="space-between" alignItems="flex-start" flexWrap="wrap">
          <Stack gap="0" minW="0">
            <Text fontWeight="semibold">{`${timeOf(item.start, zone)}–${timeOf(item.end, zone)}`}</Text>
            <Text lineClamp={2} wordBreak="break-word">
              {title}
            </Text>
          </Stack>
          <Badge css={badge({ variant: item.platform })}>{PLATFORM_NAMES[item.platform]}</Badge>
        </HStack>
        {item.account_addresses.length > 0 && (
          <Text fontSize="sm" color="fg.muted" wordBreak="break-word">
            {item.account_addresses.map((a) => boundedText(a)).join(', ')}
          </Text>
        )}
        <HStack gap="2" flexWrap="wrap">
          {item.marked_for_recording && (
            <Badge colorPalette="blue">Marked for recording (recording arrives in a later version)</Badge>
          )}
          {item.rule && <Badge colorPalette="gray">{RULE_NAMES[item.rule]}</Badge>}
          {item.skipped && <Badge colorPalette="gray">Skipped</Badge>}
        </HStack>
        <HStack gap="2" flexWrap="wrap">
          <Button
            type="button"
            size="sm"
            disabled={!item.join_available || join.isPending}
            aria-label={`Join ${label}`}
            onClick={() => run(join.mutateAsync(item.id))}
          >
            Join
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={mark.isPending}
            aria-label={`${markWord} ${label}${item.marked_for_recording ? '' : ' for recording'}`}
            onClick={() => run(mark.mutateAsync({ meetingId: item.id, value: !item.marked_for_recording }))}
          >
            {markWord}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={skip.isPending}
            aria-label={`${skipWord} ${label}`}
            onClick={() => run(skip.mutateAsync({ meetingId: item.id, value: !item.skipped }))}
          >
            {skipWord}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            aria-label={`Rule for ${label}`}
            onClick={() => setRuleOpen(true)}
          >
            Rule
          </Button>
          {ruleOpen && <RuleDialog meetingId={item.id} meetingTitle={item.title} onClose={() => setRuleOpen(false)} />}
        </HStack>
      </Card.Body>
    </Card.Root>
  )
}

/**
 * The agenda: meetings from the chosen day (today unless `?day=` in `page` names another) and the
 * 14 days after it, grouped by local day. The core refreshes it through events; nothing here keeps a
 * title anywhere but on screen.
 */
export default function AgendaPage({
  page,
  onNavigate,
  zone = localZone(),
}: {
  /** The page path, with its query: `/agenda` or `/agenda?day=YYYY-MM-DD`. */
  page: string
  onNavigate: (page: string) => void
  /** The user's time zone; the system's unless a test says otherwise. */
  zone?: string
}) {
  // Read again every minute, so that the page moves on at midnight.
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 60_000)
    return () => clearInterval(timer)
  }, [])
  const today = dayKey(now, zone)
  const day = parseDay(page, today)
  const range = {
    from: startOfDay(day, zone).toISOString(),
    to: startOfDay(addDays(day, WINDOW_DAYS), zone).toISOString(),
  }
  const agenda = useAgenda(range)
  const accounts = useAccounts()
  const [problem, setProblem] = useState<string | null>(null)
  const goto = (target: string) => onNavigate(target === today ? '/agenda' : `/agenda?day=${target}`)

  const attention = (accounts.data?.accounts ?? []).filter((a) => a.state !== 'working')
  const groups = groupByLocalDay(agenda.data?.items ?? [], zone)
  const noAccounts = accounts.data !== undefined && accounts.data.accounts.length === 0

  return (
    <Stack gap="4">
      <Heading as="h2" size="xl">
        Agenda
      </Heading>
      <HStack as="nav" aria-label="Agenda period" gap="2">
        <Button type="button" size="sm" variant="outline" onClick={() => goto(addDays(day, -WINDOW_DAYS))}>
          Earlier
        </Button>
        <Button type="button" size="sm" variant="outline" disabled={day === today} onClick={() => goto(today)}>
          Today
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={() => goto(addDays(day, WINDOW_DAYS))}>
          Later
        </Button>
      </HStack>
      {attention.map((account) => (
        <StateAlert
          key={account.id}
          state={account.state}
          role="alert"
          action={
            <Button type="button" size="sm" alignSelf="flex-start" onClick={() => onNavigate(CALENDARS_PAGE)}>
              {account.state === 'needsReconnect' ? 'Reconnect' : 'Calendar accounts'}
            </Button>
          }
        >
          {`${boundedText(account.address)}: ${account.state_text}`}
        </StateAlert>
      ))}
      {problem && (
        <Banner role="alert" status="error">
          {problem}
        </Banner>
      )}
      {agenda.error && (
        <Banner role="alert" status="error">
          {messageOf(agenda.error)}
        </Banner>
      )}
      {noAccounts && (
        <Stack gap="2" alignItems="flex-start">
          <Text>No calendar account is connected.</Text>
          <Button type="button" onClick={() => onNavigate(CALENDARS_PAGE)}>
            Connect a calendar
          </Button>
        </Stack>
      )}
      {!agenda.data && !agenda.error && <Text>Loading the agenda…</Text>}
      {agenda.data && groups.length === 0 && !noAccounts && <Text>No meetings in this period.</Text>}
      {groups.map((group) => (
        <Stack key={group.day} as="section" gap="2" aria-label={dayHeading(group.day, today, zone)}>
          <Heading as="h3" size="md">
            {dayHeading(group.day, today, zone)}
          </Heading>
          <Stack as="ul" gap="2" listStyleType="none" m="0" p="0">
            {group.items.map((item) => (
              <Meeting key={item.id} item={item} zone={zone} onProblem={setProblem} />
            ))}
          </Stack>
        </Stack>
      ))}
    </Stack>
  )
}
