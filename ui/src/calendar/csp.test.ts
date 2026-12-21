/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, it } from 'vitest'

const here = dirname(fileURLToPath(import.meta.url))
const conf = JSON.parse(readFileSync(resolve(here, '../../../src-tauri/tauri.conf.json'), 'utf8')) as {
  app: { security: { csp: string; devCsp: string } }
}

// The setup guide opens in the system browser through the core, so the webview's policy gains no
// host. These strings pin the values this change started from; a change to the CSP must edit them.
const CSP =
  "default-src 'self'; connect-src 'self' ipc: http://ipc.localhost http://127.0.0.1:*; img-src 'self' data: asset: http://asset.localhost; style-src 'self' 'unsafe-inline'"
const DEV_CSP =
  "default-src 'self'; connect-src 'self' ipc: http://ipc.localhost http://127.0.0.1:* ws://localhost:5173; img-src 'self' data:; style-src 'self' 'unsafe-inline'"

it('leaves the content security policy as it was, with no github.com', () => {
  expect(conf.app.security.csp).toBe(CSP)
  expect(conf.app.security.devCsp).toBe(DEV_CSP)
  expect(conf.app.security.csp).not.toContain('github.com')
  expect(conf.app.security.devCsp).not.toContain('github.com')
})
