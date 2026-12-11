import { useQuery } from '@tanstack/react-query'
import { screen } from '@testing-library/react'
import { renderWithProviders } from '@/test-utils'
import { CoreApiError, orThrow } from './query-client'

const ok = (status = 200) => new Response(null, { status })

test('orThrow returns data from a successful response', () => {
  expect(orThrow({ data: { a: 1 }, response: ok() })).toEqual({ a: 1 })
})

test("orThrow turns the core's error into a CoreApiError", () => {
  const error = { code: 'data-unavailable', detail: 'Data cannot be used', missing: [] }
  expect(() => orThrow({ error, response: ok(409) })).toThrow(CoreApiError)
  try {
    orThrow({ error, response: ok(409) })
  } catch (e) {
    expect(e).toMatchObject({ code: 'data-unavailable', detail: 'Data cannot be used' })
  }
})

test('orThrow fails on an error response that is not in the core error form', () => {
  expect(() => orThrow({ error: 'boom', response: ok(500) })).toThrow('status 500')
})

function Greeting() {
  const { data } = useQuery({ queryKey: ['greeting'], queryFn: async () => 'hello' })
  return <p>{data ?? 'loading'}</p>
}

test('components can use queries through the test helper', async () => {
  renderWithProviders(<Greeting />)
  expect(await screen.findByText('hello')).toBeInTheDocument()
})
