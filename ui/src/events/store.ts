import { create } from 'zustand'

/** Whether the event stream from the core is flowing. The only state here; events never write into stores. */
export const useEventsStore = create<{ connection: 'live' | 'reconnecting' }>(() => ({ connection: 'reconnecting' }))
