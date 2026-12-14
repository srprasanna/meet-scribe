import { Stack, Text } from '@chakra-ui/react'
import { Checkbox } from '@/components/ui/checkbox'
import { useCheckboxSync } from '../components/useCheckboxSync'
import { CoreApiError } from '../api/query-client'
import { useNotificationSettings, useSetNotificationCategory } from './queries'

/** The core's own words when it gave them, otherwise the fallback. */
function detailOf(error: Error, fallback: string) {
  return error instanceof CoreApiError ? error.detail : fallback
}

function CategorySwitch({ id, label, enabled }: { id: string; label: string; enabled: boolean }) {
  const save = useSetNotificationCategory()
  const input = useCheckboxSync()
  return (
    <Stack gap="1">
      <Checkbox
        ref={input.ref}
        checked={enabled}
        disabled={save.isPending}
        onCheckedChange={(e) =>
          save.mutate(
            { category: id, enabled: e.checked === true },
            // Put the checkbox back to what the core has saved.
            { onError: () => input.sync(enabled) },
          )
        }
      >
        {label}
      </Checkbox>
      {save.error && <Text role="alert">{detailOf(save.error, 'Could not save this choice.')}</Text>}
    </Stack>
  )
}

/** Which kinds of notification Meet Scribe may show. What is shown is what the core says. */
export default function NotificationSettings() {
  const settings = useNotificationSettings()
  return (
    <Stack gap="2" my="3">
      <Text fontWeight="semibold">Notifications</Text>
      {settings.data?.categories.map((c) => (
        <CategorySwitch key={c.id} id={c.id} label={c.label} enabled={c.enabled} />
      ))}
      {settings.error && <Text role="alert">{detailOf(settings.error, 'Could not read this setting.')}</Text>}
    </Stack>
  )
}
