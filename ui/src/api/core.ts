import { invoke } from '@tauri-apps/api/core'
import createClient from 'openapi-fetch'
import type { paths } from './schema'

export interface CoreEndpoint {
  baseUrl: string
  token: string
}

/** Asks the Tauri shell where the Python sidecar is listening. */
export async function getCoreEndpoint(): Promise<CoreEndpoint> {
  return invoke<CoreEndpoint>('core_endpoint')
}

/** Typed client for the sidecar's HTTP API. Types come from `pnpm gen:api`. */
export function createCoreClient(endpoint: CoreEndpoint) {
  return createClient<paths>({
    baseUrl: endpoint.baseUrl,
    headers: { Authorization: `Bearer ${endpoint.token}` },
  })
}
