import { describe, expect, it } from 'vitest'
import { boundedText } from './text'

describe('boundedText', () => {
  it('keeps plain text and cuts by code points', () => {
    expect(boundedText('Planning')).toBe('Planning')
    expect(boundedText('😀'.repeat(300), 10)).toBe(`${'😀'.repeat(9)}…`)
  })

  it.each([
    ['a bidi override', 'a\u202Eb\u202Cc', 'abc'],
    ['an isolate', 'a\u2066b\u2069c', 'abc'],
    ['a zero-width space and joiner', 'a\u200Bb\u200Dc', 'abc'],
    ['a BOM', '\uFEFFabc', 'abc'],
    ['BEL, and turns line breaks into one space', 'a\u0007b\nc\r\td', 'ab c d'],
    ['a lone high surrogate', 'a\uD800b', 'ab'],
    ['a lone low surrogate', 'a\uDC00b', 'ab'],
  ])('removes %s', (_, input, expected) => {
    expect(boundedText(input)).toBe(expected)
  })

  it('keeps a valid surrogate pair', () => {
    expect(boundedText('a😀b')).toBe('a😀b')
  })

  it('strips before it bounds', () => {
    expect(boundedText(`\u200B${'x'.repeat(10)}`, 10)).toBe('xxxxxxxxxx')
  })
})
