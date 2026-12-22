import { Button, Stack, Text } from '@chakra-ui/react'

/**
 * Quiet help for a built-in Google sign-in that did not return: Google shows its errors in the
 * browser and may never send one back, so the app cannot tell which happened.
 */
export default function GoogleSignInHelp({ onUseOwn }: { onUseOwn: () => void }) {
  return (
    <Stack gap="2" color="fg.muted" textStyle="sm">
      <Text fontWeight="medium">Seeing an error from Google?</Text>
      <Text>
        Meet Scribe's shared registration may be full or blocked. You can connect with your own app registration
        instead.
      </Text>
      <Button type="button" variant="outline" size="sm" alignSelf="flex-start" onClick={onUseOwn}>
        Use my own app registration
      </Button>
    </Stack>
  )
}
