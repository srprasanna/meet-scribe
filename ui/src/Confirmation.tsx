import { Button, HStack } from '@chakra-ui/react'
import { useRef, type ReactNode } from 'react'
import {
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogRoot,
  DialogTitle,
} from './components/ui/dialog'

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
  const cancelRef = useRef<HTMLButtonElement>(null)
  return (
    <DialogRoot
      open
      role="alertdialog"
      lazyMount
      closeOnInteractOutside={false}
      initialFocusEl={() => cancelRef.current}
      onOpenChange={(event) => !event.open && onCancel()}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription asChild>
            <div>{children}</div>
          </DialogDescription>
        </DialogBody>
        <DialogFooter>
          <HStack gap="2">
            {/* Focused, so that a key pressed by habit changes nothing. `initialFocusEl` focuses it in
                the app; `autoFocus` is set too because the dialog's focus step depends on layout, which
                jsdom (the tests) does not have, so there only `autoFocus` puts focus on Cancel. */}
            <Button type="button" autoFocus ref={cancelRef} onClick={onCancel}>
              Cancel
            </Button>
            <Button type="button" colorPalette="red" disabled={disabled} onClick={onConfirm}>
              {action}
            </Button>
          </HStack>
        </DialogFooter>
      </DialogContent>
    </DialogRoot>
  )
}
