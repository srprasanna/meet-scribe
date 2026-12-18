import { Button, Code, HStack, Spinner, Stack, Text } from '@chakra-ui/react'
import { useRef } from 'react'
import {
  DialogBody,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogRoot,
  DialogTitle,
} from '@/components/ui/dialog'
import { Banner } from '../components/Banner'
import { useCancelSignIn, useSignInStatus } from './queries'
import SetupGuideButton from './SetupGuideButton'
import StateAlert, { type AccountState } from './StateAlert'
import { useSignInStore } from './store'

/** The address of a sign-in, held by the component that started it (never in a store). */
export type Launch = { url: string; opened: boolean }

type Failure = { text: string; state: AccountState | null; guide?: boolean }

/** Fixed words for each way a sign-in ends without an account (design D8); vendor text is never shown. */
const FAILURES: Record<string, Failure> = {
  admin_approval_needed: {
    state: 'adminApprovalNeeded',
    guide: true,
    text:
      'Administrator approval needed. An administrator of your organisation must approve this app before it ' +
      'can read your calendar. It asks for these permissions: Calendars.Read, User.Read and offline_access.',
  },
  blocked_by_policy: {
    state: 'blocked',
    text:
      "Blocked by Conditional Access. Your organisation's Conditional Access policy blocks this sign-in. " +
      'Ask your administrator.',
  },
  reconnect_needed: {
    state: 'needsReconnect',
    guide: true,
    text:
      'Reconnect needed. Access was revoked, or the sign-in expired. For a Google app left in Testing mode, ' +
      'Google ends sign-ins after 7 days. Reconnect to continue.',
  },
  vendor_unreachable: { state: 'unreachable', text: 'Could not reach the vendor. Try again in a moment.' },
  different_account: {
    state: null,
    text:
      'You signed in to a different account. Nothing was changed: sign in as the account you are reconnecting.',
  },
  sign_in_timeout: { state: null, text: 'Sign-in did not finish within 10 minutes. No account was added.' },
  sign_in_cancelled: { state: null, text: 'Sign-in was cancelled. No account was added.' },
  sign_in_failed: {
    state: null,
    text: 'Sign-in did not succeed. Check the app registration values, then try again.',
  },
}
const GENERIC = 'Sign-in did not succeed. No account was added.'

function failureOf(code: string | null, detail: string | null): Failure {
  // The code is an open string: an unknown one is told with the core's own text.
  return (code !== null && Object.hasOwn(FAILURES, code) ? FAILURES[code] : undefined) ?? {
    state: null,
    text: detail || GENERIC,
  }
}

/**
 * The sign-in in progress (its id is in `useSignInStore`): waiting with Cancel and, when the
 * browser did not open, the address to copy; then success or a failure in fixed words.
 */
export default function SignInDialog({ launch, onClose }: { launch: Launch | null; onClose: () => void }) {
  const sessionId = useSignInStore((s) => s.sessionId)
  const status = useSignInStatus(sessionId)
  const cancel = useCancelSignIn()
  const cancelRef = useRef<HTMLButtonElement>(null)
  if (sessionId === null) return null

  const unreadable = status.error !== null && status.error !== undefined
  const state = status.data?.state ?? 'waiting'
  // A status that cannot be read is not "waiting": it is told, and the session can be ended.
  const waiting = state === 'waiting' && !unreadable
  const stopWaiting = () => {
    void cancel.mutateAsync(sessionId).then(onClose, onClose)
  }
  const failure = state === 'failed' || state === 'cancelled' ? failureOf(status.data?.code ?? null, status.data?.detail ?? null) : null

  return (
    <DialogRoot
      open
      lazyMount
      closeOnInteractOutside={false}
      initialFocusEl={() => cancelRef.current}
      onOpenChange={(event) => {
        if (!event.open) (waiting || unreadable ? stopWaiting : onClose)()
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Sign in</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <Stack gap="3">
            {waiting && (
              <>
                <HStack gap="3">
                  <Spinner size="sm" />
                  <Text role="status">Waiting for you to finish signing in in your browser…</Text>
                </HStack>
                {launch && !launch.opened && (
                  <Stack gap="1">
                    <Text>
                      Your browser could not be opened. Copy this address into your browser to sign in:
                    </Text>
                    <Code userSelect="all" wordBreak="break-all" p="2">
                      {launch.url}
                    </Code>
                  </Stack>
                )}
              </>
            )}
            {unreadable && state === 'waiting' && (
              <Banner role="alert" status="error">
                Could not check the sign-in. If you finished signing in, look for the account in the list; if not,
                close this window and try again.
              </Banner>
            )}
            {state === 'done' && (
              <Banner role="status" status="success">
                Account connected. Its meetings are being fetched.
              </Banner>
            )}
            {failure &&
              (failure.state ? (
                <StateAlert state={failure.state} role="alert" action={failure.guide ? <SetupGuideButton /> : undefined}>
                  {failure.text}
                </StateAlert>
              ) : (
                <Banner role="alert" status="warning">
                  {failure.text}
                </Banner>
              ))}
          </Stack>
        </DialogBody>
        <DialogFooter>
          {waiting ? (
            <Button type="button" autoFocus ref={cancelRef} onClick={stopWaiting}>
              Cancel
            </Button>
          ) : unreadable && state === 'waiting' ? (
            <Button type="button" autoFocus ref={cancelRef} onClick={stopWaiting}>
              Close
            </Button>
          ) : (
            <Button type="button" autoFocus ref={cancelRef} onClick={onClose}>
              Close
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </DialogRoot>
  )
}
