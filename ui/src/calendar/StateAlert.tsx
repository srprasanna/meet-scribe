import { Alert, useRecipe } from '@chakra-ui/react'
import type { ReactNode } from 'react'
import { stateAlertRecipe } from '@/theme/system'
import type { components } from '../api/schema'

export type AccountState = components['schemas']['AccountState']

/** An account state (or a sign-in failure shown like one), coloured by the `stateAlert` recipe. */
export default function StateAlert({
  state,
  role,
  children,
  action,
}: {
  state: AccountState
  role: 'alert' | 'status'
  children: ReactNode
  action?: ReactNode
}) {
  const recipe = useRecipe({ recipe: stateAlertRecipe })
  return (
    <Alert.Root role={role} css={recipe({ variant: state })}>
      <Alert.Content gap="2">
        <Alert.Description>{children}</Alert.Description>
        {action}
      </Alert.Content>
    </Alert.Root>
  )
}
