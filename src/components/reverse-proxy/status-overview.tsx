import {
  ArrowDownwardRounded,
  ArrowForwardRounded,
  ArrowUpwardRounded,
  DnsRounded,
  PublicRounded,
  SwapHorizRounded,
} from '@mui/icons-material'
import {
  Box,
  Chip,
  Divider,
  Paper,
  Stack,
  Typography,
  alpha,
  useTheme,
} from '@mui/material'
import { Fragment } from 'react'
import { useTranslation } from 'react-i18next'

import type { ReverseProxySnapshot } from '@/services/reverse-proxy'
import parseTraffic from '@/utils/parse-traffic'

import { formatEndpoint, reverseProxyCard } from './display'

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
    return theme.palette.text.secondary
  }

  const nodes = [
    {
      key: 'server',
      label: t('settings.reverseProxy.nodes.server'),
      value: server,
      status: t(`settings.reverseProxy.state.${state}`),
      icon: <DnsRounded fontSize="small" />,
      tone: (connected
        ? 'success'
        : connecting
          ? 'warning'
          : error
            ? 'error'
            : 'idle') as NodeTone,
      linkActive: connected,
    },
    {
      key: 'tunnel',
      label: t('settings.reverseProxy.nodes.tunnel'),
      value: tunnel ?? (remotePort ? formatEndpoint('127.0.0.1', remotePort) : '—'),
      status: t(
        state === 'enabled'
          ? 'settings.reverseProxy.state.enabled'
          : 'settings.reverseProxy.telemetry.standby',
      ),
      icon: <SwapHorizRounded fontSize="small" />,
      tone: (state === 'enabled'
        ? 'success'
        : connecting
          ? 'warning'
          : 'idle') as NodeTone,
      linkActive: state === 'enabled',
    },
    {
      key: 'local',
      label: t('settings.reverseProxy.nodes.local'),
      value: proxy,
      status: t(`settings.reverseProxy.localState.${localState}`),
      icon: <PublicRounded fontSize="small" />,
      tone: (localState === 'reachable'
        ? 'success'
        : localState === 'unreachable'
          ? 'error'
          : 'idle') as NodeTone,
      linkActive: false,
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
      const x = 2 + (index * 132) / 29
      const y = 24 - (rate / maxRate) * 20
      return `${x.toFixed(1)},${y.toFixed(1)}`
    }).join(' ')

  const upPoints = chartCoords('up')
  const downPoints = chartCoords('down')
  const modeColor =
    state === 'enabled'
      ? theme.palette.primary.main
      : connecting
        ? theme.palette.warning.main
        : theme.palette.text.secondary

  const statPillSx = {
    px: 1,
    py: 0.4,
    borderRadius: 1.5,
    bgcolor: alpha(theme.palette.action.hover, isDark ? 0.28 : 0.5),
    border: `1px solid ${alpha(theme.palette.divider, isDark ? 0.35 : 0.6)}`,
    fontVariantNumeric: 'tabular-nums',
    fontSize: 12,
    lineHeight: 1.4,
    color: 'text.secondary',
    whiteSpace: 'nowrap',
  }

  return (
    <Stack sx={reverseProxyCard} spacing={1.5}>
      <Box
        sx={{
          display: 'grid',
          gridTemplateColumns: {
            xs: 'minmax(0, 1fr)',
            md: 'minmax(0, 1fr) auto minmax(0, 1fr) auto minmax(0, 1fr)',
          },
          gap: 1.25,
          alignItems: 'center',
        }}
      >
        {nodes.map(({ key, label, icon, tone, value, status }, index) => {
          const toneColor = resolveToneColor(tone)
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
                    width: 26,
                    height: 26,
                    borderRadius: '50%',
                    bgcolor: connectorActive
                      ? alpha(theme.palette.success.main, isDark ? 0.18 : 0.12)
                      : alpha(
                          theme.palette.text.secondary,
                          isDark ? 0.14 : 0.08,
                        ),
                    color: connectorActive
                      ? theme.palette.success.main
                      : theme.palette.text.disabled,
                    transition: 'all 0.2s ease',
                  }}
                >
                  <ArrowForwardRounded sx={{ fontSize: 15 }} />
                </Box>
              )}
              <Paper
                elevation={0}
                sx={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 1.25,
                  px: 1.5,
                  py: 1.25,
                  minWidth: 0,
                  borderRadius: 2,
                  bgcolor: isIdle
                    ? alpha(theme.palette.text.primary, isDark ? 0.04 : 0.025)
                    : alpha(toneColor, isDark ? 0.1 : 0.05),
                  border: `1px solid ${
                    isIdle
                      ? alpha(theme.palette.divider, isDark ? 0.55 : 0.85)
                      : alpha(toneColor, isDark ? 0.28 : 0.18)
                  }`,
                  transition: 'all 0.2s ease',
                }}
              >
                <Box
                  sx={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    width: 36,
                    height: 36,
                    borderRadius: '50%',
                    flexShrink: 0,
                    bgcolor: isIdle
                      ? alpha(theme.palette.text.secondary, isDark ? 0.16 : 0.1)
                      : alpha(toneColor, isDark ? 0.2 : 0.12),
                    color: toneColor,
                  }}
                >
                  {icon}
                </Box>
                <Box sx={{ minWidth: 0, flex: 1 }}>
                  <Stack
                    direction="row"
                    spacing={0.75}
                    sx={{
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      mb: 0.35,
                    }}
                  >
                    <Typography
                      variant="caption"
                      color="text.secondary"
                      noWrap
                      sx={{ fontWeight: 500, fontSize: 12 }}
                    >
                      {label}
                    </Typography>
                    <Box
                      sx={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 0.5,
                        px: 0.75,
                        py: 0.15,
                        borderRadius: 999,
                        flexShrink: 0,
                        bgcolor: isIdle
                          ? alpha(
                              theme.palette.text.secondary,
                              isDark ? 0.16 : 0.09,
                            )
                          : alpha(toneColor, isDark ? 0.2 : 0.11),
                        color: isIdle ? 'text.secondary' : toneColor,
                        fontSize: 11,
                        fontWeight: 600,
                        lineHeight: 1.4,
                        whiteSpace: 'nowrap',
                      }}
                    >
                      <Box
                        sx={{
                          width: 6,
                          height: 6,
                          borderRadius: '50%',
                          bgcolor: isIdle ? 'text.disabled' : toneColor,
                          flexShrink: 0,
                        }}
                      />
                      {status}
                    </Box>
                  </Stack>
                  <Typography
                    variant="subtitle1"
                    noWrap
                    title={value}
                    sx={{
                      fontSize: 14.5,
                      fontWeight: 700,
                      lineHeight: 1.35,
                      letterSpacing: '-0.01em',
                      fontVariantNumeric: 'tabular-nums',
                      userSelect: 'text',
                      color: value === '—' ? 'text.disabled' : 'text.primary',
                    }}
                  >
                    {value}
                  </Typography>
                </Box>
              </Paper>
            </Fragment>
          )
        })}
      </Box>

      <Divider sx={{ borderColor: alpha(theme.palette.divider, 0.6) }} />

      <Stack
        direction="row"
        sx={{ flexWrap: 'wrap', gap: 1, alignItems: 'center' }}
      >
        <Chip
          size="small"
          label={
            state !== 'enabled'
              ? t('settings.reverseProxy.telemetry.standby')
              : relayActive
                ? t('settings.reverseProxy.telemetry.fixed', {
                    port: tunnelPort,
                  })
                : t('settings.reverseProxy.telemetry.direct')
          }
          sx={{
            height: 26,
            borderRadius: 1.5,
            fontWeight: 600,
            fontSize: 12,
            bgcolor: alpha(modeColor, isDark ? 0.18 : 0.1),
            color: state === 'enabled' ? 'primary.main' : modeColor,
            border: `1px solid ${alpha(modeColor, isDark ? 0.3 : 0.2)}`,
          }}
        />

        <Stack
          direction="row"
          spacing={1}
          sx={{
            alignItems: 'center',
            px: 1.25,
            py: 0.4,
            borderRadius: 1.5,
            bgcolor: alpha(theme.palette.action.hover, isDark ? 0.28 : 0.5),
            border: `1px solid ${alpha(theme.palette.divider, isDark ? 0.35 : 0.6)}`,
            fontVariantNumeric: 'tabular-nums',
          }}
        >
          <Stack
            direction="row"
            spacing={0.35}
            sx={{ alignItems: 'baseline' }}
          >
            <ArrowUpwardRounded
              sx={{
                fontSize: 14,
                color: 'secondary.main',
                alignSelf: 'center',
              }}
            />
            <Typography
              variant="body2"
              sx={{
                fontWeight: 700,
                fontSize: 13,
                color: 'secondary.main',
                fontVariantNumeric: 'tabular-nums',
              }}
            >
              {upValue}
            </Typography>
            <Typography
              variant="caption"
              color="text.secondary"
              sx={{ fontSize: 11 }}
            >
              {upUnit}/s
            </Typography>
          </Stack>

          <Divider orientation="vertical" flexItem sx={{ my: 0.25 }} />

          <Stack
            direction="row"
            spacing={0.35}
            sx={{ alignItems: 'baseline' }}
          >
            <ArrowDownwardRounded
              sx={{ fontSize: 14, color: 'primary.main', alignSelf: 'center' }}
            />
            <Typography
              variant="body2"
              sx={{
                fontWeight: 700,
                fontSize: 13,
                color: 'primary.main',
                fontVariantNumeric: 'tabular-nums',
              }}
            >
              {downValue}
            </Typography>
            <Typography
              variant="caption"
              color="text.secondary"
              sx={{ fontSize: 11 }}
            >
              {downUnit}/s
            </Typography>
          </Stack>
        </Stack>

        <Box
          sx={{
            width: 140,
            height: 28,
            px: 0.75,
            py: 0.25,
            borderRadius: 1.5,
            bgcolor: alpha(theme.palette.action.hover, isDark ? 0.28 : 0.5),
            border: `1px solid ${alpha(theme.palette.divider, isDark ? 0.35 : 0.6)}`,
            display: 'flex',
            alignItems: 'center',
          }}
        >
          <Box
            component="svg"
            role="img"
            aria-label={t('settings.reverseProxy.telemetry.history')}
            viewBox="0 0 136 26"
            sx={{ width: '100%', height: '100%', display: 'block' }}
          >
            {hasTraffic ? (
              <>
                <polygon
                  points={`2,24 ${upPoints} 134,24`}
                  fill={theme.palette.secondary.main}
                  fillOpacity={0.14}
                />
                <polygon
                  points={`2,24 ${downPoints} 134,24`}
                  fill={theme.palette.primary.main}
                  fillOpacity={0.14}
                />
                <polyline
                  points={upPoints}
                  fill="none"
                  stroke={theme.palette.secondary.main}
                  strokeWidth="1.6"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <polyline
                  points={downPoints}
                  fill="none"
                  stroke={theme.palette.primary.main}
                  strokeWidth="1.6"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </>
            ) : (
              <line
                x1="2"
                y1="22"
                x2="134"
                y2="22"
                stroke={alpha(theme.palette.text.secondary, 0.35)}
                strokeWidth="1.5"
                strokeDasharray="3 3"
              />
            )}
          </Box>
        </Box>

        <Stack
          direction="row"
          spacing={0.75}
          sx={{
            alignItems: 'center',
            flexWrap: 'wrap',
            ml: { lg: 'auto' },
          }}
        >
          <Typography variant="caption" sx={statPillSx}>
            {t('settings.reverseProxy.telemetry.streams', {
              count: activeRelays,
            })}
          </Typography>
          <Typography variant="caption" sx={statPillSx}>
            {t('settings.reverseProxy.telemetry.totals', {
              up: number.format(bytesUp),
              down: number.format(bytesDown),
            })}
          </Typography>
          <Typography variant="caption" sx={statPillSx}>
            {t('settings.reverseProxy.telemetry.uptime', {
              duration: formatDuration(uptimeSec),
            })}
          </Typography>
        </Stack>
      </Stack>
    </Stack>
  )
}
