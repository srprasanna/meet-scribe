import { ChakraProvider } from '@chakra-ui/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, type RenderOptions } from '@testing-library/react'
import type { ReactElement, ReactNode } from 'react'
import { system } from './theme/system'

export { resetUpdatesStore } from './updates/store'

/**
 * Renders with the app's design system and a fresh query cache (no retries, so failures show
 * at once). Use this instead of `render` for any component using Chakra or TanStack Query.
 */
export function renderWithProviders(ui: ReactElement, options?: Omit<RenderOptions, 'wrapper'>) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  function TestProviders({ children }: { children: ReactNode }) {
    return (
      <ChakraProvider value={system}>
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
      </ChakraProvider>
    )
  }
  return { queryClient, ...render(ui, { wrapper: TestProviders, ...options }) }
}
