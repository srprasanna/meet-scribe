import { create } from 'zustand'

/**
 * The sign-in in progress, shared by the onboarding step and the settings screen. It holds the
 * session id and nothing else: no address, registration value or token, and it is never persisted.
 */
export type SignInState = {
  sessionId: string | null
  open: (id: string) => void
  close: () => void
}

export const useSignInStore = create<SignInState>()((set) => ({
  sessionId: null,
  open: (id) => set({ sessionId: id }),
  close: () => set({ sessionId: null }),
}))
