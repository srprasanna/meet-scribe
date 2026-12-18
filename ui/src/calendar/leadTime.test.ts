import { leadTimeSchema } from './leadTime'

describe('leadTimeSchema', () => {
  it.each(['-1', '61', '2.5', '', ' ', '1e1', '2abc', '0x5', '+5', '１０'])('refuses %j', (text) => {
    expect(leadTimeSchema.safeParse(text).success).toBe(false)
  })

  it.each([
    ['0', 0],
    ['2', 2],
    ['10', 10],
    ['60', 60],
    [' 7 ', 7],
    ['05', 5],
  ])('accepts %j as %i', (text, minutes) => {
    expect(leadTimeSchema.parse(text)).toBe(minutes)
  })
})
