import {
  BugReportOutlined,
  DownloadRounded,
  RefreshRounded,
  RestartAltRounded,
} from '@mui/icons-material'
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  Stack,
  Typography,
  alpha,
} from '@mui/material'
import { save } from '@tauri-apps/plugin-dialog'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { BasePage } from '@/components/base'
import { DiagnosticsDialog } from '@/components/reverse-proxy/diagnostics-dialog'
import { getReverseProxySurfaces } from '@/components/reverse-proxy/display'
import { HostkeyDialog } from '@/components/reverse-proxy/hostkey-dialog'
import { ReverseProxyWorkspace } from '@/components/reverse-proxy/workspace'
import { showNotice } from '@/services/notice-service'
import {
  spbExportDiagnostics,
  spbRestartEngine,
  spbRetryEngine,
  useReverseProxyEngineStatus,
  useReverseProxyState,
} from '@/services/reverse-proxy'
import { formatReverseProxyError } from '@/utils/reverse-proxy-error'

export default function ReverseProxyPage() {
  const { t } = useTranslation()
  const { data, error, isLoading, mutate } = useReverseProxyState()
  const { data: engineStatus, mutate: mutateEngineStatus } =
    useReverseProxyEngineStatus()
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false)
  const [confirmRestartOpen, setConfirmRestartOpen] = useState(false)
  const [engineActionBusy, setEngineActionBusy] = useState(false)

  const engineState = engineStatus?.state
  const isStarting =
    engineState === 'starting' || (!data && !error && isLoading)
  const isRecovering = engineState === 'recovering'
  const hasActiveSession =
    data?.state === 'connected' ||
    data?.state === 'enabled' ||
    data?.state === 'reconnecting'

  const formattedError = error ? formatReverseProxyError(error, t) : null

  const handleRetryEngine = async () => {
    setEngineActionBusy(true)
    try {
      await spbRetryEngine()
      await Promise.all([mutateEngineStatus(), mutate()])
    } catch (err) {
      showNotice.error(formatReverseProxyError(err, t).summary)
    } finally {
      setEngineActionBusy(false)
    }
  }

  const executeRestartEngine = async () => {
    setEngineActionBusy(true)
    try {
      await spbRestartEngine()
      await Promise.all([mutateEngineStatus(), mutate()])
      showNotice.success(t('settings.reverseProxy.engine.restarted'))
    } catch (err) {
      showNotice.error(formatReverseProxyError(err, t).summary)
    } finally {
      setEngineActionBusy(false)
      setConfirmRestartOpen(false)
    }
  }

  const handleRequestRestart = () => {
    if (hasActiveSession) {
      setConfirmRestartOpen(true)
    } else {
      void executeRestartEngine()
    }
  }

  const handleExportDiagnostics = async () => {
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
      showNotice.error(formatReverseProxyError(err, t).summary)
    }
  }

  const headerControls = (
    <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
      <Button
        size="small"
        startIcon={<BugReportOutlined sx={{ fontSize: 16 }} />}
        onClick={() => setDiagnosticsOpen(true)}
        sx={{ textTransform: 'none', borderRadius: 1.5 }}
      >
        {t('settings.reverseProxy.diagnostics.button')}
      </Button>
      {data && (
        <Box
          sx={(theme) => {
            const isDark = theme.palette.mode === 'dark'
            const surfaces = getReverseProxySurfaces(isDark)
            const stateColor = error
              ? theme.palette.error.main
              : data.state === 'enabled' || data.state === 'connected'
                ? theme.palette.success.main
                : data.state === 'connecting' || data.state === 'reconnecting'
                  ? theme.palette.warning.main
                  : data.error
                    ? theme.palette.error.main
                    : theme.palette.text.secondary
            const isIdle =
              !error && data.state === 'disconnected' && !data.error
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
              bgcolor: error
                ? theme.palette.error.main
                : data.state === 'enabled' || data.state === 'connected'
                  ? theme.palette.success.main
                  : data.state === 'connecting' || data.state === 'reconnecting'
                    ? theme.palette.warning.main
                    : data.error
                      ? theme.palette.error.main
                      : isIdleDot(theme.palette.mode === 'dark'),
            })}
          />
          {error
            ? t('settings.reverseProxy.engine.staleBadge')
            : t(`settings.reverseProxy.state.${data.state}`)}
        </Box>
      )}
    </Stack>
  )

  return (
    <BasePage
      title={t('layout.components.navigation.tabs.reverseProxy')}
      header={headerControls}
    >
      <Stack spacing={1.5}>
        {engineStatus?.sessionInterruptedByRestart && (
          <Alert severity="warning">
            {t('settings.reverseProxy.engine.sessionInterrupted')}
          </Alert>
        )}

        {isRecovering && (
          <Alert severity="info">
            {t('settings.reverseProxy.engine.recovering')}
          </Alert>
        )}

        {formattedError && (
          <Alert severity="error">
            <Stack spacing={1}>
              <Box>
                <Typography variant="body2" sx={{ fontWeight: 600 }}>
                  {t('settings.reverseProxy.feedback.unavailable', {
                    error: formattedError.summary,
                  })}
                </Typography>
                {formattedError.detail &&
                  formattedError.detail !== formattedError.summary && (
                    <Typography
                      variant="caption"
                      color="text.secondary"
                      sx={{
                        display: 'block',
                        mt: 0.35,
                        overflowWrap: 'anywhere',
                      }}
                    >
                      {formattedError.detail}
                    </Typography>
                  )}
                {data && (
                  <Typography
                    variant="caption"
                    color="text.secondary"
                    sx={{ display: 'block', mt: 0.35 }}
                  >
                    {t('settings.reverseProxy.engine.staleNotice')}
                  </Typography>
                )}
              </Box>
              <Stack
                direction="row"
                spacing={0.75}
                sx={{ flexWrap: 'wrap', gap: 0.75 }}
              >
                <Button
                  size="small"
                  variant="outlined"
                  color="inherit"
                  disabled={engineActionBusy}
                  startIcon={<RefreshRounded sx={{ fontSize: 16 }} />}
                  onClick={() => void handleRetryEngine()}
                  sx={{ textTransform: 'none' }}
                >
                  {t('settings.reverseProxy.engine.retry')}
                </Button>
                <Button
                  size="small"
                  variant="outlined"
                  color="inherit"
                  disabled={engineActionBusy}
                  startIcon={<RestartAltRounded sx={{ fontSize: 16 }} />}
                  onClick={handleRequestRestart}
                  sx={{ textTransform: 'none' }}
                >
                  {t('settings.reverseProxy.engine.restart')}
                </Button>
                <Button
                  size="small"
                  variant="text"
                  color="inherit"
                  startIcon={<BugReportOutlined sx={{ fontSize: 16 }} />}
                  onClick={() => setDiagnosticsOpen(true)}
                  sx={{ textTransform: 'none' }}
                >
                  {t('settings.reverseProxy.diagnostics.view')}
                </Button>
                <Button
                  size="small"
                  variant="text"
                  color="inherit"
                  startIcon={<DownloadRounded sx={{ fontSize: 16 }} />}
                  onClick={() => void handleExportDiagnostics()}
                  sx={{ textTransform: 'none' }}
                >
                  {t('settings.reverseProxy.diagnostics.export')}
                </Button>
              </Stack>
            </Stack>
          </Alert>
        )}

        {isStarting && !data && !formattedError && (
          <Stack
            direction="row"
            spacing={1.25}
            sx={{ alignItems: 'center', py: 2 }}
          >
            <CircularProgress
              size={22}
              aria-label={t('settings.reverseProxy.feedback.loading')}
            />
            <Typography variant="body2" color="text.secondary">
              {t('settings.reverseProxy.engine.starting')}
            </Typography>
          </Stack>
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

        <DiagnosticsDialog
          open={diagnosticsOpen}
          engineStatus={engineStatus}
          onClose={() => setDiagnosticsOpen(false)}
          onRetryEngine={handleRetryEngine}
          onRequestRestartEngine={handleRequestRestart}
        />

        <Dialog
          open={confirmRestartOpen}
          onClose={
            engineActionBusy ? undefined : () => setConfirmRestartOpen(false)
          }
          fullWidth
          maxWidth="xs"
        >
          <DialogTitle>
            {t('settings.reverseProxy.engine.restartConfirmTitle')}
          </DialogTitle>
          <DialogContent>
            <DialogContentText>
              {t('settings.reverseProxy.engine.restartConfirmMessage')}
            </DialogContentText>
          </DialogContent>
          <DialogActions>
            <Button
              disabled={engineActionBusy}
              onClick={() => setConfirmRestartOpen(false)}
            >
              {t('settings.reverseProxy.actions.cancel')}
            </Button>
            <Button
              color="warning"
              variant="contained"
              disabled={engineActionBusy}
              onClick={() => void executeRestartEngine()}
            >
              {t('settings.reverseProxy.engine.restart')}
            </Button>
          </DialogActions>
        </Dialog>
      </Stack>
    </BasePage>
  )
}

const isIdleDot = (isDark: boolean) =>
  isDark ? 'rgba(255, 255, 255, 0.35)' : '#b8c0cc'
