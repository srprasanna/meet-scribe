import { Button } from '@chakra-ui/react'
import { render, screen } from '@testing-library/react'
import { renderWithProviders } from '@/test-utils'
import { AppProvider } from './AppProvider'

test('Chakra components render through the test helper', () => {
  renderWithProviders(<Button>Save</Button>)
  expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument()
})

test('the app provider renders its children', () => {
  render(
    <AppProvider>
      <p>inside</p>
    </AppProvider>,
  )
  expect(screen.getByText('inside')).toBeInTheDocument()
})
