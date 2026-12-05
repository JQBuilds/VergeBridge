import { Alert, CircularProgress, Stack } from '@mui/material'
import { useTranslation } from 'react-i18next'

import { BasePage } from '@/components/base'
import { HostkeyDialog } from '@/components/reverse-proxy/hostkey-dialog'
import { ReverseProxyWorkspace } from '@/components/reverse-proxy/workspace'
import { showNotice } from '@/services/notice-service'
import { useReverseProxyState } from '@/services/reverse-proxy'

export default function ReverseProxyPage() {
  const { t } = useTranslation()
  const { data, error, mutate } = useReverseProxyState()

  return (
    <BasePage title={t('layout.components.navigation.tabs.reverseProxy')}>
      <Stack spacing={1.5}>
        {error && (
          <Alert severity="error">
            {t('settings.reverseProxy.feedback.unavailable', {
              error: String(error),
            })}
          </Alert>
        )}
        {!data && !error && (
          <CircularProgress
            size={24}
            aria-label={t('settings.reverseProxy.feedback.loading')}
          />
        )}
        {data && (
          <ReverseProxyWorkspace
            snapshot={data}
            refresh={() => mutate()}
            unavailable={Boolean(error)}
          />
        )}
        <HostkeyDialog
          pending={data?.pendingHostKey}
          refresh={() => mutate()}
          onError={showNotice.error}
        />
      </Stack>
    </BasePage>
  )
}
