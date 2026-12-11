import { useId, type ReactNode } from 'react'

type Props = {
  title: string
  action: string
  disabled: boolean
  onConfirm: () => void
  onCancel: () => void
  children: ReactNode
}

/** Asks before something that cannot be undone. */
export default function Confirmation({ title, action, disabled, onConfirm, onCancel, children }: Props) {
  const id = useId()
  return (
    <div
      role="alertdialog"
      aria-labelledby={`${id}title`}
      aria-describedby={`${id}text`}
      onKeyDown={(event) => event.key === 'Escape' && onCancel()}
    >
      <p id={`${id}title`}>
        <strong>{title}</strong>
      </p>
      <div id={`${id}text`}>{children}</div>
      <p>
        {/* Focused, so that a key pressed by habit changes nothing. */}
        <button type="button" autoFocus onClick={onCancel}>
          Cancel
        </button>{' '}
        <button type="button" disabled={disabled} onClick={onConfirm}>
          {action}
        </button>
      </p>
    </div>
  )
}
