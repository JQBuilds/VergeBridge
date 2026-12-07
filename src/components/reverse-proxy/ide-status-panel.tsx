import {
  ContentCopyRounded,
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
  DialogContentText,
  DialogTitle,
  Stack,
  Typography,
  alpha,
  useTheme,
} from '@mui/material'
import { writeText } from '@tauri-apps/plugin-clipboard-manager'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { showNotice } from '@/services/notice-service'
import {
  spbInspectIde,
  spbRestartIde,
  type IdeInspectionResult,
  type IdeStatusItem,
} from '@/services/reverse-proxy'

import {
  getReverseProxySurfaces,
  reverseProxyCard,
  reverseProxyMonoFont,
} from './display'

export function IdeStatusPanel({
  connected,
  enabled,
  ideStatus,
  blocked,
  onUpdated,
}: {
  connected: boolean
  enabled: boolean
  ideStatus?: IdeInspectionResult | null
  blocked: boolean
  onUpdated: () => Promise<unknown>
}) {
  const { t } = useTranslation()
  const theme = useTheme()
  const isDark = theme.palette.mode === 'dark'
  const surfaces = getReverseProxySurfaces(isDark)
  const [inspecting, setInspecting] = useState(false)
  const [restarting, setRestarting] = useState(false)
  const [confirmTarget, setConfirmTarget] = useState<IdeStatusItem | null>(null)
  const [localStatus, setLocalStatus] = useState<IdeInspectionResult | null>(
    null,
  )

  const current = localStatus ?? ideStatus ?? null
  const shell = current?.shell

  const runInspect = async () => {
    setInspecting(true)
    try {
      const result = await spbInspectIde()
      setLocalStatus(result)
      await onUpdated()
    } catch (err) {
      showNotice.error(err)
    } finally {
      setInspecting(false)
    }
  }

  const confirmRestart = async () => {
    if (!confirmTarget) return
    setRestarting(true)
    try {
      const stalePids = confirmTarget.processes
        .filter((p) => p.proxyMatch === false)
        .map((p) => p.pid)
      const res = await spbRestartIde(
        confirmTarget.id,
        stalePids.length > 0 ? stalePids : undefined,
      )
      if (res.ideStatus) {
        setLocalStatus(res.ideStatus)
      }
      await onUpdated()
      showNotice.success(
        t('settings.reverseProxy.ide.restartDone', {
          name: confirmTarget.label,
          count: res.stopped.length,
        }),
      )
      setConfirmTarget(null)
    } catch (err) {
      showNotice.error(err)
    } finally {
      setRestarting(false)
    }
  }

  const copyCommand = async (cmd: string) => {
    try {
      await writeText(cmd)
      showNotice.success(t('settings.reverseProxy.ide.commandCopied'))
    } catch (err) {
      showNotice.error(err)
    }
  }

  const statusColor = (
    item: IdeStatusItem,
  ): 'success' | 'warning' | 'error' | 'default' => {
    if (!item.installed) return 'default'
    if (item.configStatus === 'failed') return 'error'
    if (item.restartRequired) return 'warning'
    if (item.processStatus === 'proxy_inherited') return 'success'
    if (item.processStatus === 'verification_unavailable') return 'warning'
    if (item.configStatus === 'configured' || item.configStatus === 'shell_env')
      return 'success'
    return 'default'
  }

  const processLabel = (item: IdeStatusItem) => {
    if (!item.installed)
      return t('settings.reverseProxy.ide.status.notInstalled')
    switch (item.processStatus) {
      case 'proxy_inherited':
        return t('settings.reverseProxy.ide.status.proxyInherited')
      case 'restart_required':
        return t('settings.reverseProxy.ide.status.restartRequired')
      case 'verification_unavailable':
        return t('settings.reverseProxy.ide.status.verificationUnavailable')
      case 'running':
        return t('settings.reverseProxy.ide.status.running')
      default:
        return t('settings.reverseProxy.ide.status.notRunning')
    }
  }

  const configLabel = (item: IdeStatusItem) => {
    switch (item.configStatus) {
      case 'configured':
        return t('settings.reverseProxy.ide.config.configured')
      case 'skipped':
        return t('settings.reverseProxy.ide.config.skipped')
      case 'shell_env':
        return t('settings.reverseProxy.ide.config.shellEnv')
      case 'failed':
        return t('settings.reverseProxy.ide.config.failed')
      default:
        return t('settings.reverseProxy.ide.status.notInstalled')
    }
  }

  return (
    <>
      <Stack sx={{ ...reverseProxyCard, p: 2 }} spacing={1.25}>
        <Stack
          direction="row"
          sx={{
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 1,
            flexWrap: 'wrap',
          }}
        >
          <Box>
            <Typography
              variant="subtitle1"
              sx={{ fontWeight: 700, fontSize: '1.05rem' }}
            >
              {t('settings.reverseProxy.ide.title')}
            </Typography>
            <Typography variant="caption" color="text.secondary">
              {t('settings.reverseProxy.ide.subtitle')}
            </Typography>
          </Box>
          <Button
            size="small"
            variant="outlined"
            startIcon={<RefreshRounded sx={{ fontSize: 16 }} />}
            disabled={!connected || blocked || inspecting}
            onClick={() => void runInspect()}
            sx={{ textTransform: 'none', borderRadius: 1.5 }}
          >
            {inspecting
              ? t('settings.reverseProxy.ide.checking')
              : t('settings.reverseProxy.ide.checkNow')}
          </Button>
        </Stack>

        {!connected && (
          <Typography variant="body2" color="text.secondary">
            {t('settings.reverseProxy.ide.connectHint')}
          </Typography>
        )}

        {connected && shell && (
          <Alert
            severity={
              shell.bashrc?.corrupted
                ? 'error'
                : shell.isBash === false ||
                    shell.bashrc?.needsMigration ||
                    (enabled && !shell.nonInteractiveOk)
                  ? 'warning'
                  : 'success'
            }
            sx={{ py: 0.4, borderRadius: 1.5 }}
          >
            {shell.bashrc?.corrupted
              ? t('settings.reverseProxy.ide.shellCorrupted')
              : shell.isBash === false
                ? t('settings.reverseProxy.ide.nonBashShell', {
                    shell: shell.loginShell,
                  })
                : shell.bashrc?.needsMigration
                  ? t('settings.reverseProxy.ide.shellNeedsMigration')
                  : enabled && shell.nonInteractiveOk
                    ? t('settings.reverseProxy.ide.shellReady', {
                        proxy: shell.nonInteractiveHttpProxy ?? '',
                      })
                    : enabled
                      ? t('settings.reverseProxy.ide.shellNotInherited')
                      : t('settings.reverseProxy.ide.shellStandby')}
          </Alert>
        )}

        {connected && current && (
          <Stack spacing={1}>
            {current.items.map((item) => (
              <Box
                key={item.id}
                sx={{
                  p: 1.25,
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
                    gap: 1,
                    flexWrap: 'wrap',
                  }}
                >
                  <Stack
                    direction="row"
                    spacing={1}
                    sx={{ alignItems: 'center', flexWrap: 'wrap' }}
                  >
                    <Typography variant="body2" sx={{ fontWeight: 600 }}>
                      {item.label}
                    </Typography>
                    <Chip
                      size="small"
                      label={processLabel(item)}
                      color={statusColor(item)}
                      variant={item.installed ? 'filled' : 'outlined'}
                      sx={{ height: 22, fontSize: '0.75rem' }}
                    />
                    <Chip
                      size="small"
                      label={configLabel(item)}
                      variant="outlined"
                      sx={{ height: 22, fontSize: '0.75rem' }}
                    />
                  </Stack>

                  {item.restartRequired && (
                    <Stack direction="row" spacing={0.75}>
                      {item.restartCommand && (
                        <Button
                          size="small"
                          startIcon={
                            <ContentCopyRounded sx={{ fontSize: 15 }} />
                          }
                          onClick={() => void copyCommand(item.restartCommand!)}
                          sx={{ textTransform: 'none', fontSize: '0.8rem' }}
                        >
                          {t('settings.reverseProxy.ide.copyRestartCmd')}
                        </Button>
                      )}
                      <Button
                        size="small"
                        color="warning"
                        variant="outlined"
                        startIcon={<RestartAltRounded sx={{ fontSize: 16 }} />}
                        disabled={blocked || restarting}
                        onClick={() => setConfirmTarget(item)}
                        sx={{ textTransform: 'none', fontSize: '0.8rem' }}
                      >
                        {t('settings.reverseProxy.ide.stopBackend')}
                      </Button>
                    </Stack>
                  )}
                </Stack>

                {item.processes.length > 0 && (
                  <Stack spacing={0.25} sx={{ mt: 0.75 }}>
                    {item.processes.map((proc) => (
                      <Typography
                        key={proc.pid}
                        variant="caption"
                        color="text.secondary"
                        sx={{ fontFamily: reverseProxyMonoFont }}
                      >
                        {`PID ${proc.pid} · ${proc.name}${proc.version ? ` (${proc.version})` : ''} · ${
                          proc.detectedProxy
                            ? `proxy=${proc.detectedProxy}`
                            : proc.verificationStatus ===
                                'verification_unavailable'
                              ? t(
                                  'settings.reverseProxy.ide.status.verificationUnavailable',
                                )
                              : t('settings.reverseProxy.ide.noProxyEnv')
                        }`}
                      </Typography>
                    ))}
                  </Stack>
                )}

                {item.restartRequired && (
                  <Typography
                    variant="caption"
                    sx={{
                      display: 'block',
                      mt: 0.5,
                      color: theme.palette.warning.main,
                    }}
                  >
                    {t('settings.reverseProxy.ide.restartGuidance', {
                      name: item.label,
                    })}
                  </Typography>
                )}

                {item.configError && (
                  <Typography
                    variant="caption"
                    sx={{
                      display: 'block',
                      mt: 0.5,
                      color: theme.palette.error.main,
                    }}
                  >
                    {item.configError}
                  </Typography>
                )}
              </Box>
            ))}
          </Stack>
        )}
      </Stack>

      <Dialog
        open={confirmTarget !== null}
        onClose={restarting ? undefined : () => setConfirmTarget(null)}
        fullWidth
        maxWidth="sm"
      >
        <DialogTitle>
          {t('settings.reverseProxy.ide.restartConfirmTitle', {
            name: confirmTarget?.label ?? '',
          })}
        </DialogTitle>
        <DialogContent>
          <DialogContentText>
            {t('settings.reverseProxy.ide.restartConfirmMessage', {
              name: confirmTarget?.label ?? '',
            })}
          </DialogContentText>
          {confirmTarget?.restartCommand && (
            <Box
              component="pre"
              sx={{
                mt: 1.5,
                p: 1.25,
                borderRadius: 1.5,
                bgcolor: alpha(
                  theme.palette.warning.main,
                  isDark ? 0.12 : 0.08,
                ),
                fontFamily: reverseProxyMonoFont,
                fontSize: '0.85rem',
                whiteSpace: 'pre-wrap',
                userSelect: 'text',
              }}
            >
              {confirmTarget.restartCommand}
            </Box>
          )}
        </DialogContent>
        <DialogActions>
          <Button disabled={restarting} onClick={() => setConfirmTarget(null)}>
            {t('settings.reverseProxy.actions.cancel')}
          </Button>
          <Button
            color="warning"
            variant="contained"
            disabled={restarting}
            onClick={() => void confirmRestart()}
          >
            {t('settings.reverseProxy.ide.confirmStopBackend')}
          </Button>
        </DialogActions>
      </Dialog>
    </>
  )
}
