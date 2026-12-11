import { useContext } from 'react'
import { CoreContext } from '../api/client'
import AutoCheck from '../updates/AutoCheck'
import UpdatePanel from '../updates/UpdatePanel'

export default function UpdatesPage() {
  const core = useContext(CoreContext)
  return (
    <>
      {core && <AutoCheck core={core} />}
      <UpdatePanel />
    </>
  )
}
