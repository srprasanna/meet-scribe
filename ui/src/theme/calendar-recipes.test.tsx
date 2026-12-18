import { Alert, Badge, Box, useRecipe } from '@chakra-ui/react'
import { screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { renderWithProviders } from '@/test-utils'
import { platformBadgeRecipe, stateAlertRecipe, system } from './system'

const PLATFORMS = ['teams', 'meet', 'zoom', 'webex', 'other', 'none'] as const
const STATES = [
  'working',
  'needsReconnect',
  'adminApprovalNeeded',
  'blocked',
  'unreachable',
] as const

function Samples() {
  const badge = useRecipe({ recipe: platformBadgeRecipe })
  const alert = useRecipe({ recipe: stateAlertRecipe })
  return (
    <>
      {PLATFORMS.map((p) => (
        <Badge key={p} data-testid={`badge-${p}`} css={badge({ variant: p })}>
          {p}
        </Badge>
      ))}
      {STATES.map((s) => (
        <Alert.Root key={s} data-testid={`alert-${s}`} css={alert({ variant: s })}>
          <Alert.Description>{s}</Alert.Description>
        </Alert.Root>
      ))}
    </>
  )
}

describe.each(['light', 'dark'])('calendar recipes (%s)', (mode) => {
  it('renders every platformBadge and stateAlert variant', () => {
    renderWithProviders(
      <Box className={mode}>
        <Samples />
      </Box>,
    )
    for (const p of PLATFORMS) expect(screen.getByText(p)).toBeInTheDocument()
    for (const s of STATES) expect(screen.getByText(s)).toBeInTheDocument()
  })
})

describe('recipe definitions', () => {
  it('are registered in the system', () => {
    expect(system._config.theme?.recipes).toMatchObject({
      platformBadge: platformBadgeRecipe,
      stateAlert: stateAlertRecipe,
    })
  })

  it('declare exactly the expected variants', () => {
    expect(Object.keys(platformBadgeRecipe.variants?.variant ?? {}).sort()).toEqual(
      [...PLATFORMS].sort(),
    )
    expect(Object.keys(stateAlertRecipe.variants?.variant ?? {}).sort()).toEqual([...STATES].sort())
  })

  it('give each variant its own styling', () => {
    const styles = (r: { variants?: { variant?: object } }) =>
      Object.values(r.variants?.variant ?? {}).map((v) => JSON.stringify(v))
    expect(new Set(styles(platformBadgeRecipe)).size).toBe(PLATFORMS.length)
    expect(new Set(styles(stateAlertRecipe)).size).toBe(STATES.length)
  })

  it('use no hard-coded colours or pixel values (1px is the border-width token)', () => {
    const all = JSON.stringify([platformBadgeRecipe, stateAlertRecipe])
    expect(all).not.toMatch(/#[0-9a-fA-F]{3,8}|\b(?:[2-9]|\d{2,})px|rgb\(|hsl\(/)
  })
})
