import { Alert, useRecipe } from '@chakra-ui/react'
import { bannerRecipe } from '@/theme/system'

export type BannerProps = Omit<Alert.RootProps, 'role' | 'status' | 'css'> & {
  /** `alert` for something that went wrong, `status` for news; said explicitly at every use. */
  role: 'alert' | 'status'
  status: 'info' | 'success' | 'warning' | 'error'
}

/**
 * The status/alert banner every screen uses: Chakra's `Alert` styled by the theme's `banner`
 * recipe. Built from the primitives so no empty title is rendered.
 */
export function Banner({ role, status, children, ...rest }: BannerProps) {
  const banner = useRecipe({ recipe: bannerRecipe })
  return (
    <Alert.Root role={role} status={status} css={banner({ status })} {...rest}>
      <Alert.Indicator />
      <Alert.Content>
        <Alert.Description>{children}</Alert.Description>
      </Alert.Content>
    </Alert.Root>
  )
}
