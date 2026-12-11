import { useCallback, useRef } from 'react'

/**
 * The Chakra checkbox's hidden input is not controlled by React, so after a change that was not
 * made its tick stays where the user put it. Pass `ref` to the `Checkbox` and call `sync` with the
 * real value to put the input back.
 */
export function useCheckboxSync() {
  const ref = useRef<HTMLInputElement>(null)
  const sync = useCallback((value: boolean) => {
    if (ref.current) ref.current.checked = value
  }, [])
  return { ref, sync }
}
