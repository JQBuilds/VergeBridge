import {
  AddRounded,
  ContentCopyRounded,
  DeleteOutlineRounded,
  FileUploadOutlined,
  HelpOutlineRounded,
  MoreHoriz,
  PublicOutlined,
  SyncRounded,
  TuneRounded,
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
  IconButton,
  Menu,
  MenuItem,
  Stack,
  TextField,
  Tooltip,
  Typography,
  alpha,
  useTheme,
} from '@mui/material'
import { writeText } from '@tauri-apps/plugin-clipboard-manager'
import { open } from '@tauri-apps/plugin-dialog'
import { useLockFn } from 'ahooks'
import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate, useSearchParams } from 'react-router'

import { showNotice } from '@/services/notice-service'
import {
  DEFAULT_DIRECT_DOMAINS,
  KEY_AUTH,
  PASSWORD_AUTH,
  spbClearLogs,
  spbConnect,
  spbDeleteProfile,
  spbDisable,
  spbDisconnect,
  spbEnable,
  spbGetMixedPort,
  spbImportProfiles,
  spbPatchProfile,
  spbProbeLocal,
  spbRefreshSshAgent,
  spbRefreshSshConfig,
  spbSaveProfile,
  spbSaveSettings,
  spbSyncSshConfig,
  spbTestProxy,
  spbUninstall,
  spbValidateKeyPath,
  useReverseProxyMixedPort,
  type KeyValidationResult,
  type ReverseProxyProfile,
  type ReverseProxySnapshot,
} from '@/services/reverse-proxy'
import { formatReverseProxyError } from '@/utils/reverse-proxy-error'

import {
  formatEndpoint,
  getReverseProxySurfaces,
  reverseProxyCard,
  reverseProxyMonoFont,
} from './display'
import { IdeStatusPanel } from './ide-status-panel'
import {
  hasUnsavedChanges,
  resolveInitialProfileId,
  resolveKeyPickerDefaultDir,
} from './profile-helpers'
import { SshConfigSyncDialog } from './ssh-config-sync-dialog'
import { StatusOverview } from './status-overview'

const SYNC_COMMAND = 'source "$HOME/.config/ssh-proxy-bridge/proxy.sh"'

export function ReverseProxyWorkspace({
  snapshot,
  refresh,
  unavailable,
}: {
  snapshot: ReverseProxySnapshot
  refresh: () => Promise<unknown>
  unavailable: boolean
}) {
  const [search, setSearch] = useSearchParams()
  const [selection, setSelection] = useState(search.get('reverseProxyProfile'))
  const resolvedId = resolveInitialProfileId({
    searchSelection: selection,
    activeProfileId: snapshot.activeProfileId,
    lastSelectedProfileId: snapshot.globalSettings.lastSelectedProfileId,
    profiles: snapshot.profiles,
  })
  const profile = resolvedId
    ? snapshot.profiles.find(({ id }) => id === resolvedId)
    : undefined
  const select = (id: string) => {
    setSelection(id)
    setSearch(id ? { reverseProxyProfile: id } : {}, { replace: true })
    if (id && id !== snapshot.globalSettings.lastSelectedProfileId) {
      void spbSaveSettings({ lastSelectedProfileId: id }).catch(() => {})
    }
  }
  return (
    <ProfileWorkspace
      key={profile?.id ?? ''}
      profile={profile}
      select={select}
      snapshot={snapshot}
      refresh={refresh}
      unavailable={unavailable}
    />
  )
}

function ProfileWorkspace({
  profile,
  select,
  snapshot,
  refresh,
  unavailable,
}: {
  profile?: ReverseProxyProfile
  select: (id: string) => void
  snapshot: ReverseProxySnapshot
  refresh: () => Promise<unknown>
  unavailable: boolean
}) {
  const { t, i18n } = useTranslation()
  const theme = useTheme()
  const isDark = theme.palette.mode === 'dark'
  const surfaces = getReverseProxySurfaces(isDark)
  const navigate = useNavigate()
  const [edits, setEdits] = useState<Partial<ReverseProxyProfile>>({})
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [saveState, setSaveState] = useState<
    'saved' | 'saving' | 'save_failed'
  >('saved')
  const [saveError, setSaveError] = useState<string | null>(null)
  const [localKeyStatus, setLocalKeyStatus] =
    useState<KeyValidationResult | null>(null)
  const [syncDialogOpen, setSyncDialogOpen] = useState(false)
  const [migrationBannerDismissed, setMigrationBannerDismissed] =
    useState(false)
  const [menu, setMenu] = useState<HTMLElement | null>(null)
  const [confirmation, setConfirmation] = useState<
    'delete' | 'uninstall' | 'help' | null
  >(null)
  const { globalSettings, profiles, state, activity } = snapshot
  const syncStatuses = snapshot.profileSyncStatuses ?? {}
  const currentSyncStatus = profile ? syncStatuses[profile.id] : undefined
  const currentAuthStatus = currentSyncStatus?.authStatus
  const pendingSyncCount = profiles.filter((item) => {
    const st = syncStatuses[item.id]
    return (
      st?.syncState === 'update_available' ||
      st?.syncState === 'migration_available'
    )
  }).length
  const { data: mixedPort, mutate: refreshMixedPort } =
    useReverseProxyMixedPort(globalSettings.autoSyncMixedPort)
  const draft: ReverseProxyProfile = {
    ...(profile ?? {
      id: '',
      name: t('settings.reverseProxy.profiles.defaultName'),
      host: '',
      username: '',
      port: 22,
      auth: PASSWORD_AUTH,
      key_path: '',
      proxy_host: '127.0.0.1',
      proxy_port: 7890,
      remote_port: 17890,
      smart_routing: true,
      stable_relay: true,
      vscode_proxy: false,
      direct_domains: DEFAULT_DIRECT_DOMAINS,
    }),
    ...edits,
  }
  const effectivePort = mixedPort ?? draft.proxy_port
  const connected = state === 'connected' || state === 'enabled'
  const blocked = unavailable || busy || Boolean(activity)
  const unsaved = hasUnsavedChanges(profile, edits)
  const effectiveSaveState =
    saveState === 'saving'
      ? 'saving'
      : saveState === 'save_failed'
        ? 'save_failed'
        : unsaved
          ? 'unsaved'
          : 'saved'
  const effectiveKeyStatus =
    edits.key_path !== undefined
      ? localKeyStatus
      : (currentSyncStatus?.keyStatus ?? null)
  const keyStatusInvalid =
    draft.auth === KEY_AUTH &&
    effectiveKeyStatus !== null &&
    effectiveKeyStatus.status !== 'valid' &&
    effectiveKeyStatus.status !== 'empty'
  const activeProfile = profiles.find(
    ({ id }) => id === snapshot.activeProfileId,
  )
  const update = <Key extends keyof ReverseProxyProfile>(
    key: Key,
    value: ReverseProxyProfile[Key],
  ) => {
    if (saveState === 'save_failed') {
      setSaveState('saved')
      setSaveError(null)
    }
    setEdits((current) => ({ ...current, [key]: value }))
  }
  const withLivePort = async () =>
    globalSettings.autoSyncMixedPort
      ? { ...draft, proxy_port: await spbGetMixedPort() }
      : draft

  const run = useLockFn(
    async (action: () => Promise<unknown>, reload = true) => {
      setBusy(true)
      try {
        await action()
        if (reload) await refresh()
      } catch (error) {
        showNotice.error(error)
      } finally {
        setBusy(false)
      }
    },
  )
  const save = async () => {
    setSaveState('saving')
    try {
      const result = await spbSaveProfile(await withLivePort())
      await refresh()
      select(result.profile.id)
      setEdits({})
      setLocalKeyStatus(null)
      setSaveState('saved')
      setSaveError(null)
      showNotice.success(t('settings.reverseProxy.feedback.saved'))
      return result.profile
    } catch (error) {
      setSaveState('save_failed')
      const formatted = formatReverseProxyError(error, t)
      setSaveError(formatted.detail || formatted.summary)
      throw error
    }
  }
  const persistKeyPath = async (
    nextPath: string,
    options?: { fromPicker?: boolean },
  ) => {
    const cleaned = nextPath.trim()
    if (!profile) {
      if (!cleaned) {
        update('key_path', '')
        setLocalKeyStatus({
          status: 'empty',
          expandedPath: '',
          parentDir: '',
          reason: '',
        })
        return
      }
      const validation = await spbValidateKeyPath(cleaned)
      if (validation.status !== 'valid') {
        setLocalKeyStatus(validation)
        showNotice.error(
          validation.reason || t('settings.reverseProxy.keyAlert.invalid'),
        )
        return
      }
      update('key_path', cleaned)
      setLocalKeyStatus(validation)
      return
    }
    setSaveState('saving')
    try {
      await spbPatchProfile(
        profile.id,
        { key_path: cleaned, auth: KEY_AUTH },
        {
          markManualOverride:
            (draft.config_source ?? 'manual') === 'ssh_config',
        },
      )
      setEdits((current) => {
        const next = { ...current }
        delete next.key_path
        delete next.auth
        return next
      })
      setLocalKeyStatus(null)
      setSaveState('saved')
      setSaveError(null)
      await refresh()
      showNotice.success(
        cleaned
          ? t('settings.reverseProxy.feedback.keyAutoSaved')
          : t('settings.reverseProxy.feedback.agentEnabled'),
      )
    } catch (error) {
      setSaveState('save_failed')
      const formatted = formatReverseProxyError(error, t)
      const message = formatted.detail || formatted.summary
      setSaveError(message)
      if (options?.fromPicker) {
        setEdits((current) => {
          const next = { ...current }
          delete next.key_path
          return next
        })
      }
      showNotice.error(message)
    }
  }
  const connect = async () => {
    // Give unsaved connections the same identity as the profile when it is later saved.
    const id = draft.id || crypto.randomUUID().replaceAll('-', '')
    await spbConnect({ ...(await withLivePort()), id }, secret)
    if (profile) {
      setEdits((current) => {
        const next = { ...current }
        delete next.key_path
        delete next.auth
        return next
      })
    } else {
      update('id', id)
    }
    setSecret('')
  }
  const saveAndConnect = async () => {
    const saved = await save()
    await spbConnect(saved, secret)
    setSecret('')
  }
  const importProfiles = async () => {
    const path = await open({
      multiple: false,
      directory: false,
      defaultPath: snapshot.defaultSshConfigPath ?? snapshot.defaultSshDir,
      title: t('settings.reverseProxy.profiles.import'),
    })
    if (!path) return
    const result = await spbImportProfiles(path)
    await refresh()
    if (result.added[0]) select(result.added[0].id)
    showNotice.info(
      t('settings.reverseProxy.feedback.imported', {
        added: result.added.length,
        duplicates: result.duplicates.length,
        skipped: result.skipped.length,
      }),
    )
    if ((result.updatable?.length ?? 0) > 0) {
      setSyncDialogOpen(true)
    }
  }
  const chooseKey = async () => {
    const defaultPath = resolveKeyPickerDefaultDir({
      currentKeyPath: draft.key_path,
      keyPathValid: effectiveKeyStatus?.status === 'valid',
      lastKeyDirectory: globalSettings.lastKeyDirectory,
      defaultSshDir: snapshot.defaultSshDir,
    })
    const path = await open({
      multiple: false,
      directory: false,
      defaultPath,
      title: t('settings.reverseProxy.fields.keyPath'),
    })
    if (!path) return
    await persistKeyPath(path, { fromPicker: true })
  }
  const syncCurrentProfile = async () => {
    if (!profile) return
    const isManual = (currentSyncStatus?.configSource ?? 'manual') === 'manual'
    const result = await spbSyncSshConfig({
      profileId: profile.id,
      ...(isManual && currentSyncStatus?.suggestedAlias
        ? {
            linkLegacy: true,
            alias: currentSyncStatus.suggestedAlias,
            sshConfigPath: currentSyncStatus.suggestedConfigPath ?? undefined,
          }
        : {}),
    })
    setEdits((current) => {
      const next = { ...current }
      delete next.key_path
      delete next.host
      delete next.port
      delete next.username
      return next
    })
    setLocalKeyStatus(null)
    await refresh()
    showNotice[result.failed.length > 0 ? 'warning' : 'success'](
      t('settings.reverseProxy.sshSync.summary', {
        updated: result.updated.length,
        skipped: result.skipped.length,
        conflicts: result.conflicts.length,
        failed: result.failed.length,
      }),
    )
  }
  const syncAllProfiles = async () => {
    const result = await spbSyncSshConfig({
      allLinked: true,
      includeLegacy: true,
    })
    await refresh()
    showNotice[result.failed.length > 0 ? 'warning' : 'success'](
      t('settings.reverseProxy.sshSync.summary', {
        updated: result.updated.length,
        skipped: result.skipped.length,
        conflicts: result.conflicts.length,
        failed: result.failed.length,
      }),
    )
  }
  const switchToManualMode = async () => {
    if (!profile) return
    await spbPatchProfile(profile.id, { config_source: 'manual' })
    await refresh()
    showNotice.info(t('settings.reverseProxy.source.switchedToManual'))
  }
  const refreshSshConfigNow = async () => {
    await spbRefreshSshConfig()
    await refresh()
    showNotice.info(t('settings.reverseProxy.sshSync.refreshed'))
  }
  const refreshSshAgentNow = async () => {
    await spbRefreshSshAgent()
    await refresh()
    showNotice.info(t('settings.reverseProxy.authStatus.refreshed'))
  }
  const syncPort = async () => {
    const port = await spbGetMixedPort()
    await refreshMixedPort(port, false)
    update('proxy_port', port)
  }
  const probe = async () => {
    const { proxy_host, proxy_port } = await withLivePort()
    const result = await spbProbeLocal(proxy_host.trim(), proxy_port)
    showNotice[result.reachable ? 'success' : 'warning'](
      t(`settings.reverseProxy.localState.${result.localState}`),
    )
  }
  const confirm = async () => {
    if (confirmation === 'delete' && profile) {
      const result = await spbDeleteProfile(profile.id)
      await refresh()
      select(result.profiles[0]?.id ?? '')
    }
    if (confirmation === 'uninstall') await spbUninstall()
    setConfirmation(null)
  }
  const adjustPolicy = () => {
    void navigate({
      pathname: '/settings',
      search: profile
        ? new URLSearchParams({ reverseProxyProfile: profile.id }).toString()
        : '',
      hash: '#reverse-proxy-settings',
    })
  }
  const sessionServer =
    activeProfile ?? (draft.id === snapshot.activeProfileId ? draft : undefined)
  const server = snapshot.activeProfileId ? sessionServer : draft
  const local = snapshot.proxyHost
    ? formatEndpoint(snapshot.proxyHost, snapshot.proxyPort)
    : formatEndpoint(draft.proxy_host, effectivePort)
  const tunnel = formatEndpoint(
    '127.0.0.1',
    snapshot.remotePort ?? draft.remote_port,
  )
  const canDelete = !!profile && state === 'disconnected' && !blocked
  const date = new Intl.DateTimeFormat(i18n.language, { timeStyle: 'medium' })
  const logOccurrences = new Map<string, number>()
  const title =
    confirmation && t(`settings.reverseProxy.dialog.${confirmation}Title`)

  const softInputSx = {
    '& .MuiOutlinedInput-root': {
      borderRadius: 1.5,
      fontSize: '1rem',
      fontVariantNumeric: 'tabular-nums',
      bgcolor: surfaces.inputBg,
      transition: 'background-color 0.15s ease, border-color 0.15s ease',
      '& fieldset': {
        borderColor: surfaces.inputBorder,
      },
      '&:hover fieldset': {
        borderColor: surfaces.inputHoverBorder,
      },
      '&.Mui-focused': {
        bgcolor: surfaces.inputFocusBg,
      },
      '&.Mui-disabled': {
        bgcolor: surfaces.inputDisabledBg,
        '& fieldset': {
          borderColor: surfaces.hairline,
        },
      },
    },
    '& .MuiInputBase-input': {
      py: 1,
      px: 1.25,
    },
  }

  const quietActionSx = {
    textTransform: 'none',
    borderRadius: 1.5,
    px: 1,
    fontSize: '0.875rem',
    fontWeight: 500,
    color: 'text.secondary',
    '&:hover': {
      color: 'text.primary',
      bgcolor: surfaces.subtleBg,
    },
  }

  const softActionBtnSx = {
    borderRadius: 1.75,
    px: 2.25,
    py: 0.75,
    fontSize: '1rem',
    fontWeight: 600,
    textTransform: 'none',
    '&.Mui-disabled': {
      bgcolor: surfaces.disabledBtnBg,
      color: surfaces.disabledBtnText,
      borderColor: 'transparent',
    },
  }

  const labeledField = (label: string, control: ReactNode) => (
    <Box sx={{ minWidth: 0 }}>
      <Typography
        variant="caption"
        color="text.secondary"
        sx={{
          display: 'block',
          mb: 0.5,
          fontSize: '0.875rem',
          fontWeight: 500,
        }}
      >
        {label}
      </Typography>
      {control}
    </Box>
  )

  const field = (
    key: 'name' | 'username' | 'host' | 'proxy_host' | 'key_path',
    label: string,
  ) =>
    labeledField(
      label,
      <TextField
        fullWidth
        size="small"
        disabled={busy}
        value={draft[key]}
        sx={softInputSx}
        onChange={(event) => update(key, event.target.value)}
      />,
    )

  const portField = (
    key: 'port' | 'proxy_port' | 'remote_port',
    label: string,
    auto = false,
  ) =>
    labeledField(
      label,
      <TextField
        fullWidth
        size="small"
        type="number"
        disabled={auto || busy}
        value={(auto ? effectivePort : draft[key]) || ''}
        sx={softInputSx}
        slotProps={{
          htmlInput: {
            min: key === 'remote_port' ? 1024 : 1,
            max: 65535,
            step: 1,
          },
        }}
        onChange={(event) => update(key, Number(event.target.value))}
      />,
    )

  const policyChip = (label: string, active: boolean) => (
    <Chip
      size="small"
      label={label}
      sx={{
        height: 28,
        borderRadius: 1.5,
        fontSize: '0.875rem',
        fontWeight: active ? 600 : 400,
        bgcolor: active
          ? alpha(theme.palette.primary.main, isDark ? 0.16 : 0.08)
          : surfaces.pillBg,
        color: active ? 'primary.main' : 'text.secondary',
        border: `1px solid ${
          active
            ? alpha(theme.palette.primary.main, isDark ? 0.28 : 0.18)
            : surfaces.pillBorder
        }`,
      }}
    />
  )

  return (
    <>
      <Stack spacing={1.5}>
        <Stack
          direction="row"
          sx={{
            ...reverseProxyCard,
            px: 1.75,
            py: 0.9,
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 1,
          }}
        >
          <Stack
            direction="row"
            spacing={0.75}
            sx={{ alignItems: 'center', flexWrap: 'wrap', minWidth: 0 }}
          >
            <Typography
              variant="caption"
              color="text.secondary"
              sx={{ fontWeight: 600, fontSize: '0.875rem' }}
            >
              {t('settings.reverseProxy.profiles.title')}
            </Typography>
            <Box
              component="span"
              sx={{
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                minWidth: 24,
                height: 24,
                px: 0.6,
                mr: 0.5,
                borderRadius: 999,
                fontSize: '0.875rem',
                fontWeight: 600,
                bgcolor: surfaces.pillBg,
                color: 'text.secondary',
              }}
            >
              {profiles.length}
            </Box>
            {profiles.map((item) => {
              const selected = profile?.id === item.id
              const isActive = snapshot.activeProfileId === item.id
              const itemSync = syncStatuses[item.id]
              const itemNeedsAttention =
                itemSync &&
                (itemSync.syncState === 'update_available' ||
                  itemSync.syncState === 'migration_available' ||
                  (itemSync.keyStatus.status !== 'valid' &&
                    itemSync.keyStatus.status !== 'empty'))
              return (
                <Tooltip
                  key={item.id}
                  title={formatEndpoint(item.host, item.port)}
                  placement="top"
                >
                  <Button
                    size="small"
                    disabled={busy}
                    onClick={() => select(item.id)}
                    sx={{
                      px: 1.35,
                      py: 0.4,
                      minWidth: 0,
                      borderRadius: 1.5,
                      textTransform: 'none',
                      fontSize: '1rem',
                      fontWeight: selected ? 600 : 500,
                      color: selected ? 'primary.main' : 'text.secondary',
                      bgcolor: selected
                        ? alpha(
                            theme.palette.primary.main,
                            isDark ? 0.16 : 0.09,
                          )
                        : 'transparent',
                      border: `1px solid ${
                        selected
                          ? alpha(
                              theme.palette.primary.main,
                              isDark ? 0.3 : 0.22,
                            )
                          : 'transparent'
                      }`,
                      '&:hover': {
                        color: selected ? 'primary.main' : 'text.primary',
                        bgcolor: selected
                          ? alpha(
                              theme.palette.primary.main,
                              isDark ? 0.22 : 0.13,
                            )
                          : surfaces.subtleBg,
                      },
                    }}
                  >
                    {isActive && (
                      <Box
                        sx={{
                          width: 7,
                          height: 7,
                          borderRadius: '50%',
                          bgcolor: 'success.main',
                          mr: 0.75,
                          flexShrink: 0,
                        }}
                      />
                    )}
                    {item.name}
                    {itemNeedsAttention && (
                      <Box
                        sx={{
                          width: 6,
                          height: 6,
                          borderRadius: '50%',
                          bgcolor: 'warning.main',
                          ml: 0.65,
                          flexShrink: 0,
                        }}
                      />
                    )}
                  </Button>
                </Tooltip>
              )
            })}
            {!profile && (
              <Chip
                size="small"
                color="primary"
                variant="outlined"
                label={t('settings.reverseProxy.profiles.new')}
                sx={{
                  height: 30,
                  borderRadius: 1.5,
                  fontSize: '0.875rem',
                  fontWeight: 600,
                }}
              />
            )}
          </Stack>

          <Stack
            direction="row"
            spacing={0.5}
            sx={{ alignItems: 'center', flexWrap: 'wrap' }}
          >
            <Button
              size="small"
              startIcon={<AddRounded sx={{ fontSize: 16 }} />}
              disabled={busy}
              onClick={() => {
                select('')
                setEdits({})
                setSecret('')
              }}
              sx={quietActionSx}
            >
              {t('settings.reverseProxy.profiles.new')}
            </Button>
            <Button
              size="small"
              startIcon={<FileUploadOutlined sx={{ fontSize: 16 }} />}
              disabled={blocked}
              onClick={() => void run(importProfiles, false)}
              sx={quietActionSx}
            >
              {t('settings.reverseProxy.profiles.import')}
            </Button>
            <Button
              size="small"
              startIcon={<SyncRounded sx={{ fontSize: 16 }} />}
              disabled={blocked}
              onClick={() => setSyncDialogOpen(true)}
              sx={{
                ...quietActionSx,
                ...(pendingSyncCount > 0
                  ? {
                      color: 'warning.main',
                      fontWeight: 600,
                    }
                  : {}),
              }}
            >
              {t('settings.reverseProxy.sshSync.button')}
              {pendingSyncCount > 0 && (
                <Box
                  component="span"
                  sx={{
                    ml: 0.5,
                    px: 0.6,
                    borderRadius: 999,
                    fontSize: '0.75rem',
                    bgcolor: alpha(theme.palette.warning.main, 0.18),
                    color: 'warning.main',
                  }}
                >
                  {pendingSyncCount}
                </Box>
              )}
            </Button>
            <Button
              size="small"
              startIcon={<DeleteOutlineRounded sx={{ fontSize: 16 }} />}
              disabled={!canDelete}
              onClick={() => setConfirmation('delete')}
              sx={{
                ...quietActionSx,
                '&:hover': {
                  color: 'error.main',
                  bgcolor: alpha(theme.palette.error.main, 0.08),
                },
              }}
            >
              {t('settings.reverseProxy.profiles.delete')}
            </Button>
            <Tooltip title={t('settings.reverseProxy.dialog.helpTitle')}>
              <IconButton
                size="small"
                aria-label={t('settings.reverseProxy.dialog.helpTitle')}
                onClick={() => setConfirmation('help')}
                sx={{ color: 'text.secondary' }}
              >
                <HelpOutlineRounded fontSize="small" />
              </IconButton>
            </Tooltip>
          </Stack>
        </Stack>

        <StatusOverview
          snapshot={snapshot}
          server={formatEndpoint(server?.host, server?.port)}
          tunnel={tunnel}
          proxy={local}
        />

        {!migrationBannerDismissed && pendingSyncCount > 0 && (
          <Alert
            severity="info"
            onClose={() => setMigrationBannerDismissed(true)}
            action={
              <Stack direction="row" spacing={0.75}>
                <Button
                  size="small"
                  color="inherit"
                  disabled={blocked}
                  onClick={() => setSyncDialogOpen(true)}
                >
                  {t('settings.reverseProxy.sshSync.reviewAndSync')}
                </Button>
                <Button
                  size="small"
                  variant="outlined"
                  color="inherit"
                  disabled={blocked}
                  onClick={() => void run(syncAllProfiles, false)}
                >
                  {t('settings.reverseProxy.sshSync.syncAllShort')}
                </Button>
              </Stack>
            }
            sx={{
              borderRadius: 2,
              py: 0.5,
              alignItems: 'center',
              border: `1px solid ${alpha(theme.palette.info.main, 0.25)}`,
            }}
          >
            {t('settings.reverseProxy.sshSync.banner', {
              count: pendingSyncCount,
            })}
          </Alert>
        )}

        {snapshot.error && (
          <Alert
            severity="error"
            sx={{
              borderRadius: 2,
              py: 0.5,
              alignItems: 'center',
              border: `1px solid ${alpha(theme.palette.error.main, 0.2)}`,
            }}
          >
            {snapshot.error}
          </Alert>
        )}

        <Box
          sx={{
            display: 'grid',
            gridTemplateColumns: {
              xs: 'minmax(0, 1fr)',
              lg: 'minmax(0, 1.55fr) minmax(0, 1fr)',
            },
            gap: 1.5,
            alignItems: 'stretch',
          }}
        >
          <Stack sx={{ ...reverseProxyCard, p: 2.25 }} spacing={1.4}>
            <Stack
              direction="row"
              sx={{
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 1,
              }}
            >
              <Stack
                direction="row"
                spacing={0.75}
                sx={{ alignItems: 'center', flexWrap: 'wrap' }}
              >
                <Typography
                  variant="subtitle1"
                  sx={{ fontWeight: 700, fontSize: '1.125rem' }}
                >
                  {t('settings.reverseProxy.connection.title')}
                </Typography>
                {profile && (
                  <Chip
                    size="small"
                    color={
                      effectiveSaveState === 'save_failed'
                        ? 'error'
                        : effectiveSaveState === 'unsaved'
                          ? 'warning'
                          : effectiveSaveState === 'saving'
                            ? 'info'
                            : 'success'
                    }
                    variant="outlined"
                    label={t(
                      effectiveSaveState === 'saving'
                        ? 'settings.reverseProxy.saveState.saving'
                        : effectiveSaveState === 'save_failed'
                          ? 'settings.reverseProxy.saveState.failed'
                          : effectiveSaveState === 'unsaved'
                            ? 'settings.reverseProxy.saveState.unsaved'
                            : 'settings.reverseProxy.saveState.saved',
                    )}
                    sx={{ height: 24, fontSize: '0.75rem' }}
                  />
                )}
              </Stack>
              <Button
                size="small"
                disabled={blocked}
                onClick={() => void run(save, false)}
                sx={{
                  ...quietActionSx,
                  color: 'primary.main',
                  px: 1.25,
                  '&:hover': {
                    bgcolor: alpha(theme.palette.primary.main, 0.08),
                  },
                }}
              >
                {t('settings.reverseProxy.actions.saveProfile')}
              </Button>
            </Stack>

            {profile && (
              <Stack
                direction="row"
                spacing={0.75}
                sx={{
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  px: 1.25,
                  py: 0.75,
                  borderRadius: 1.5,
                  bgcolor: surfaces.subtleBg,
                  border: `1px solid ${surfaces.hairline}`,
                }}
              >
                <Stack
                  direction="row"
                  spacing={0.75}
                  sx={{ alignItems: 'center', flexWrap: 'wrap' }}
                >
                  <Chip
                    size="small"
                    color={
                      currentSyncStatus?.configSource === 'ssh_config'
                        ? 'primary'
                        : 'default'
                    }
                    variant="outlined"
                    label={
                      currentSyncStatus?.configSource === 'ssh_config'
                        ? t('settings.reverseProxy.source.followHost', {
                            alias:
                              currentSyncStatus.sshHostAlias ?? profile.name,
                          })
                        : t('settings.reverseProxy.source.manual')
                    }
                    sx={{ height: 24, fontSize: '0.75rem' }}
                  />
                  {currentSyncStatus?.syncState === 'update_available' && (
                    <Chip
                      size="small"
                      color="warning"
                      label={t(
                        'settings.reverseProxy.sshSync.states.updateAvailable',
                      )}
                      sx={{ height: 24, fontSize: '0.75rem' }}
                    />
                  )}
                  {currentSyncStatus?.syncState === 'migration_available' && (
                    <Chip
                      size="small"
                      color="info"
                      label={t(
                        'settings.reverseProxy.sshSync.states.migrationAvailable',
                      )}
                      sx={{ height: 24, fontSize: '0.75rem' }}
                    />
                  )}
                </Stack>
                <Stack direction="row" spacing={0.5}>
                  {(currentSyncStatus?.syncState === 'update_available' ||
                    currentSyncStatus?.syncState === 'migration_available') && (
                    <Button
                      size="small"
                      disabled={blocked}
                      onClick={() => void run(syncCurrentProfile, false)}
                      sx={{
                        ...quietActionSx,
                        py: 0.15,
                        color: 'primary.main',
                        fontSize: '0.8125rem',
                      }}
                    >
                      {currentSyncStatus.configSource === 'ssh_config'
                        ? t('settings.reverseProxy.sshSync.syncOne')
                        : t('settings.reverseProxy.sshSync.linkAndSync')}
                    </Button>
                  )}
                  {currentSyncStatus?.configSource === 'ssh_config' ? (
                    <Button
                      size="small"
                      disabled={blocked}
                      onClick={() => void run(switchToManualMode, false)}
                      sx={{ ...quietActionSx, py: 0.15, fontSize: '0.8125rem' }}
                    >
                      {t('settings.reverseProxy.source.switchToManual')}
                    </Button>
                  ) : (
                    currentSyncStatus?.suggestedAlias &&
                    currentSyncStatus.syncState !== 'migration_available' && (
                      <Button
                        size="small"
                        disabled={blocked}
                        onClick={() => void run(syncCurrentProfile, false)}
                        sx={{
                          ...quietActionSx,
                          py: 0.15,
                          fontSize: '0.8125rem',
                        }}
                      >
                        {t('settings.reverseProxy.source.followSshConfig')}
                      </Button>
                    )
                  )}
                </Stack>
              </Stack>
            )}

            {effectiveSaveState === 'save_failed' && saveError && (
              <Alert severity="error" sx={{ borderRadius: 1.5, py: 0.25 }}>
                {saveError}
              </Alert>
            )}

            <Box
              sx={{
                display: 'grid',
                gap: 1.25,
                gridTemplateColumns: {
                  xs: 'minmax(0, 1fr)',
                  sm: 'repeat(2, minmax(0, 1fr))',
                },
              }}
            >
              {field('name', t('settings.reverseProxy.fields.name'))}
              {field('username', t('settings.reverseProxy.fields.username'))}
            </Box>

            <Box
              sx={{
                display: 'grid',
                gap: 1.25,
                gridTemplateColumns: {
                  xs: 'minmax(0, 1fr)',
                  sm: 'minmax(0, 2.2fr) minmax(96px, 1fr)',
                },
              }}
            >
              {field('host', t('settings.reverseProxy.fields.host'))}
              {portField('port', t('settings.reverseProxy.fields.sshPort'))}
            </Box>

            <Box
              sx={{
                display: 'grid',
                gap: 1.25,
                gridTemplateColumns: {
                  xs: 'minmax(0, 1fr)',
                  sm: 'repeat(2, minmax(0, 1fr))',
                },
              }}
            >
              {labeledField(
                t('settings.reverseProxy.fields.auth'),
                <TextField
                  select
                  fullWidth
                  size="small"
                  disabled={busy}
                  value={draft.auth}
                  sx={softInputSx}
                  onChange={(event) => {
                    update(
                      'auth',
                      event.target.value === KEY_AUTH
                        ? KEY_AUTH
                        : PASSWORD_AUTH,
                    )
                    setSecret('')
                  }}
                >
                  <MenuItem value={PASSWORD_AUTH}>
                    {t('settings.reverseProxy.fields.passwordAuth')}
                  </MenuItem>
                  <MenuItem value={KEY_AUTH}>
                    {t('settings.reverseProxy.fields.keyAuth')}
                  </MenuItem>
                </TextField>,
              )}
              {labeledField(
                t(
                  draft.auth === PASSWORD_AUTH
                    ? 'settings.reverseProxy.fields.password'
                    : 'settings.reverseProxy.fields.passphrase',
                ),
                <TextField
                  fullWidth
                  size="small"
                  type="password"
                  disabled={busy}
                  autoComplete="off"
                  placeholder={
                    draft.auth === KEY_AUTH &&
                    currentAuthStatus?.passphraseOptional
                      ? t(
                          'settings.reverseProxy.authStatus.passphraseOptionalPlaceholder',
                        )
                      : undefined
                  }
                  value={secret}
                  sx={softInputSx}
                  onChange={(event) => setSecret(event.target.value)}
                />,
              )}
            </Box>

            {draft.auth === KEY_AUTH && (
              <Stack spacing={1}>
                <Stack
                  direction="row"
                  spacing={1}
                  sx={{ alignItems: 'flex-end' }}
                >
                  <Box sx={{ flex: 1, minWidth: 0 }}>
                    {labeledField(
                      t('settings.reverseProxy.fields.keyPath'),
                      <TextField
                        fullWidth
                        size="small"
                        disabled={busy}
                        error={keyStatusInvalid}
                        placeholder={t(
                          'settings.reverseProxy.fields.keyPathPlaceholder',
                        )}
                        value={draft.key_path}
                        sx={softInputSx}
                        onChange={(event) => {
                          setLocalKeyStatus(null)
                          update('key_path', event.target.value)
                        }}
                        onBlur={() => {
                          if (
                            profile &&
                            edits.key_path !== undefined &&
                            edits.key_path.trim() !== profile.key_path
                          ) {
                            void run(
                              () => persistKeyPath(draft.key_path),
                              false,
                            )
                          }
                        }}
                        onKeyDown={(event) => {
                          if (
                            event.key === 'Enter' &&
                            profile &&
                            edits.key_path !== undefined &&
                            edits.key_path.trim() !== profile.key_path
                          ) {
                            event.preventDefault()
                            void run(
                              () => persistKeyPath(draft.key_path),
                              false,
                            )
                          }
                        }}
                      />,
                    )}
                  </Box>
                  <Button
                    size="small"
                    disabled={busy}
                    onClick={() => void run(chooseKey, false)}
                    sx={{
                      height: 42,
                      fontSize: '0.875rem',
                      borderRadius: 1.5,
                      textTransform: 'none',
                      px: 1.75,
                      flexShrink: 0,
                      color: 'text.primary',
                      bgcolor: surfaces.subtleBg,
                      border: `1px solid ${surfaces.inputBorder}`,
                      '&:hover': {
                        bgcolor: surfaces.subtleHoverBg,
                      },
                    }}
                  >
                    {t('settings.reverseProxy.actions.browse')}
                  </Button>
                </Stack>

                {!draft.key_path.trim() && (
                  <Typography variant="caption" color="text.secondary">
                    {t('settings.reverseProxy.fields.sshAgentHint')}
                  </Typography>
                )}

                {profile &&
                  currentAuthStatus &&
                  currentAuthStatus.authMode === 'key' &&
                  !keyStatusInvalid && (
                    <Stack
                      direction="row"
                      spacing={0.75}
                      sx={{
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        flexWrap: 'wrap',
                        px: 1.25,
                        py: 0.65,
                        borderRadius: 1.5,
                        bgcolor: surfaces.subtleBg,
                        border: `1px solid ${surfaces.hairline}`,
                      }}
                    >
                      <Stack
                        direction="row"
                        spacing={0.75}
                        sx={{ alignItems: 'center', flexWrap: 'wrap' }}
                      >
                        <Chip
                          size="small"
                          color={
                            currentAuthStatus.status === 'agent_matched' ||
                            currentAuthStatus.status === 'agent_default'
                              ? 'success'
                              : currentAuthStatus.status === 'key_unencrypted'
                                ? 'default'
                                : 'warning'
                          }
                          variant="outlined"
                          label={t(
                            currentAuthStatus.status === 'agent_matched'
                              ? 'settings.reverseProxy.authStatus.agentMatched'
                              : currentAuthStatus.status === 'agent_default'
                                ? 'settings.reverseProxy.authStatus.agentDefault'
                                : currentAuthStatus.status === 'key_unencrypted'
                                  ? 'settings.reverseProxy.authStatus.keyUnencrypted'
                                  : currentAuthStatus.status ===
                                      'agent_available_unmatched'
                                    ? 'settings.reverseProxy.authStatus.agentUnmatched'
                                    : currentAuthStatus.status ===
                                        'agent_unavailable'
                                      ? 'settings.reverseProxy.authStatus.agentUnavailable'
                                      : 'settings.reverseProxy.authStatus.passphraseRequired',
                            { count: currentAuthStatus.agentKeyCount },
                          )}
                          sx={{ height: 24, fontSize: '0.75rem' }}
                        />
                        {currentAuthStatus.identitiesOnly && (
                          <Chip
                            size="small"
                            variant="outlined"
                            label="IdentitiesOnly"
                            sx={{ height: 22, fontSize: '0.72rem' }}
                          />
                        )}
                        {currentAuthStatus.pubMismatch && (
                          <Typography variant="caption" color="warning.main">
                            {t('settings.reverseProxy.authStatus.pubMismatch')}
                          </Typography>
                        )}
                      </Stack>
                      <Stack direction="row" spacing={0.5}>
                        {!currentAuthStatus.matchingIdentityLoaded &&
                          currentAuthStatus.keyEncrypted === true &&
                          currentAuthStatus.loadCommand && (
                            <Button
                              size="small"
                              disabled={busy}
                              onClick={() =>
                                void run(async () => {
                                  await writeText(
                                    currentAuthStatus.loadCommand ?? '',
                                  )
                                  showNotice.success(
                                    t(
                                      'settings.reverseProxy.authStatus.loadCommandCopied',
                                    ),
                                  )
                                }, false)
                              }
                              sx={{
                                ...quietActionSx,
                                py: 0.15,
                                fontSize: '0.8125rem',
                              }}
                            >
                              {t(
                                'settings.reverseProxy.authStatus.copyLoadCommand',
                              )}
                            </Button>
                          )}
                        <Button
                          size="small"
                          disabled={blocked}
                          onClick={() => void run(refreshSshAgentNow, false)}
                          sx={{
                            ...quietActionSx,
                            py: 0.15,
                            fontSize: '0.8125rem',
                          }}
                        >
                          {t('settings.reverseProxy.authStatus.refreshAgent')}
                        </Button>
                      </Stack>
                    </Stack>
                  )}

                {keyStatusInvalid && effectiveKeyStatus && (
                  <Alert severity="warning" sx={{ borderRadius: 1.5, py: 0.5 }}>
                    <Stack spacing={0.75}>
                      <Typography variant="body2">
                        {effectiveKeyStatus.reason ||
                          t('settings.reverseProxy.keyAlert.invalid')}
                      </Typography>
                      <Stack
                        direction="row"
                        spacing={0.75}
                        sx={{ flexWrap: 'wrap', gap: 0.5 }}
                      >
                        <Button
                          size="small"
                          variant="outlined"
                          color="inherit"
                          disabled={busy}
                          onClick={() => void run(chooseKey, false)}
                        >
                          {t('settings.reverseProxy.keyAlert.chooseNewKey')}
                        </Button>
                        {profile &&
                          (currentSyncStatus?.sshHostAlias ||
                            currentSyncStatus?.suggestedAlias) && (
                            <Button
                              size="small"
                              variant="outlined"
                              color="inherit"
                              disabled={blocked}
                              onClick={() =>
                                void run(syncCurrentProfile, false)
                              }
                            >
                              {t('settings.reverseProxy.keyAlert.syncProfile')}
                            </Button>
                          )}
                        <Button
                          size="small"
                          color="inherit"
                          disabled={blocked}
                          onClick={() => void run(refreshSshConfigNow, false)}
                        >
                          {t('settings.reverseProxy.sshSync.refresh')}
                        </Button>
                        <Button
                          size="small"
                          color="inherit"
                          disabled={busy}
                          onClick={() =>
                            void run(() => persistKeyPath(''), false)
                          }
                        >
                          {t('settings.reverseProxy.keyAlert.useAgent')}
                        </Button>
                      </Stack>
                    </Stack>
                  </Alert>
                )}
              </Stack>
            )}
          </Stack>

          <Stack
            sx={{
              ...reverseProxyCard,
              p: 2.25,
              display: 'flex',
              flexDirection: 'column',
            }}
            spacing={1.4}
          >
            <Stack
              direction="row"
              sx={{
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 1,
              }}
            >
              <Typography
                variant="subtitle1"
                sx={{ fontWeight: 700, fontSize: '1.125rem' }}
              >
                {t('settings.reverseProxy.proxy.title')}
              </Typography>
              {globalSettings.autoSyncMixedPort && (
                <Chip
                  size="small"
                  label={t('settings.reverseProxy.proxy.autoSync')}
                  sx={{
                    height: 26,
                    borderRadius: 999,
                    fontSize: '0.875rem',
                    fontWeight: 600,
                    bgcolor: alpha(
                      theme.palette.primary.main,
                      isDark ? 0.16 : 0.08,
                    ),
                    color: 'primary.main',
                  }}
                />
              )}
            </Stack>

            {field('proxy_host', t('settings.reverseProxy.fields.proxyHost'))}

            <Box
              sx={{
                display: 'grid',
                gap: 1.25,
                gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
              }}
            >
              {portField(
                'proxy_port',
                t('settings.reverseProxy.fields.mixedPort'),
                globalSettings.autoSyncMixedPort,
              )}
              {portField(
                'remote_port',
                t('settings.reverseProxy.fields.remotePort'),
              )}
            </Box>

            <Box sx={{ pt: 0.25 }}>
              <Stack
                direction="row"
                sx={{
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  mb: 0.75,
                }}
              >
                <Typography
                  variant="caption"
                  color="text.secondary"
                  sx={{ fontSize: '0.875rem', fontWeight: 500 }}
                >
                  {t('settings.reverseProxy.policy.rules')}
                </Typography>
                <Button
                  size="small"
                  startIcon={<TuneRounded sx={{ fontSize: 18 }} />}
                  onClick={adjustPolicy}
                  sx={{
                    ...quietActionSx,
                    py: 0.15,
                    px: 0.75,
                    fontSize: '0.875rem',
                  }}
                >
                  {t('settings.reverseProxy.proxy.adjust')}
                </Button>
              </Stack>
              <Stack
                direction="row"
                sx={{ flexWrap: 'wrap', alignItems: 'center', gap: 0.75 }}
              >
                {policyChip(
                  t('settings.reverseProxy.proxy.smartRouting'),
                  draft.smart_routing,
                )}
                {policyChip(
                  t('settings.reverseProxy.proxy.stableRelay'),
                  draft.stable_relay,
                )}
                {policyChip(
                  t('settings.reverseProxy.proxy.editorSync'),
                  draft.vscode_proxy,
                )}
              </Stack>
            </Box>

            <Stack
              direction="row"
              sx={{
                mt: 'auto !important',
                pt: 1,
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 0.75,
              }}
            >
              <Stack
                direction="row"
                spacing={0.5}
                sx={{ alignItems: 'center' }}
              >
                <Button
                  size="small"
                  startIcon={<PublicOutlined sx={{ fontSize: 18 }} />}
                  disabled={blocked}
                  onClick={() => void run(probe)}
                  sx={quietActionSx}
                >
                  {t('settings.reverseProxy.proxy.probe')}
                </Button>
                <Button
                  size="small"
                  startIcon={<SyncRounded sx={{ fontSize: 18 }} />}
                  disabled={blocked}
                  onClick={() => void run(syncPort, false)}
                  sx={quietActionSx}
                >
                  {t('settings.reverseProxy.proxy.syncNow')}
                </Button>
              </Stack>
              <Typography variant="body2" color="text.secondary">
                {t('settings.reverseProxy.proxy.fallback')}
              </Typography>
            </Stack>
          </Stack>
        </Box>

        <Stack
          direction="row"
          sx={{
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 1,
            py: 0.25,
          }}
        >
          <Stack
            direction="row"
            spacing={1}
            sx={{ alignItems: 'center', flexWrap: 'wrap' }}
          >
            <Button
              variant="contained"
              disableElevation
              disabled={blocked || state !== 'disconnected'}
              onClick={() => void run(connect)}
              sx={softActionBtnSx}
            >
              {t('settings.reverseProxy.actions.connect')}
            </Button>
            {!profile && (
              <Button
                variant="outlined"
                disabled={blocked || state !== 'disconnected'}
                onClick={() => void run(saveAndConnect)}
                sx={{
                  ...softActionBtnSx,
                  borderColor: surfaces.inputBorder,
                }}
              >
                {t('settings.reverseProxy.actions.saveAndConnect')}
              </Button>
            )}
            <Button
              variant="contained"
              disableElevation
              disabled={blocked || state !== 'connected'}
              onClick={() => void run(spbEnable)}
              sx={softActionBtnSx}
            >
              {t('settings.reverseProxy.actions.enable')}
            </Button>
            <Button
              variant="outlined"
              disabled={blocked || state !== 'enabled'}
              onClick={() => void run(spbDisable)}
              sx={{
                ...softActionBtnSx,
                borderColor: surfaces.inputBorder,
              }}
            >
              {t('settings.reverseProxy.actions.disable')}
            </Button>
          </Stack>

          <Stack direction="row" spacing={0.75} sx={{ alignItems: 'center' }}>
            <Button
              size="small"
              startIcon={<ContentCopyRounded sx={{ fontSize: 18 }} />}
              onClick={() =>
                void run(async () => {
                  await writeText(SYNC_COMMAND)
                  showNotice.success(t('settings.reverseProxy.feedback.copied'))
                }, false)
              }
              sx={quietActionSx}
            >
              {t('settings.reverseProxy.actions.copySync')}
            </Button>
            <Button
              size="small"
              disabled={blocked || (!connected && state !== 'reconnecting')}
              onClick={() => void run(spbDisconnect)}
              sx={{
                ...quietActionSx,
                color:
                  connected || state === 'reconnecting'
                    ? 'error.main'
                    : 'text.disabled',
                '&:hover': {
                  color: 'error.main',
                  bgcolor: alpha(theme.palette.error.main, 0.08),
                },
              }}
            >
              {t('settings.reverseProxy.actions.disconnect')}
            </Button>
          </Stack>
        </Stack>

        {(connected || draft.vscode_proxy) && (
          <IdeStatusPanel
            connected={connected}
            enabled={state === 'enabled'}
            ideStatus={snapshot.ideStatus}
            blocked={blocked}
            onUpdated={refresh}
          />
        )}

        <Stack spacing={0.75}>
          <Stack
            direction="row"
            sx={{
              justifyContent: 'space-between',
              alignItems: 'center',
              px: 0.25,
            }}
          >
            <Typography
              variant="subtitle1"
              sx={{ fontWeight: 700, fontSize: '1.125rem' }}
            >
              {t('settings.reverseProxy.log.title')}
            </Typography>
            <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center' }}>
              <Button
                size="small"
                disabled={blocked || state !== 'enabled'}
                onClick={() => void run(spbTestProxy)}
                sx={quietActionSx}
              >
                {t('settings.reverseProxy.log.test')}
              </Button>
              <IconButton
                size="small"
                aria-label={t('settings.reverseProxy.log.more')}
                onClick={(event) => setMenu(event.currentTarget)}
                sx={{ color: 'text.secondary' }}
              >
                <MoreHoriz fontSize="small" />
              </IconButton>
            </Stack>
          </Stack>
          <Box
            component="ol"
            sx={{
              ...reverseProxyCard,
              m: 0,
              px: 2,
              py: 1.5,
              listStyle: 'none',
              minHeight: 100,
              maxHeight: 170,
              overflow: 'auto',
              fontFamily: reverseProxyMonoFont,
              fontSize: '0.9375rem',
              lineHeight: 1.65,
              fontVariantNumeric: 'tabular-nums',
              userSelect: 'text',
            }}
          >
            {snapshot.logs.length === 0 && (
              <Box component="li" sx={{ color: 'text.secondary' }}>
                {t('settings.reverseProxy.log.empty')}
              </Box>
            )}
            {[...snapshot.logs].reverse().map(({ timestamp, message }) => {
              const entry = `${timestamp}:${message}`
              const occurrence = logOccurrences.get(entry) ?? 0
              logOccurrences.set(entry, occurrence + 1)
              return (
                <li
                  key={`${entry}:${occurrence}`}
                  style={{ overflowWrap: 'anywhere' }}
                >
                  <Box
                    component="time"
                    dateTime={new Date(timestamp).toISOString()}
                    sx={{ mr: 1.25, color: 'text.secondary' }}
                  >
                    {date.format(timestamp)}
                  </Box>
                  {message}
                </li>
              )
            })}
          </Box>
        </Stack>
      </Stack>

      <Menu anchorEl={menu} open={Boolean(menu)} onClose={() => setMenu(null)}>
        <MenuItem
          disabled={!canDelete}
          onClick={() => {
            setMenu(null)
            setConfirmation('delete')
          }}
        >
          {t('settings.reverseProxy.dialog.deleteTitle')}
        </MenuItem>
        <MenuItem
          disabled={blocked || !connected}
          onClick={() => {
            setMenu(null)
            setConfirmation('uninstall')
          }}
        >
          {t('settings.reverseProxy.dialog.uninstallTitle')}
        </MenuItem>
        <MenuItem
          disabled={blocked}
          onClick={() => {
            setMenu(null)
            void run(spbClearLogs)
          }}
        >
          {t('settings.reverseProxy.log.clear')}
        </MenuItem>
        <MenuItem
          onClick={() => {
            setMenu(null)
            setConfirmation('help')
          }}
        >
          {t('settings.reverseProxy.dialog.helpTitle')}
        </MenuItem>
      </Menu>

      <SshConfigSyncDialog
        open={syncDialogOpen}
        onClose={() => setSyncDialogOpen(false)}
        profiles={profiles}
        syncStatuses={syncStatuses}
        blocked={blocked}
        onSynced={refresh}
      />

      <Dialog
        open={confirmation !== null}
        onClose={busy ? undefined : () => setConfirmation(null)}
        fullWidth
        maxWidth="sm"
      >
        <DialogTitle>{title}</DialogTitle>
        <DialogContent>
          {confirmation && (
            <DialogContentText>
              {t(`settings.reverseProxy.dialog.${confirmation}Message`, {
                name: profile?.name,
              })}
            </DialogContentText>
          )}
          {confirmation === 'help' && (
            <Box
              component="pre"
              sx={{
                whiteSpace: 'pre-wrap',
                userSelect: 'text',
                fontFamily: reverseProxyMonoFont,
                fontSize: '0.9375rem',
              }}
            >
              {SYNC_COMMAND}
            </Box>
          )}
        </DialogContent>
        <DialogActions>
          <Button disabled={busy} onClick={() => setConfirmation(null)}>
            {t(
              confirmation === 'help'
                ? 'settings.reverseProxy.actions.close'
                : 'settings.reverseProxy.actions.cancel',
            )}
          </Button>
          {confirmation && confirmation !== 'help' && (
            <Button
              disabled={blocked}
              color="error"
              variant="contained"
              onClick={() => void run(confirm)}
            >
              {title}
            </Button>
          )}
        </DialogActions>
      </Dialog>
    </>
  )
}
