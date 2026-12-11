import { createSystem, defaultConfig, defineConfig, defineRecipe } from '@chakra-ui/react'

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
    semanticTokens: {
      colors: {
        // Status/alert banner surface and edge, shared by every screen's banner.
        'bg.banner': { value: { _light: '{colors.orange.50}', _dark: '{colors.orange.950}' } },
        'border.banner': { value: { _light: '{colors.orange.300}', _dark: '{colors.orange.700}' } },
      },
    },
    recipes: {
      banner: defineRecipe({
        className: 'banner',
        base: {
          px: '3',
          py: '2',
          borderWidth: '1px',
          borderRadius: 'md',
          bg: 'bg.banner',
          borderColor: 'border.banner',
          color: 'fg',
        },
      }),
    },
  },
})

export const system = createSystem(defaultConfig, config)
