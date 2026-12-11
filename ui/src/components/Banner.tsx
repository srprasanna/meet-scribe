import { useRecipe } from '@chakra-ui/react'
import { Alert, type AlertProps } from '@/components/ui/alert'
import { bannerRecipe } from '@/theme/system'

export type BannerProps = Omit<AlertProps, 'role' | 'status' | 'css'> & {
  /** `alert` for something that went wrong, `status` for news; said explicitly at every use. */
  role: 'alert' | 'status'
  status: 'info' | 'success' | 'warning' | 'error'
}

/** The status/alert banner every screen uses: an `Alert` styled by the theme's `banner` recipe. */
export function Banner({ role, status, ...rest }: BannerProps) {
  const banner = useRecipe({ recipe: bannerRecipe })
  return <Alert role={role} status={status} css={banner({ status })} {...rest} />
}
