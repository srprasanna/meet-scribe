import { useEffect, useRef, useState } from 'react'
import { Stack } from '@chakra-ui/react'
import { autostart } from './api/shell'
import { Alert } from './components/ui/alert'
import { Checkbox } from './components/ui/checkbox'

/** `enabled` is only ever what the OS has just answered; without it no state is claimed. */
type View = { enabled?: boolean; error?: string; busy?: boolean }

const readEntry = () => autostart.isEnabled().catch(() => undefined)

/** `onStart` says that the user asked for a change, and `onResult` whether it was made. */
export default function StartAtLogin({
  onStart,
  onResult,
}: {
  onStart?: () => void
  onResult?: (ok: boolean) => void
}) {
  const [view, setView] = useState<View>({})
  // Only the answer to the newest question is shown.
  const newest = useRef(0)
  const changing = useRef(false)
  const input = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const read = async () => {
      // A change reads the state itself once it is done.
      if (changing.current) return
      const asked = ++newest.current
      const enabled = await readEntry()
      if (asked !== newest.current) return
      setView(
        enabled === undefined ? { error: 'Could not check whether Meet Scribe starts when you sign in.' } : { enabled },
      )
    }
    void read()
    // The entry can be changed with the OS's own tools while the app is in the background.
    window.addEventListener('focus', read)
    return () => window.removeEventListener('focus', read)
  }, [])

  const change = async (wanted: boolean) => {
    changing.current = true
    newest.current++
    onStart?.()
    setView(({ enabled }) => ({ enabled, busy: true }))
    const accepted = await (wanted ? autostart.enable() : autostart.disable()).then(
      () => true,
      () => false,
    )
    const enabled = await readEntry()
    changing.current = false
    const ok = accepted && enabled === wanted
    // The Chakra checkbox's input is not controlled by React: put it back to what the OS answered.
    if (input.current && enabled !== undefined) input.current.checked = enabled
    setView({ enabled, error: ok ? undefined : `Could not turn start at login ${wanted ? 'on' : 'off'}.` })
    onResult?.(ok)
  }

  return (
    <Stack gap="2">
      {view.enabled !== undefined && (
        <Checkbox
          ref={input}
          checked={view.enabled}
          disabled={view.busy}
          onCheckedChange={(e) => void change(e.checked === true)}
        >
          Start Meet Scribe when you sign in
        </Checkbox>
      )}
      {view.error && (
        <Alert role="alert" status="error" bg="bg.banner" borderColor="border.banner" borderWidth="1px">
          {view.error}
        </Alert>
      )}
    </Stack>
  )
}
