import { ArrowForward } from '@mui/icons-material'
import { Box, Chip, Divider, Stack, Typography } from '@mui/material'
import { useTranslation } from 'react-i18next'

import type { ReverseProxySnapshot } from '@/services/reverse-proxy'

import { formatEndpoint, reverseProxyCard } from './display'

const formatDuration = (seconds: number) =>
  [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((part) => String(part).padStart(2, '0'))
    .join(':')

export function StatusOverview({
  snapshot,
  server,
  proxy,
}: {
  snapshot: ReverseProxySnapshot
  server: string
  proxy: string
}) {
  const { t, i18n } = useTranslation()
  const {
    state,
    localState,
    relayActive,
    remotePort,
    tunnelPort,
    history30s,
    upBps,
    downBps,
    activeRelays,
    bytesUp,
    bytesDown,
    uptimeSec,
    error,
  } = snapshot
  const connecting = state === 'connecting' || state === 'reconnecting'
  const connected = state === 'connected' || state === 'enabled'
  const nodes = [
    {
      label: t('settings.reverseProxy.nodes.server'),
      value: server,
      status: t(`settings.reverseProxy.state.${state}`),
      color: connected
        ? 'success.main'
        : connecting
          ? 'warning.main'
          : error
            ? 'error.main'
            : 'text.disabled',
    },
    {
      label: t('settings.reverseProxy.nodes.tunnel'),
      value: remotePort ? formatEndpoint('127.0.0.1', remotePort) : '—',
      status: t(
        state === 'enabled'
          ? 'settings.reverseProxy.state.enabled'
          : 'settings.reverseProxy.telemetry.standby',
      ),
      color:
        state === 'enabled'
          ? 'success.main'
          : connecting
            ? 'warning.main'
            : 'text.disabled',
    },
    {
      label: t('settings.reverseProxy.nodes.local'),
      value: proxy,
      status: t(`settings.reverseProxy.localState.${localState}`),
      color:
        localState === 'reachable'
          ? 'success.main'
          : localState === 'unreachable'
            ? 'error.main'
            : 'text.disabled',
    },
  ]
  const kb = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 1 })
  const number = new Intl.NumberFormat(i18n.language)
  const maxRate = Math.max(
    1,
    ...history30s.map(({ up, down }) => Math.max(up, down)),
  )
  const chartPoints = (key: 'up' | 'down') =>
    Array.from({ length: 30 }, (_, index) => {
      const rate = history30s[index - (30 - history30s.length)]?.[key] ?? 0
      return `${2 + (index * 116) / 29},${30 - (rate / maxRate) * 28}`
    }).join(' ')

  return (
    <Stack sx={reverseProxyCard} spacing={1.5}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
        {nodes.map(({ label, color, value, status }, index) => (
          <Stack
            key={label}
            direction="row"
            sx={{ flex: 1, minWidth: 0, alignItems: 'center' }}
            spacing={1}
          >
            {index > 0 && (
              <ArrowForward fontSize="small" sx={{ color: 'text.secondary' }} />
            )}
            <Box sx={{ minWidth: 0 }}>
              <Stack
                direction="row"
                sx={{ alignItems: 'center' }}
                spacing={0.75}
              >
                <Box
                  sx={{
                    width: 8,
                    height: 8,
                    flexShrink: 0,
                    borderRadius: '50%',
                    bgcolor: color,
                  }}
                />
                <Typography variant="subtitle2">{label}</Typography>
              </Stack>
              <Typography
                variant="body2"
                sx={{
                  fontFamily: 'monospace',
                  userSelect: 'text',
                  overflowWrap: 'anywhere',
                }}
              >
                {value}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {status}
              </Typography>
            </Box>
          </Stack>
        ))}
      </Stack>
      <Divider />
      <Stack
        direction="row"
        sx={{ flexWrap: 'wrap', gap: 1.5, alignItems: 'center' }}
      >
        <Chip
          size="small"
          color={state === 'enabled' ? 'primary' : 'default'}
          label={
            state !== 'enabled'
              ? t('settings.reverseProxy.telemetry.standby')
              : relayActive
                ? t('settings.reverseProxy.telemetry.fixed', {
                    port: tunnelPort,
                  })
                : t('settings.reverseProxy.telemetry.direct')
          }
        />
        <Typography variant="body2" sx={{ fontVariantNumeric: 'tabular-nums' }}>
          <Box component="span" sx={{ color: 'primary.main' }}>
            ↑ {kb.format(upBps / 1024)} KB/s
          </Box>
          {' · '}
          <Box component="span" sx={{ color: 'success.main' }}>
            ↓ {kb.format(downBps / 1024)} KB/s
          </Box>
        </Typography>
        <Box
          component="svg"
          role="img"
          aria-label={t('settings.reverseProxy.telemetry.history')}
          viewBox="0 0 120 32"
          sx={{ width: 120, height: 32, display: 'block' }}
        >
          <polyline
            points={chartPoints('up')}
            fill="none"
            stroke="#1976d2"
            strokeWidth="1.5"
            strokeLinejoin="round"
          />
          <polyline
            points={chartPoints('down')}
            fill="none"
            stroke="#2e9b59"
            strokeWidth="1.5"
            strokeLinejoin="round"
          />
        </Box>
        <Typography variant="caption">
          {t('settings.reverseProxy.telemetry.streams', {
            count: activeRelays,
          })}
        </Typography>
        <Typography variant="caption">
          {t('settings.reverseProxy.telemetry.totals', {
            up: number.format(bytesUp),
            down: number.format(bytesDown),
          })}
        </Typography>
        <Typography variant="caption">
          {t('settings.reverseProxy.telemetry.uptime', {
            duration: formatDuration(uptimeSec),
          })}
        </Typography>
      </Stack>
    </Stack>
  )
}
