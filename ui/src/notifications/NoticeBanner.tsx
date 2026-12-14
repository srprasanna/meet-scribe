import { Button, HStack, Stack, Text } from '@chakra-ui/react'
import { Banner } from '../components/Banner'
import { useDismissNotice, useNotices, useRunNoticeAction } from './queries'

/** The notices the core could not show as a system notification. Nothing is shown when there are none. */
export default function NoticeBanner() {
  const notices = useNotices().data ?? []
  const dismiss = useDismissNotice()
  const run = useRunNoticeAction()
  return (
    <>
      {notices.map((notice) => (
        <Banner key={notice.id} role="status" status="info" mb="4">
          <Stack gap="2" align="flex-start">
            <Text fontWeight="semibold">{notice.title}</Text>
            <Text>{notice.body}</Text>
            <HStack gap="2">
              {notice.actions.map((action) => (
                <Button
                  key={action.id}
                  type="button"
                  onClick={() => run.mutate({ noticeId: notice.id, actionId: action.id })}
                >
                  {action.label}
                </Button>
              ))}
              <Button type="button" onClick={() => dismiss.mutate(notice.id)}>
                Dismiss
              </Button>
            </HStack>
          </Stack>
        </Banner>
      ))}
    </>
  )
}
