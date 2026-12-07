import { RefreshRounded, SyncRounded } from '@mui/icons-material'
import {
  Alert,
  Box,
  Button,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  Typography,
  alpha,
  useTheme,
} from '@mui/material'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { showNotice } from '@/services/notice-service'
import {
  spbRefreshSshConfig,
  spbSyncSshConfig,
  type ProfileSyncStatus,
  type ReverseProxyProfile,
  type SshConfigSyncResult,
} from '@/services/reverse-proxy'

import { reverseProxyMonoFont } from './display'

const formatDiffValue = (value: unknown): string => {
  if (Array.isArray(value)) return value.join(', ') || '—'
  if (typeof value === 'boolean') return value ? 'yes' : 'no'
  if (value === null || value === undefined || value === '') return '—'
  return String(value)
}

export function SshConfigSyncDialog({
  open,
  onClose,
  profiles,
  syncStatuses,
  blocked,
  onSynced,
}: {
  open: boolean
  onClose: () => void
  profiles: ReverseProxyProfile[]
  syncStatuses: Record<string, ProfileSyncStatus>
  blocked: boolean
  onSynced: () => Promise<unknown>
}) {
  const { t } = useTranslation()
  const theme = useTheme()
  const [busy, setBusy] = useState(false)

  const orderedProfiles = [...profiles].sort((a, b) => {
    const rank = (p: ReverseProxyProfile) => {
      const st = syncStatuses[p.id]
      if (!st) return 5
      if (st.syncState === 'update_available') return 0
      if (st.syncState === 'migration_available') return 1
      if (st.keyStatus.status !== 'valid' && st.keyStatus.status !== 'empty') {
        return 2
      }
      if (
        st.syncState === 'source_missing' ||
        st.syncState === 'host_missing' ||
        st.syncState === 'parse_error' ||
        st.syncState === 'unsupported'
      ) {
        return 3
      }
      return st.configSource === 'ssh_config' ? 4 : 5
    }
    return rank(a) - rank(b)
  })

  const warnings = Array.from(
    new Set(
      Object.values(syncStatuses).flatMap((status) => status.warnings ?? []),
    ),
  )

  const syncableCount = orderedProfiles.filter((profile) => {
    const st = syncStatuses[profile.id]
    return (
      st?.syncState === 'update_available' ||
      st?.syncState === 'migration_available'
    )
  }).length

  const reportSummary = (result: SshConfigSyncResult) => {
    const msg = t('settings.reverseProxy.sshSync.summary', {
      updated: result.updated.length,
      skipped: result.skipped.length,
      conflicts: result.conflicts.length,
      failed: result.failed.length,
    })
    if (result.failed.length > 0) {
      showNotice.warning(msg)
    } else if (result.updated.length > 0) {
      showNotice.success(msg)
    } else {
      showNotice.info(msg)
    }
  }

  const runAction = async (action: () => Promise<unknown>) => {
    setBusy(true)
    try {
      await action()
      await onSynced()
    } catch (error) {
      showNotice.error(error)
    } finally {
      setBusy(false)
    }
  }

  const syncStateChip = (status?: ProfileSyncStatus) => {
    if (!status) return null
    const map: Record<
      ProfileSyncStatus['syncState'],
      {
        label: string
        color: 'default' | 'success' | 'warning' | 'error' | 'info'
      }
    > = {
      in_sync: {
        label: t('settings.reverseProxy.sshSync.states.inSync'),
        color: 'success',
      },
      update_available: {
        label: t('settings.reverseProxy.sshSync.states.updateAvailable'),
        color: 'warning',
      },
      migration_available: {
        label: t('settings.reverseProxy.sshSync.states.migrationAvailable'),
        color: 'info',
      },
      manual: {
        label: t('settings.reverseProxy.sshSync.states.manual'),
        color: 'default',
      },
      source_missing: {
        label: t('settings.reverseProxy.sshSync.states.sourceMissing'),
        color: 'error',
      },
      host_missing: {
        label: t('settings.reverseProxy.sshSync.states.hostMissing'),
        color: 'error',
      },
      parse_error: {
        label: t('settings.reverseProxy.sshSync.states.parseError'),
        color: 'error',
      },
      unsupported: {
        label: t('settings.reverseProxy.sshSync.states.unsupported'),
        color: 'warning',
      },
    }
    const item = map[status.syncState]
    return <Chip size="small" color={item.color} label={item.label} />
  }

  return (
    <Dialog
      open={open}
      onClose={busy ? undefined : onClose}
      fullWidth
      maxWidth="md"
    >
      <DialogTitle>
        <Stack
          direction="row"
          sx={{
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 1,
          }}
        >
          <Typography variant="h6" sx={{ fontWeight: 700 }}>
            {t('settings.reverseProxy.sshSync.title')}
          </Typography>
          <Stack direction="row" spacing={1}>
            <Button
              size="small"
              startIcon={<RefreshRounded fontSize="small" />}
              disabled={busy || blocked}
              onClick={() =>
                void runAction(async () => {
                  await spbRefreshSshConfig()
                  showNotice.info(t('settings.reverseProxy.sshSync.refreshed'))
                })
              }
            >
              {t('settings.reverseProxy.sshSync.refresh')}
            </Button>
            <Button
              size="small"
              variant="contained"
              disableElevation
              startIcon={<SyncRounded fontSize="small" />}
              disabled={busy || blocked || syncableCount === 0}
              onClick={() =>
                void runAction(async () => {
                  const res = await spbSyncSshConfig({
                    allLinked: true,
                    includeLegacy: true,
                  })
                  reportSummary(res)
                })
              }
            >
              {t('settings.reverseProxy.sshSync.syncAll', {
                count: syncableCount,
              })}
            </Button>
          </Stack>
        </Stack>
      </DialogTitle>
      <DialogContent dividers>
        <Stack spacing={1.5}>
          <Typography variant="body2" color="text.secondary">
            {t('settings.reverseProxy.sshSync.description')}
          </Typography>

          {warnings.length > 0 && (
            <Alert severity="warning" sx={{ borderRadius: 1.5 }}>
              <Stack spacing={0.5}>
                {warnings.map((warning) => (
                  <Typography key={warning} variant="caption">
                    {warning}
                  </Typography>
                ))}
              </Stack>
            </Alert>
          )}

          {orderedProfiles.length === 0 ? (
            <Typography variant="body2" color="text.secondary">
              {t('settings.reverseProxy.sshSync.empty')}
            </Typography>
          ) : (
            orderedProfiles.map((profile) => {
              const status = syncStatuses[profile.id]
              const keyBad =
                status &&
                status.keyStatus.status !== 'valid' &&
                status.keyStatus.status !== 'empty'
              const hasOverrides = Boolean(
                status?.changes.some((change) => change.overridden),
              )
              const canSyncLinked =
                status?.configSource === 'ssh_config' &&
                (status.syncState === 'update_available' || hasOverrides)
              const canLinkLegacy =
                status?.configSource === 'manual' &&
                Boolean(status.suggestedAlias)

              return (
                <Box
                  key={profile.id}
                  sx={{
                    p: 1.5,
                    borderRadius: 1.75,
                    border: `1px solid ${alpha(theme.palette.divider, 0.8)}`,
                    bgcolor: alpha(
                      theme.palette.background.default,
                      theme.palette.mode === 'dark' ? 0.35 : 0.6,
                    ),
                  }}
                >
                  <Stack
                    direction="row"
                    sx={{
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: 1,
                    }}
                  >
                    <Stack
                      direction="row"
                      spacing={0.75}
                      sx={{ alignItems: 'center', flexWrap: 'wrap' }}
                    >
                      <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
                        {profile.name}
                      </Typography>
                      <Chip
                        size="small"
                        variant="outlined"
                        label={
                          status?.configSource === 'ssh_config'
                            ? t('settings.reverseProxy.source.followHost', {
                                alias: status.sshHostAlias ?? profile.name,
                              })
                            : t('settings.reverseProxy.source.manual')
                        }
                      />
                      {syncStateChip(status)}
                      {keyBad && (
                        <Chip
                          size="small"
                          color="error"
                          variant="outlined"
                          label={t('settings.reverseProxy.keyAlert.badge')}
                        />
                      )}
                    </Stack>

                    <Stack direction="row" spacing={0.75}>
                      {canSyncLinked && (
                        <Button
                          size="small"
                          variant="contained"
                          disableElevation
                          disabled={busy || blocked}
                          onClick={() =>
                            void runAction(async () => {
                              const res = await spbSyncSshConfig({
                                profileId: profile.id,
                              })
                              reportSummary(res)
                            })
                          }
                        >
                          {t('settings.reverseProxy.sshSync.syncOne')}
                        </Button>
                      )}
                      {canSyncLinked && hasOverrides && (
                        <Button
                          size="small"
                          variant="outlined"
                          color="warning"
                          disabled={busy || blocked}
                          onClick={() =>
                            void runAction(async () => {
                              const res = await spbSyncSshConfig({
                                profileId: profile.id,
                                clearOverrides: true,
                              })
                              reportSummary(res)
                            })
                          }
                        >
                          {t(
                            'settings.reverseProxy.sshSync.overwriteOverrides',
                          )}
                        </Button>
                      )}
                      {canLinkLegacy && status?.suggestedAlias && (
                        <Button
                          size="small"
                          variant="contained"
                          disableElevation
                          disabled={busy || blocked}
                          onClick={() =>
                            void runAction(async () => {
                              const res = await spbSyncSshConfig({
                                profileId: profile.id,
                                linkLegacy: true,
                                alias: status.suggestedAlias ?? undefined,
                                sshConfigPath:
                                  status.suggestedConfigPath ?? undefined,
                              })
                              reportSummary(res)
                            })
                          }
                        >
                          {t('settings.reverseProxy.sshSync.linkAndSync')}
                        </Button>
                      )}
                    </Stack>
                  </Stack>

                  {status?.error && (
                    <Typography
                      variant="caption"
                      color="error"
                      sx={{ display: 'block', mt: 0.75 }}
                    >
                      {status.error}
                    </Typography>
                  )}

                  {keyBad && status?.keyStatus.reason && (
                    <Typography
                      variant="caption"
                      color="warning.main"
                      sx={{ display: 'block', mt: 0.5 }}
                    >
                      {status.keyStatus.reason}
                    </Typography>
                  )}

                  {status && status.changes.length > 0 && (
                    <Stack spacing={0.5} sx={{ mt: 1 }}>
                      {status.changes.map((change) => (
                        <Stack
                          key={change.field}
                          direction="row"
                          spacing={1}
                          sx={{
                            alignItems: 'center',
                            flexWrap: 'wrap',
                            fontFamily: reverseProxyMonoFont,
                            fontSize: '0.8125rem',
                          }}
                        >
                          <Chip
                            size="small"
                            label={change.field}
                            sx={{ height: 22, fontSize: '0.75rem' }}
                          />
                          <Typography
                            variant="caption"
                            color="text.secondary"
                            sx={{
                              fontFamily: reverseProxyMonoFont,
                              textDecoration: 'line-through',
                              overflowWrap: 'anywhere',
                            }}
                          >
                            {formatDiffValue(change.oldValue)}
                          </Typography>
                          <Typography variant="caption" color="text.secondary">
                            →
                          </Typography>
                          <Typography
                            variant="caption"
                            color="primary.main"
                            sx={{
                              fontFamily: reverseProxyMonoFont,
                              fontWeight: 600,
                              overflowWrap: 'anywhere',
                            }}
                          >
                            {formatDiffValue(change.newValue)}
                          </Typography>
                          {change.overridden && (
                            <Chip
                              size="small"
                              color="warning"
                              variant="outlined"
                              label={t(
                                'settings.reverseProxy.sshSync.manualOverride',
                              )}
                              sx={{ height: 20, fontSize: '0.7rem' }}
                            />
                          )}
                        </Stack>
                      ))}
                    </Stack>
                  )}
                </Box>
              )
            })
          )}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button disabled={busy} onClick={onClose}>
          {t('settings.reverseProxy.actions.close')}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
