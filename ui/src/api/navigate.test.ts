import { parseNavigateTarget } from './navigate'

test('a plain page is followed', () => {
  expect(parseNavigateTarget('/settings/updates')).toEqual({ page: '/settings/updates', install: false })
})

test('install=1 asks for the install flow', () => {
  expect(parseNavigateTarget('/settings/updates?install=1')).toEqual({ page: '/settings/updates', install: true })
})

test.each(['https://x', '//x', '/a?install=2', '/a?x=1', '/a?install=1&x=1', '/a?install=1?x', '?install=1', '/' + 'a'.repeat(200), 5, null, undefined, {}])(
  'is ignored: %s',
  (raw) => {
    expect(parseNavigateTarget(raw)).toBeNull()
  },
)
