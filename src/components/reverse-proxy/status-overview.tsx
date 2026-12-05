import {
  ArrowForwardRounded,
  DnsOutlined,
  PublicOutlined,
  SwapHorizRounded,
} from '@mui/icons-material'
import { Box, Divider, Stack, Typography, alpha, useTheme } from '@mui/material'
import { Fragment } from 'react'
import { useTranslation } from 'react-i18next'

import type { ReverseProxySnapshot } from '@/services/reverse-proxy'
import parseTraffic from '@/utils/parse-traffic'

import {
  formatEndpoint,
  getReverseProxySurfaces,
  reverseProxyCard,
} from './display'

type NodeTone = 'success' | 'warning' | 'error' | 'idle'

const formatDuration = (seconds: number) =>
  [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((part) => String(part).padStart(2, '0'))
    .join(':')

export function StatusOverview({
  snapshot,
  server,
  tunnel,
  proxy,
}: {
  snapshot: ReverseProxySnapshot
  server: string
  tunnel?: string
  proxy: string
}) {
  const { t, i18n } = useTranslation()
  const theme = useTheme()
  const isDark = theme.palette.mode === 'dark'
  const surfaces = getReverseProxySurfaces(isDark)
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

  const resolveToneColor = (tone: NodeTone) => {
    if (tone === 'success') return theme.palette.success.main
    if (tone === 'warning') return theme.palette.warning.main
    if (tone === 'error') return theme.palette.error.main
    return isDark ? 'rgba(255, 255, 255, 0.32)' : '#b8c0cc'
  }

  const nodes = [
    {
      key: 'server',
      label: t('settings.reverseProxy.nodes.server'),
      value: server,
      status: t(`settings.reverseProxy.state.${state}`),
      icon: <DnsOutlined sx={{ fontSize: 16 }} />,
      tone: (connected
        ? 'success'
        : connecting
          ? 'warning'
          : error
            ? 'error'
            : 'idle') as NodeTone,
    },
    {
      key: 'tunnel',
      label: t('settings.reverseProxy.nodes.tunnel'),
      value:
        tunnel ?? (remotePort ? formatEndpoint('127.0.0.1', remotePort) : '—'),
      status: t(
        state === 'enabled'
          ? 'settings.reverseProxy.state.enabled'
          : 'settings.reverseProxy.telemetry.standby',
      ),
      icon: <SwapHorizRounded sx={{ fontSize: 17 }} />,
      tone: (state === 'enabled'
        ? 'success'
        : connecting
          ? 'warning'
          : 'idle') as NodeTone,
    },
    {
      key: 'local',
      label: t('settings.reverseProxy.nodes.local'),
      value: proxy,
      status: t(`settings.reverseProxy.localState.${localState}`),
      icon: <PublicOutlined sx={{ fontSize: 16 }} />,
      tone: (localState === 'reachable'
        ? 'success'
        : localState === 'unreachable'
          ? 'error'
          : 'idle') as NodeTone,
    },
  ]

  const number = new Intl.NumberFormat(i18n.language)
  const [upValue, upUnit] = parseTraffic(upBps)
  const [downValue, downUnit] = parseTraffic(downBps)
  const hasTraffic = history30s.some(({ up, down }) => up > 0 || down > 0)
  const maxRate = Math.max(
    1,
    ...history30s.map(({ up, down }) => Math.max(up, down)),
  )
  const chartCoords = (key: 'up' | 'down') =>
    Array.from({ length: 30 }, (_, index) => {
      const rate = history30s[index - (30 - history30s.length)]?.[key] ?? 0
      const x = 2 + (index * 136) / 29
      const y = 20 - (rate / maxRate) * 16
      return `${x.toFixed(1)},${y.toFixed(1)}`
    }).join(' ')

  const upPoints = chartCoords('up')
  const downPoints = chartCoords('down')
  const modeLabel =
    state !== 'enabled'
      ? t('settings.reverseProxy.telemetry.standby')
      : relayActive
        ? t('settings.reverseProxy.telemetry.fixed', {
            port: tunnelPort,
          })
        : t('settings.reverseProxy.telemetry.direct')

  return (
    <Stack sx={{ ...reverseProxyCard, px: 2.25, py: 1.75 }} spacing={1.5}>
      <Box
        sx={{
          display: 'grid',
          gridTemplateColumns: {
            xs: 'minmax(0, 1fr)',
            md: 'minmax(0, 1fr) auto minmax(0, 1fr) auto minmax(0, 1fr)',
          },
          gap: { xs: 1.25, md: 2 },
          alignItems: 'center',
        }}
      >
        {nodes.map(({ key, label, icon, tone, value, status }, index) => {
          const dotColor = resolveToneColor(tone)
          const isIdle = tone === 'idle'
          const connectorActive =
            index === 1 ? connected : index === 2 ? state === 'enabled' : false

          return (
            <Fragment key={key}>
              {index > 0 && (
                <Box
                  sx={{
                    display: { xs: 'none', md: 'flex' },
                    alignItems: 'center',
                    justifyContent: 'center',
                    color: connectorActive
                      ? theme.palette.success.main
                      : isDark
                        ? 'rgba(255, 255, 255, 0.25)'
                        : '#c2c8d4',
                  }}
                >
                  <ArrowForwardRounded sx={{ fontSize: 17 }} />
                </Box>
              )}
              <Box sx={{ minWidth: 0 }}>
                <Stack
                  direction="row"
                  sx={{
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 1,
                    mb: 0.45,
                  }}
                >
                  <Stack
                    direction="row"
                    spacing={0.75}
                    sx={{ alignItems: 'center', minWidth: 0 }}
                  >
                    <Box
                      sx={{
                        display: 'inline-flex',
                        color: 'text.secondary',
                        flexShrink: 0,
                      }}
                    >
                      {icon}
                    </Box>
                    <Typography
                      variant="body2"
                      noWrap
                      sx={{
                        fontWeight: 600,
                        fontSize: '1rem',
                        color: 'text.primary',
                      }}
                    >
                      {label}
                    </Typography>
                  </Stack>
                  <Box
                    sx={{
                      width: 8,
                      height: 8,
                      borderRadius: '50%',
                      flexShrink: 0,
                      bgcolor: dotColor,
                      boxShadow: isIdle
                        ? `0 0 0 3px ${isDark ? 'rgba(255,255,255,0.06)' : 'rgba(15,23,42,0.05)'}`
                        : `0 0 0 3px ${alpha(dotColor, isDark ? 0.24 : 0.16)}`,
                    }}
                  />
                </Stack>
                <Typography
                  variant="subtitle1"
                  noWrap
                  title={value}
                  sx={{
                    fontSize: '1.125rem',
                    fontWeight: 600,
                    lineHeight: 1.35,
                    fontVariantNumeric: 'tabular-nums',
                    userSelect: 'text',
                    color: value === '—' ? 'text.disabled' : 'text.primary',
                  }}
                >
                  {value}
                </Typography>
                <Typography
                  variant="caption"
                  noWrap
                  sx={{
                    display: 'block',
                    mt: 0.2,
                    fontSize: '0.875rem',
                    fontWeight: isIdle ? 400 : 500,
                    color: isIdle ? 'text.secondary' : dotColor,
                  }}
                >
                  {status}
                </Typography>
              </Box>
            </Fragment>
          )
        })}
      </Box>

      <Divider sx={{ borderColor: surfaces.hairline }} />

      <Stack
        direction="row"
        sx={{
          flexWrap: 'wrap',
          gap: 1.5,
          alignItems: 'center',
        }}
      >
        <Typography
          variant="caption"
          sx={{
            fontSize: '0.875rem',
            fontWeight: state === 'enabled' ? 600 : 500,
            color: state === 'enabled' ? 'primary.main' : 'text.secondary',
            ...(state === 'enabled'
              ? {
                  px: 1,
                  py: 0.25,
                  borderRadius: 999,
                  bgcolor: alpha(
                    theme.palette.primary.main,
                    isDark ? 0.18 : 0.1,
                  ),
                }
              : {}),
          }}
        >
          {modeLabel}
        </Typography>

        <Stack
          direction="row"
          spacing={1.25}
          sx={{
            alignItems: 'baseline',
            fontVariantNumeric: 'tabular-nums',
          }}
        >
          <Typography
            variant="caption"
            sx={{
              fontSize: '0.875rem',
              fontWeight: 600,
              color: isDark ? theme.palette.warning.main : '#d97706',
              fontVariantNumeric: 'tabular-nums',
            }}
          >
            ↑ {upValue} {upUnit}/s
          </Typography>
          <Typography
            variant="caption"
            sx={{
              fontSize: '0.875rem',
              fontWeight: 600,
              color: theme.palette.success.main,
              fontVariantNumeric: 'tabular-nums',
            }}
          >
            ↓ {downValue} {downUnit}/s
          </Typography>
        </Stack>

        <Box
          component="svg"
          role="img"
          aria-label={t('settings.reverseProxy.telemetry.history')}
          viewBox="0 0 140 22"
          sx={{ width: 136, height: 22, display: 'block', flexShrink: 0 }}
        >
          {hasTraffic ? (
            <>
              <polygon
                points={`2,20 ${upPoints} 138,20`}
                fill={isDark ? theme.palette.warning.main : '#d97706'}
                fillOpacity={0.14}
              />
              <polygon
                points={`2,20 ${downPoints} 138,20`}
                fill={theme.palette.success.main}
                fillOpacity={0.14}
              />
              <polyline
                points={upPoints}
                fill="none"
                stroke={isDark ? theme.palette.warning.main : '#d97706'}
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <polyline
                points={downPoints}
                fill="none"
                stroke={theme.palette.success.main}
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </>
          ) : (
            <line
              x1="2"
              y1="19"
              x2="138"
              y2="19"
              stroke={surfaces.sparkBaseline}
              strokeWidth="1.5"
              strokeLinecap="round"
            />
          )}
        </Box>

        <Stack
          direction="row"
          spacing={1.5}
          sx={{
            alignItems: 'center',
            flexWrap: 'wrap',
            ml: { md: 'auto' },
            color: 'text.secondary',
          }}
        >
          <Typography
            variant="caption"
            sx={{ fontSize: '0.875rem', fontVariantNumeric: 'tabular-nums' }}
          >
            {t('settings.reverseProxy.telemetry.streams', {
              count: activeRelays,
            })}
          </Typography>
          <Typography
            variant="caption"
            sx={{ fontSize: '0.875rem', fontVariantNumeric: 'tabular-nums' }}
          >
            {t('settings.reverseProxy.telemetry.totals', {
              up: number.format(bytesUp),
              down: number.format(bytesDown),
            })}
          </Typography>
          <Typography
            variant="caption"
            sx={{ fontSize: '0.875rem', fontVariantNumeric: 'tabular-nums' }}
          >
            {t('settings.reverseProxy.telemetry.uptime', {
              duration: formatDuration(uptimeSec),
            })}
          </Typography>
        </Stack>
      </Stack>
    </Stack>
  )
}
