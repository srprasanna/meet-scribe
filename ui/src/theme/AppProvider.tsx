import { ChakraProvider } from '@chakra-ui/react'
import { ThemeProvider } from 'next-themes'
import type { ReactNode } from 'react'
import { system } from './system'

/** Wraps the whole app: Chakra's design system plus light/dark mode following the OS by default. */
export function AppProvider({ children }: { children: ReactNode }) {
  return (
    <ChakraProvider value={system}>
      <ThemeProvider attribute="class" disableTransitionOnChange defaultTheme="system" enableSystem>
        {children}
      </ThemeProvider>
    </ChakraProvider>
  )
}
