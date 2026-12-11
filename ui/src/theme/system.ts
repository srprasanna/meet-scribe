import { createSystem, defaultConfig, defineConfig, defineRecipe } from '@chakra-ui/react'

/**
 * Status/alert banner shared by every screen (applied by `components/Banner`). Its colours follow
 * the banner's status through `colorPalette`, so each status uses that palette's semantic tokens
 * (`subtle` surface, `muted` edge) in light and dark mode.
 */
export const bannerRecipe = defineRecipe({
  className: 'banner',
  base: {
    px: '3',
    py: '2',
    borderWidth: '1px',
    borderRadius: 'md',
    bg: 'colorPalette.subtle',
    borderColor: 'colorPalette.muted',
    color: 'fg',
  },
  variants: {
    status: {
      info: { colorPalette: 'blue' },
      success: { colorPalette: 'green' },
      warning: { colorPalette: 'orange' },
      error: { colorPalette: 'red' },
    },
  },
  defaultVariants: { status: 'info' },
})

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
    recipes: {
      banner: bannerRecipe,
    },
  },
})

export const system = createSystem(defaultConfig, config)
