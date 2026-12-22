import { Button, HStack } from '@chakra-ui/react'
import { useRef, useState } from 'react'
import {
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogRoot,
  DialogTitle,
} from '@/components/ui/dialog'

/** Says what Google may show for an unverified registration, before anything is sent. */
export default function UnverifiedAppDialog({ onCancel, onContinue }: { onCancel: () => void; onContinue: () => void }) {
  const cancelRef = useRef<HTMLButtonElement>(null)
  // Read while first rendering, before Cancel takes the focus. The dialog's own record of what had
  // the focus is made after that, so without this the focus would be lost when it closes.
  const [opener] = useState(() => (document.activeElement instanceof HTMLElement ? document.activeElement : null))
  return (
    <DialogRoot
      open
      lazyMount
      closeOnInteractOutside={false}
      initialFocusEl={() => cancelRef.current}
      finalFocusEl={() => opener}
      onOpenChange={(event) => !event.open && onCancel()}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Before you sign in to Google</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            Google may show "Google hasn't verified this app", because Meet Scribe's registration is not yet verified.
            Meet Scribe asks only to read your calendar and your name and email address: it cannot change anything. To
            continue, choose Advanced on that page, then the link to go to Meet Scribe.
          </DialogDescription>
        </DialogBody>
        <DialogFooter>
          <HStack gap="2">
            {/* `autoFocus` as well as `initialFocusEl`: see Confirmation. */}
            <Button type="button" variant="outline" autoFocus ref={cancelRef} onClick={onCancel}>
              Cancel
            </Button>
            <Button type="button" colorPalette="blue" onClick={onContinue}>
              Continue
            </Button>
          </HStack>
        </DialogFooter>
      </DialogContent>
    </DialogRoot>
  )
}
