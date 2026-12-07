import {
  DownloadRounded,
  PlayArrowRounded,
  RefreshRounded,
  RestartAltRounded,
} from '@mui/icons-material'
import {
  Alert,
  Box,
  Button,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  Stack,
  Typography,
  useTheme,
} from '@mui/material'
import { save } from '@tauri-apps/plugin-dialog'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { showNotice } from '@/services/notice-service'
import {
  spbExportDiagnostics,
  spbRunDiagnostics,
  type DiagnosticCheckItem,
  type ReverseProxyDiagnosticsResult,
  type ReverseProxyEngineStatus,
} from '@/services/reverse-proxy'

import { getReverseProxySurfaces, reverseProxyMonoFont } from './display'

export function DiagnosticsDialog({
  open,
  engineStatus,
  onClose,
  onRetryEngine,
  onRequestRestartEngine,
}: {
  open: boolean
  engineStatus?: ReverseProxyEngineStatus
  onClose: () => void
  onRetryEngine: () => Promise<void>
  onRequestRestartEngine: () => void
}) {
  const { t } = useTranslation()
  const theme = useTheme()
  const surfaces = getReverseProxySurfaces(theme.palette.mode === 'dark')
  const [running, setRunning] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [report, setReport] = useState<ReverseProxyDiagnosticsResult | null>(
    null,
  )

  const runChecks = async (includeOauthCheck: boolean) => {
    setRunning(true)
    try {
      const result = await spbRunDiagnostics(includeOauthCheck)
      setReport(result)
    } catch (err) {
      showNotice.error(err)
    } finally {
      setRunning(false)
    }
  }

  const exportReport = async () => {
    setExporting(true)
    try {
      const path = await save({
        title: t('settings.reverseProxy.diagnostics.exportTitle'),
        defaultPath: 'vergebridge-reverse-proxy-diagnostics.json',
        filters: [{ name: 'JSON', extensions: ['json'] }],
      })
      if (!path) return
      const res = await spbExportDiagnostics(path)
      showNotice.success(
        t('settings.reverseProxy.diagnostics.exported', { path: res.path }),
      )
    } catch (err) {
      showNotice.error(err)
    } finally {
      setExporting(false)
    }
  }

  const chipColor = (
    status: DiagnosticCheckItem['status'],
  ): 'success' | 'warning' | 'error' | 'default' => {
    if (status === 'pass') return 'success'
    if (status === 'warn') return 'warning'
    if (status === 'fail') return 'error'
    return 'default'
  }

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="md">
      <DialogTitle>{t('settings.reverseProxy.diagnostics.title')}</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2}>
          <Box
            sx={{
              p: 1.5,
              borderRadius: 1.75,
              bgcolor: surfaces.subtleBg,
              border: `1px solid ${surfaces.hairline}`,
            }}
          >
            <Stack
              direction="row"
              sx={{
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 1,
                mb: 1,
              }}
            >
              <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
                {t('settings.reverseProxy.diagnostics.engineSection')}
              </Typography>
              <Stack direction="row" spacing={0.75}>
                <Button
                  size="small"
                  startIcon={<RefreshRounded sx={{ fontSize: 16 }} />}
                  onClick={() => void onRetryEngine()}
                  sx={{ textTransform: 'none' }}
                >
                  {t('settings.reverseProxy.engine.retry')}
                </Button>
                <Button
                  size="small"
                  color="warning"
                  startIcon={<RestartAltRounded sx={{ fontSize: 16 }} />}
                  onClick={onRequestRestartEngine}
                  sx={{ textTransform: 'none' }}
                >
                  {t('settings.reverseProxy.engine.restart')}
                </Button>
                <Button
                  size="small"
                  variant="outlined"
                  disabled={exporting}
                  startIcon={<DownloadRounded sx={{ fontSize: 16 }} />}
                  onClick={() => void exportReport()}
                  sx={{ textTransform: 'none' }}
                >
                  {t('settings.reverseProxy.diagnostics.export')}
                </Button>
              </Stack>
            </Stack>
            {engineStatus && (
              <Typography
                variant="caption"
                component="div"
                color="text.secondary"
                sx={{ fontFamily: reverseProxyMonoFont, lineHeight: 1.7 }}
              >
                {`State: ${engineStatus.state} | App: v${engineStatus.appVersion} | Engine: ${
                  engineStatus.engineVersion ?? 'unknown'
                } | OS: ${engineStatus.os}/${engineStatus.arch} | PID: ${
                  engineStatus.pid ?? '—'
                } | Startup: ${
                  engineStatus.lastStartupMs !== null
                    ? `${engineStatus.lastStartupMs}ms`
                    : '—'
                } | Recoveries: ${engineStatus.recoveryAttempts}`}
              </Typography>
            )}
            {engineStatus?.lastError && (
              <Alert severity="error" sx={{ mt: 1, py: 0.25 }}>
                {`${engineStatus.lastError.code}: ${engineStatus.lastError.detail}`}
              </Alert>
            )}
          </Box>

          <Stack spacing={1}>
            <Stack
              direction="row"
              sx={{
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 1,
              }}
            >
              <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
                {t('settings.reverseProxy.diagnostics.checksSection')}
              </Typography>
              <Stack direction="row" spacing={0.75}>
                <Button
                  size="small"
                  variant="contained"
                  disableElevation
                  disabled={running}
                  startIcon={<PlayArrowRounded sx={{ fontSize: 16 }} />}
                  onClick={() => void runChecks(false)}
                  sx={{ textTransform: 'none' }}
                >
                  {running
                    ? t('settings.reverseProxy.diagnostics.running')
                    : t('settings.reverseProxy.diagnostics.runAll')}
                </Button>
                <Button
                  size="small"
                  variant="outlined"
                  disabled={running}
                  onClick={() => void runChecks(true)}
                  sx={{ textTransform: 'none' }}
                >
                  {t('settings.reverseProxy.diagnostics.runWithOauth')}
                </Button>
              </Stack>
            </Stack>

            {report ? (
              <Stack spacing={0.75}>
                {report.checks.map((item) => (
                  <Box
                    key={item.id}
                    sx={{
                      p: 1.1,
                      borderRadius: 1.5,
                      bgcolor: surfaces.subtleBg,
                      border: `1px solid ${surfaces.hairline}`,
                    }}
                  >
                    <Stack
                      direction="row"
                      spacing={1}
                      sx={{ alignItems: 'center' }}
                    >
                      <Chip
                        size="small"
                        label={item.status.toUpperCase()}
                        color={chipColor(item.status)}
                        sx={{ height: 20, fontSize: '0.7rem', fontWeight: 700 }}
                      />
                      <Typography variant="body2" sx={{ fontWeight: 600 }}>
                        {item.summary}
                      </Typography>
                    </Stack>
                    {item.detail && (
                      <Typography
                        variant="caption"
                        color="text.secondary"
                        sx={{
                          display: 'block',
                          mt: 0.4,
                          fontFamily: reverseProxyMonoFont,
                          overflowWrap: 'anywhere',
                        }}
                      >
                        {item.detail}
                      </Typography>
                    )}
                    {item.remediation && (
                      <Typography
                        variant="caption"
                        color="warning.main"
                        sx={{ display: 'block', mt: 0.35 }}
                      >
                        {item.remediation}
                      </Typography>
                    )}
                  </Box>
                ))}
              </Stack>
            ) : (
              <Typography variant="body2" color="text.secondary">
                {t('settings.reverseProxy.diagnostics.hint')}
              </Typography>
            )}
          </Stack>

          <Divider />

          <Stack spacing={0.5}>
            <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
              {t('settings.reverseProxy.diagnostics.logsSection')}
            </Typography>
            <Box
              component="pre"
              sx={{
                m: 0,
                p: 1.25,
                maxHeight: 200,
                overflow: 'auto',
                borderRadius: 1.5,
                bgcolor: surfaces.subtleBg,
                border: `1px solid ${surfaces.hairline}`,
                fontFamily: reverseProxyMonoFont,
                fontSize: '0.78rem',
                lineHeight: 1.55,
                whiteSpace: 'pre-wrap',
                overflowWrap: 'anywhere',
                userSelect: 'text',
              }}
            >
              {engineStatus && engineStatus.recentLogs.length > 0
                ? engineStatus.recentLogs.slice(-40).join('\n')
                : t('settings.reverseProxy.diagnostics.noLogs')}
            </Box>
          </Stack>
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>
          {t('settings.reverseProxy.actions.close')}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
