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
})

/**
 * Badge naming a meeting's platform. Each variant picks a colour palette and uses its semantic
 * tokens, so it reads in light and dark mode; `none` is the quiet, unfilled badge.
 */
export const platformBadgeRecipe = defineRecipe({
  className: 'platform-badge',
  base: {
    bg: 'colorPalette.subtle',
    color: 'colorPalette.fg',
    borderWidth: '1px',
    borderColor: 'colorPalette.muted',
  },
  variants: {
    variant: {
      teams: { colorPalette: 'purple' },
      meet: { colorPalette: 'green' },
      zoom: { colorPalette: 'blue' },
      webex: { colorPalette: 'cyan' },
      other: { colorPalette: 'gray' },
      none: { colorPalette: 'gray', bg: 'transparent', color: 'fg.muted', borderStyle: 'dashed' },
    },
  },
})

/**
 * Alert for a calendar account's state (one variant per `AccountState` the API reports), coloured
 * by the severity of the state through semantic tokens.
 */
export const stateAlertRecipe = defineRecipe({
  className: 'state-alert',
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
    variant: {
      working: { colorPalette: 'green' },
      needsReconnect: { colorPalette: 'orange' },
      adminApprovalNeeded: { colorPalette: 'yellow' },
      blocked: { colorPalette: 'red' },
      unreachable: { colorPalette: 'gray' },
    },
  },
})

/**
 * The app's design system: the single place for colour, typography and spacing tokens and
 * component recipes. Components use tokens and semantic tokens from here, never raw values.
 */
const config = defineConfig({
  theme: {
    tokens: {},
    semanticTokens: {},
    recipes: {
      banner: bannerRecipe,
      platformBadge: platformBadgeRecipe,
      stateAlert: stateAlertRecipe,
    },
  },
})

export const system = createSystem(defaultConfig, config)
