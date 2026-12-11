import { useEffect, useRef, useState } from 'react'
import { autostart } from './api/shell'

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
    setView({ enabled, error: ok ? undefined : `Could not turn start at login ${wanted ? 'on' : 'off'}.` })
    onResult?.(ok)
  }

  return (
    <>
      {view.enabled !== undefined && (
        <p>
          <label>
            <input
              type="checkbox"
              checked={view.enabled}
              disabled={view.busy}
              onChange={(event) => void change(event.target.checked)}
            />{' '}
            Start Meet Scribe when you sign in
          </label>
        </p>
      )}
      {view.error && <p role="alert">{view.error}</p>}
    </>
  )
}
