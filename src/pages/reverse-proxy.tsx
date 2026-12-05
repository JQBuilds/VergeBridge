import { Alert, Box, CircularProgress, Stack, alpha } from '@mui/material'
import { useTranslation } from 'react-i18next'

import { BasePage } from '@/components/base'
import { getReverseProxySurfaces } from '@/components/reverse-proxy/display'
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
        const surfaces = getReverseProxySurfaces(isDark)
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
          px: 1.5,
          py: 0.45,
          borderRadius: 999,
          fontSize: '0.875rem',
          fontWeight: 500,
          bgcolor: isIdle
            ? surfaces.cardBg
            : alpha(stateColor, isDark ? 0.16 : 0.1),
          border: `1px solid ${
            isIdle
              ? surfaces.pillBorder
              : alpha(stateColor, isDark ? 0.3 : 0.22)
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
                  : isIdleDot(theme.palette.mode === 'dark'),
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

const isIdleDot = (isDark: boolean) =>
  isDark ? 'rgba(255, 255, 255, 0.35)' : '#b8c0cc'
