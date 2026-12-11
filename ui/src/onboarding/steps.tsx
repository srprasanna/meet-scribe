import type { JSX } from 'react'

/**
 * What each setup step shows, by the step's id in `scribe.core.onboarding`. A later change adds a
 * step in both places: its `OnboardingStep` there, and its name and component here. A step with no
 * component here is passed over, so the core can be ahead of the UI.
 *
 * A component calls `done` once the user has made their choice, which records the step as done. The
 * flow itself offers Skip and Leave setup.
 */
export type StepProps = { done: () => void }

export const STEP_NAMES: Record<string, string> = {}

export const STEP_COMPONENTS: Record<string, (props: StepProps) => JSX.Element> = {}
