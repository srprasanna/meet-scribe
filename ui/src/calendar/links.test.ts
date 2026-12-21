/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { SETUP_GUIDE_URL } from './links'

const here = dirname(fileURLToPath(import.meta.url))
const CORE_LINKS = resolve(here, '../../../src/scribe/core/calendar_links.py')

describe('SETUP_GUIDE_URL', () => {
  it('is the exact documented address', () => {
    expect(SETUP_GUIDE_URL).toBe(
      'https://github.com/srprasanna/meet-scribe/blob/main/docs/calendar-setup.md',
    )
  })

  it('is an https address on github.com', () => {
    const url = new URL(SETUP_GUIDE_URL)
    expect(url.protocol).toBe('https:')
    expect(url.hostname).toBe('github.com')
  })

  it('equals the core constant', () => {
    const source = readFileSync(CORE_LINKS, 'utf8')
    const match = /SETUP_GUIDE_URL\s*(?::[^=]+)?=\s*\(?\s*"([^"]+)"/.exec(source)
    expect(match).not.toBeNull()
    expect(SETUP_GUIDE_URL).toBe(match?.[1])
  })
})
