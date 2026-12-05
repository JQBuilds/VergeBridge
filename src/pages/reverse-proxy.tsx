import { Alert, Box, CircularProgress, Stack, alpha } from '@mui/material'
import { useTranslation } from 'react-i18next'

import { BasePage } from '@/components/base'
import { HostkeyDialog } from '@/components/reverse-proxy/hostkey-dialog'
import { ReverseProxyWorkspace } from '@/components/reverse-proxy/workspace'
import { showNotice } from '@/services/notice-service'
import { useReverseProxyState } from '@/services/reverse-proxy'

export default function ReverseProxyPage() {
  const { t } = useTranslation()
  const { data, error, mutate } = useReverseProxyState()

  const headerBadge = data ? (
    <Box
      sx={(theme) => {
        const isDark = theme.palette.mode === 'dark'
        const stateColor =
          data.state === 'enabled' || data.state === 'connected'
            ? theme.palette.success.main
            : data.state === 'connecting' || data.state === 'reconnecting'
              ? theme.palette.warning.main
              : data.error
                ? theme.palette.error.main
                : theme.palette.text.secondary
        const isIdle = data.state === 'disconnected' && !data.error
        return {
          display: 'inline-flex',
          alignItems: 'center',
          gap: 0.75,
          px: 1.25,
          py: 0.4,
          borderRadius: 999,
          fontSize: 12,
          fontWeight: 600,
          bgcolor: isIdle
            ? alpha(theme.palette.text.secondary, isDark ? 0.16 : 0.08)
            : alpha(stateColor, isDark ? 0.18 : 0.1),
          border: `1px solid ${
            isIdle
              ? alpha(theme.palette.divider, 0.7)
              : alpha(stateColor, isDark ? 0.32 : 0.22)
          }`,
          color: isIdle ? 'text.secondary' : stateColor,
        }
      }}
    >
      <Box
        sx={(theme) => ({
          width: 7,
          height: 7,
          borderRadius: '50%',
          bgcolor:
            data.state === 'enabled' || data.state === 'connected'
              ? theme.palette.success.main
              : data.state === 'connecting' || data.state === 'reconnecting'
                ? theme.palette.warning.main
                : data.error
                  ? theme.palette.error.main
                  : theme.palette.text.disabled,
        })}
      />
      {t(`settings.reverseProxy.state.${data.state}`)}
    </Box>
  ) : null

  return (
    <BasePage
      title={t('layout.components.navigation.tabs.reverseProxy')}
      header={headerBadge}
    >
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
