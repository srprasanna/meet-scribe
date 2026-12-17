import { Stack } from '@chakra-ui/react'
import AutoCheck from '../updates/AutoCheck'
import UpdatePanel from '../updates/UpdatePanel'

export default function UpdatesPage() {
  return (
    <Stack gap="4">
      <AutoCheck />
      <UpdatePanel />
    </Stack>
  )
}
