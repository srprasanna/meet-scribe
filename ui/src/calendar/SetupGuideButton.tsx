import { Button, Code, Stack, Text } from '@chakra-ui/react'
import { useState } from 'react'
import { CoreApiError } from '../api/query-client'
import { SETUP_GUIDE_URL } from './links'
import { useOpenSetupGuide } from './queries'
import { messageOf } from './text'

/**
 * Asks the core to open the setup guide in the system browser. The webview itself never
 * navigates (no link, no `window.open`); if the core cannot open it, the address is shown to copy.
 */
export default function SetupGuideButton() {
  const open = useOpenSetupGuide()
  const [problem, setProblem] = useState<{ code: string | null; text: string } | null>(null)
  const ask = () => {
    setProblem(null)
    open.mutateAsync().catch((error: unknown) =>
      setProblem({ code: error instanceof CoreApiError ? error.code : null, text: messageOf(error) }),
    )
  }
  return (
    <Stack gap="1" alignItems="flex-start">
      <Button type="button" size="sm" variant="outline" disabled={open.isPending} onClick={ask}>
        How to set up an app registration
      </Button>
      {problem?.code === 'open_failed' && (
        <Text fontSize="sm">
          The guide did not open. Copy this address into your browser: <Code userSelect="all">{SETUP_GUIDE_URL}</Code>
        </Text>
      )}
      {problem && problem.code !== 'open_failed' && <Text fontSize="sm">{problem.text}</Text>}
    </Stack>
  )
}
