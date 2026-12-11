import { createSystem, defaultConfig, defineConfig } from '@chakra-ui/react'

/**
 * The app's design system: the single place for colour, typography and spacing tokens and
 * component recipes. Components use tokens and semantic tokens from here, never raw values.
 */
const config = defineConfig({
  // Preflight (Chakra's global CSS reset) is off until the pre-Chakra screens from add-foundation
  // are migrated; with it on, their plain <button>/<input> elements lose all default styling.
  // Turn it on (delete this line) in the change that finishes that migration.
  preflight: false,
  theme: {
    tokens: {},
    semanticTokens: {},
  },
})

export const system = createSystem(defaultConfig, config)
