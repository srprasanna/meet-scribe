import { Badge, Button, Card, HStack, Stack, Text } from '@chakra-ui/react'
import { useState } from 'react'
import { Field } from '@/components/ui/field'
import { NativeSelectField, NativeSelectRoot } from '@/components/ui/native-select'
import { Banner } from '../components/Banner'
import type { components } from '../api/schema'
import { useCreateRule, useDeleteRule, useRules } from './queries'
import { boundedText, messageOf } from './text'

type Rule = components['schemas']['RuleInfo']
type RuleAction = components['schemas']['RuleAction']

const RULE_NAMES: Record<RuleAction, string> = {
  always: 'Always remind',
  never: 'Never remind',
  auto_record: 'Auto-mark for recording',
}

/** Auto-record only ever marks a meeting; the words say so wherever it is offered. */
const AUTO_RECORD_NOTE = 'only marks the meeting for recording for now; recording arrives in a later version'

const SCOPE_NAMES = { series: 'Meeting series', organiser: 'Organiser' } as const
const FALLBACK = { series: 'a meeting series', organiser: 'an organiser' } as const

const OPTIONS = [
  { value: 'always', label: RULE_NAMES.always },
  { value: 'never', label: RULE_NAMES.never },
  { value: 'auto_record', label: `${RULE_NAMES.auto_record} (only marks, recording comes later)` },
]

function RuleRow({ rule }: { rule: Rule }) {
  const create = useCreateRule()
  const remove = useDeleteRule()
  const [action, setAction] = useState<RuleAction | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  // A label comes from a vendor and has no length limit: bounded plain text.
  const label = rule.label === null ? FALLBACK[rule.scope] : boundedText(rule.label) || FALLBACK[rule.scope]
  const name = boundedText(label, 60)
  const busy = create.isPending || remove.isPending
  const editing = action !== null

  const change = () => {
    if (action === null || action === rule.action || busy) return
    setProblem(null)
    // The rule's own key replaces the rule in one request; it is sent, never shown.
    create.mutateAsync({ scope: rule.scope, key: rule.key, action }).then(
      () => setAction(null),
      (error: unknown) => setProblem(messageOf(error)),
    )
  }
  const drop = () => {
    if (busy) return
    setProblem(null)
    remove.mutateAsync(rule.id).catch((error: unknown) => setProblem(messageOf(error)))
  }

  return (
    <Card.Root as="li" variant="outline">
      <Card.Body gap="2">
        <HStack justifyContent="space-between" alignItems="flex-start" flexWrap="wrap">
          <Stack gap="0" minW="0">
            <Text fontSize="sm" color="fg.muted">
              {SCOPE_NAMES[rule.scope]}
            </Text>
            <Text wordBreak="break-word">{label}</Text>
          </Stack>
          <Badge colorPalette={rule.action === 'never' ? 'gray' : 'blue'}>{RULE_NAMES[rule.action]}</Badge>
        </HStack>
        {rule.action === 'auto_record' && <Text fontSize="sm">This rule {AUTO_RECORD_NOTE}.</Text>}
        {editing && (
          <Field label={`New action for ${name}`}>
            <NativeSelectRoot size="sm" maxW="md" disabled={busy}>
              <NativeSelectField
                aria-label={`New action for ${name}`}
                value={action}
                items={OPTIONS}
                onChange={(event) => setAction(event.target.value as RuleAction)}
              />
            </NativeSelectRoot>
          </Field>
        )}
        {problem && (
          <Banner role="alert" status="error">
            {problem}
          </Banner>
        )}
        <HStack gap="2" flexWrap="wrap">
          {editing ? (
            <>
              <Button
                type="button"
                size="sm"
                colorPalette="blue"
                disabled={busy || action === rule.action}
                aria-label={`Save change for ${name}`}
                onClick={change}
              >
                Save
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                aria-label={`Cancel change for ${name}`}
                onClick={() => {
                  setAction(null)
                  setProblem(null)
                }}
              >
                Cancel
              </Button>
            </>
          ) : (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              aria-label={`Change rule for ${name}`}
              onClick={() => setAction(rule.action)}
            >
              Change
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy}
            aria-label={`Remove rule for ${name}`}
            onClick={drop}
          >
            Remove
          </Button>
        </HStack>
      </Card.Body>
    </Card.Root>
  )
}

/** The reminder rules: which meetings each matches and what it does. Keys are never shown. */
export default function RulesList() {
  const rules = useRules()
  if (!rules.data) {
    return rules.error ? (
      <Banner role="alert" status="error">
        {messageOf(rules.error)}
      </Banner>
    ) : (
      <Text>Loading the rules…</Text>
    )
  }
  if (rules.data.rules.length === 0) {
    return <Text>No rules yet. Make one from a meeting in the agenda with its Rule button.</Text>
  }
  return (
    <Stack as="ul" gap="2" listStyleType="none" m="0" p="0">
      {rules.data.rules.map((rule) => (
        <RuleRow key={rule.id} rule={rule} />
      ))}
    </Stack>
  )
}
