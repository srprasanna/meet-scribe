import { useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { useCore } from '../api/client'
import { keysFor } from './invalidation'
import { useEventsStore } from './store'
import { startEventStream } from './stream'

/**
 * Follows the core's event stream for as long as the component using it is mounted. Events only mark
 * queries out of date so they refetch; nothing from an event is stored. After a (re)connection every
 * active query is refetched, because events may have been missed meanwhile.
 */
export function useCoreEvents(): void {
  const client = useCore()
  const queryClient = useQueryClient()
  useEffect(
    () =>
      startEventStream({
        client,
        onEvent: (event) => {
          for (const queryKey of keysFor(event)) void queryClient.invalidateQueries({ queryKey })
        },
        onConnected: () => void queryClient.invalidateQueries(),
        onState: (connection) => useEventsStore.setState({ connection }),
      }),
    [client, queryClient],
  )
}

/** Renders nothing; mounts `useCoreEvents` inside the query provider. */
export function CoreEventsListener() {
  useCoreEvents()
  return null
}
