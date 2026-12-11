import { Code, Heading, Stack, Text } from '@chakra-ui/react'
import { useEffect, useState } from 'react'
import { useCore } from '../api/client'
import type { components } from '../api/schema'
import { Alert } from '../components/ui/alert'
import DataControls from './DataControls'

type DataInfo = components['schemas']['DataInfo']

const titles: Record<Exclude<DataInfo['state'], 'ok'>, string> = {
  unwritable: 'Your data folder cannot be used',
  newer: 'Update Meet Scribe to use your data',
  damaged: 'Your data is damaged',
  upgradeFailed: 'Your data could not be upgraded',
}

/**
 * `heading` is the level that fits where the page is shown. With `manage`, usable data can be backed
 * up, restored and deleted here; data that cannot be used always offers what may help.
 */
export default function DataPage({
  heading: level = 'h2',
  manage = false,
}: {
  heading?: 'h2' | 'h4'
  manage?: boolean
}) {
  const core = useCore()
  const [info, setInfo] = useState<DataInfo | 'failed'>()

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      const result = await core.GET('/data').catch(() => undefined)
      if (!cancelled) setInfo(result?.data ?? 'failed')
    })()
    return () => {
      cancelled = true
    }
  }, [core])

  if (!info) return null
  if (info === 'failed') {
    return (
      <Alert role="alert" status="error" bg="bg.banner" borderColor="border.banner" borderWidth="1px">
        Could not find out the state of your data.
      </Alert>
    )
  }
  if (info.state === 'ok') {
    return (
      <Stack as="section" gap="2">
        <Heading as={level} size={level === 'h2' ? 'xl' : 'md'}>
          Your data
        </Heading>
        <Text>
          Kept on this computer in <Code>{info.folder}</Code>
        </Text>
        {manage && <DataControls canBackUp />}
      </Stack>
    )
  }
  return (
    <>
      <Alert role="alert" status="error" bg="bg.banner" borderColor="border.banner" borderWidth="1px" mb="4">
        <Stack gap="2">
          <Heading as={level} size={level === 'h2' ? 'xl' : 'md'}>
            {titles[info.state]}
          </Heading>
          <Text>{info.problem}</Text>
          {info.folder && (
            <Text>
              Data folder: <Code>{info.folder}</Code>
            </Text>
          )}
        </Stack>
      </Alert>
      <DataControls canBackUp={false} />
    </>
  )
}
