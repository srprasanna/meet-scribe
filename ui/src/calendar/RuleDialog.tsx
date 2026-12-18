import { Button, Stack, Text } from '@chakra-ui/react'
import { useRef, useState } from 'react'
import {
  DialogBody,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogRoot,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field } from '@/components/ui/field'
import { NativeSelectField, NativeSelectRoot } from '@/components/ui/native-select'
import { Banner } from '../components/Banner'
import type { components } from '../api/schema'
import { useCreateMeetingRule } from './queries'
import { boundedText, messageOf } from './text'

type RuleScope = components['schemas']['RuleScope']
type RuleAction = components['schemas']['RuleAction']

const SCOPES = [
  { value: 'series', label: 'Meetings in this series' },
  { value: 'organiser', label: 'Meetings from this organiser' },
]
const ACTIONS = [
  { value: 'always', label: 'Always remind' },
  { value: 'never', label: 'Never remind' },
]

/**
 * Makes a rule for one meeting. The core finds the series or organiser the rule stands for, so the
 * dialog never sees a key. Auto-record is not in the action list: it has its own labelled button.
 * Closes when the rule is made; stays open with the core's text when it is not.
 */
export default function RuleDialog({
  meetingId,
  meetingTitle,
  onClose,
}: {
  meetingId: string
  meetingTitle: string
  onClose: () => void
}) {
  const create = useCreateMeetingRule(meetingId)
  const [scope, setScope] = useState<RuleScope>('series')
  const [action, setAction] = useState<'always' | 'never'>('always')
  const [problem, setProblem] = useState<string | null>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const title = boundedText(meetingTitle, 80)

  const submit = (chosen: RuleAction) => {
    if (create.isPending) return
    setProblem(null)
    create.mutateAsync({ scope, action: chosen }).then(onClose, (error: unknown) => setProblem(messageOf(error)))
  }

  return (
    <DialogRoot
      open
      lazyMount
      initialFocusEl={() => cancelRef.current}
      onOpenChange={(event) => {
        if (!event.open) onClose()
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Rule for {title}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <Stack gap="4">
            <Field label="Applies to">
              <NativeSelectRoot disabled={create.isPending}>
                <NativeSelectField
                  aria-label="Applies to"
                  value={scope}
                  items={SCOPES}
                  onChange={(event) => setScope(event.target.value as RuleScope)}
                />
              </NativeSelectRoot>
            </Field>
            <Field label="Action">
              <NativeSelectRoot disabled={create.isPending}>
                <NativeSelectField
                  aria-label="Action"
                  value={action}
                  items={ACTIONS}
                  onChange={(event) => setAction(event.target.value as 'always' | 'never')}
                />
              </NativeSelectRoot>
            </Field>
            <Stack gap="1" alignItems="flex-start">
              <Text>
                Auto-record only marks the meeting for recording for now. Recording arrives in a later version.
              </Text>
              <Button type="button" variant="outline" disabled={create.isPending} onClick={() => submit('auto_record')}>
                Auto-mark for recording (marks only, recording comes later)
              </Button>
            </Stack>
            {problem && (
              <Banner role="alert" status="error">
                {problem}
              </Banner>
            )}
          </Stack>
        </DialogBody>
        <DialogFooter>
          <Button type="button" variant="outline" ref={cancelRef} onClick={onClose}>
            Cancel
          </Button>
          <Button type="button" colorPalette="blue" disabled={create.isPending} onClick={() => submit(action)}>
            Save rule
          </Button>
        </DialogFooter>
      </DialogContent>
    </DialogRoot>
  )
}
