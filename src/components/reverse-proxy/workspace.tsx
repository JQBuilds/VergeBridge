import {
  AddRounded,
  ContentCopyRounded,
  DeleteOutlineRounded,
  FileUploadOutlined,
  HelpOutlineRounded,
  MoreHoriz,
  PublicRounded,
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
  spbProbeLocal,
  spbSaveProfile,
  spbTestProxy,
  spbUninstall,
  useReverseProxyMixedPort,
  type ReverseProxyProfile,
  type ReverseProxySnapshot,
} from '@/services/reverse-proxy'

import {
  formatEndpoint,
  reverseProxyCard,
  reverseProxyMonoFont,
} from './display'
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
  const profile =
    selection === ''
      ? undefined
      : (snapshot.profiles.find(
          ({ id }) => id === (selection ?? snapshot.activeProfileId),
        ) ?? snapshot.profiles[0])
  const select = (id: string) => {
    setSelection(id)
    setSearch(id ? { reverseProxyProfile: id } : {}, { replace: true })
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
  const navigate = useNavigate()
  const [edits, setEdits] = useState<Partial<ReverseProxyProfile>>({})
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [menu, setMenu] = useState<HTMLElement | null>(null)
  const [confirmation, setConfirmation] = useState<
    'delete' | 'uninstall' | 'help' | null
  >(null)
  const { globalSettings, profiles, state, activity } = snapshot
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
  const activeProfile = profiles.find(
    ({ id }) => id === snapshot.activeProfileId,
  )
  const update = <Key extends keyof ReverseProxyProfile>(
    key: Key,
    value: ReverseProxyProfile[Key],
  ) => setEdits((current) => ({ ...current, [key]: value }))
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
    const result = await spbSaveProfile(await withLivePort())
    await refresh()
    select(result.profile.id)
    setEdits({})
    showNotice.success(t('settings.reverseProxy.feedback.saved'))
  }
  const connect = async () => {
    // Give unsaved connections the same identity as the profile when it is later saved.
    const id = draft.id || crypto.randomUUID().replaceAll('-', '')
    await spbConnect({ ...(await withLivePort()), id }, secret)
    update('id', id)
    setSecret('')
  }
  const importProfiles = async () => {
    const path = await open({
      multiple: false,
      directory: false,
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
  }
  const chooseKey = async () => {
    const path = await open({
      multiple: false,
      directory: false,
      title: t('settings.reverseProxy.fields.keyPath'),
    })
    if (path) update('key_path', path)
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
      fontSize: 13.5,
      fontVariantNumeric: 'tabular-nums',
      bgcolor: alpha(theme.palette.action.hover, isDark ? 0.32 : 0.45),
      '& fieldset': {
        borderColor: alpha(theme.palette.divider, isDark ? 0.55 : 0.7),
      },
      '&:hover fieldset': {
        borderColor: alpha(theme.palette.text.secondary, 0.45),
      },
      '&.Mui-focused': {
        bgcolor: isDark ? alpha('#ffffff', 0.04) : '#ffffff',
      },
    },
    '& .MuiInputBase-input': {
      py: 0.85,
      px: 1.25,
    },
  }

  const labeledField = (label: string, control: ReactNode) => (
    <Box sx={{ minWidth: 0 }}>
      <Typography
        variant="caption"
        color="text.secondary"
        sx={{ display: 'block', mb: 0.45, fontSize: 12, fontWeight: 500 }}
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
        height: 24,
        borderRadius: 1.5,
        fontSize: 12,
        fontWeight: active ? 600 : 500,
        bgcolor: active
          ? alpha(theme.palette.primary.main, isDark ? 0.18 : 0.1)
          : alpha(theme.palette.action.hover, isDark ? 0.25 : 0.45),
        color: active ? 'primary.main' : 'text.secondary',
        border: `1px solid ${
          active
            ? alpha(theme.palette.primary.main, isDark ? 0.32 : 0.24)
            : alpha(theme.palette.divider, 0.65)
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
            px: 1.5,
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
              sx={{ fontWeight: 600, fontSize: 12, mr: 0.25 }}
            >
              {t('settings.reverseProxy.profiles.title')}
            </Typography>
            <Chip
              size="small"
              label={profiles.length}
              sx={{
                height: 20,
                fontSize: 11,
                fontWeight: 600,
                mr: 0.5,
                bgcolor: alpha(
                  theme.palette.text.secondary,
                  isDark ? 0.16 : 0.09,
                ),
              }}
            />
            {profiles.map((item) => {
              const selected = profile?.id === item.id
              const isActive = snapshot.activeProfileId === item.id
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
                      px: 1.25,
                      py: 0.35,
                      minWidth: 0,
                      borderRadius: 1.5,
                      textTransform: 'none',
                      fontSize: 13,
                      fontWeight: selected ? 600 : 500,
                      color: selected ? 'primary.main' : 'text.primary',
                      bgcolor: selected
                        ? alpha(theme.palette.primary.main, isDark ? 0.18 : 0.1)
                        : 'transparent',
                      border: `1px solid ${
                        selected
                          ? alpha(
                              theme.palette.primary.main,
                              isDark ? 0.35 : 0.28,
                            )
                          : alpha(theme.palette.divider, 0.7)
                      }`,
                      '&:hover': {
                        bgcolor: selected
                          ? alpha(
                              theme.palette.primary.main,
                              isDark ? 0.24 : 0.14,
                            )
                          : alpha(theme.palette.action.hover, 0.7),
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
                sx={{ height: 26, borderRadius: 1.5, fontWeight: 600 }}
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
              sx={{ textTransform: 'none', borderRadius: 1.5, px: 1 }}
            >
              {t('settings.reverseProxy.profiles.new')}
            </Button>
            <Button
              size="small"
              startIcon={<FileUploadOutlined sx={{ fontSize: 16 }} />}
              disabled={blocked}
              onClick={() => void run(importProfiles, false)}
              sx={{ textTransform: 'none', borderRadius: 1.5, px: 1 }}
            >
              {t('settings.reverseProxy.profiles.import')}
            </Button>
            <Button
              size="small"
              color="error"
              startIcon={<DeleteOutlineRounded sx={{ fontSize: 16 }} />}
              disabled={!canDelete}
              onClick={() => setConfirmation('delete')}
              sx={{ textTransform: 'none', borderRadius: 1.5, px: 1 }}
            >
              {t('settings.reverseProxy.profiles.delete')}
            </Button>
            <Tooltip title={t('settings.reverseProxy.dialog.helpTitle')}>
              <IconButton
                size="small"
                aria-label={t('settings.reverseProxy.dialog.helpTitle')}
                onClick={() => setConfirmation('help')}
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

        {snapshot.error && (
          <Alert
            severity="error"
            sx={{
              borderRadius: 2,
              py: 0.5,
              alignItems: 'center',
              border: (t) => `1px solid ${alpha(t.palette.error.main, 0.24)}`,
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
              md: 'minmax(0, 1.55fr) minmax(0, 1fr)',
            },
            gap: 1.5,
            alignItems: 'stretch',
          }}
        >
          <Stack sx={reverseProxyCard} spacing={1.25}>
            <Stack
              direction="row"
              sx={{
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 1,
              }}
            >
              <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
                {t('settings.reverseProxy.connection.title')}
              </Typography>
              <Button
                size="small"
                variant="outlined"
                disabled={blocked}
                onClick={() => void run(save, false)}
                sx={{ borderRadius: 1.5, textTransform: 'none', px: 1.5 }}
              >
                {t('settings.reverseProxy.actions.saveProfile')}
              </Button>
            </Stack>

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
                  value={secret}
                  sx={softInputSx}
                  onChange={(event) => setSecret(event.target.value)}
                />,
              )}
            </Box>

            {draft.auth === KEY_AUTH && (
              <Stack direction="row" spacing={1} sx={{ alignItems: 'flex-end' }}>
                <Box sx={{ flex: 1, minWidth: 0 }}>
                  {field('key_path', t('settings.reverseProxy.fields.keyPath'))}
                </Box>
                <Button
                  size="small"
                  variant="outlined"
                  disabled={busy}
                  onClick={() => void run(chooseKey, false)}
                  sx={{
                    height: 36,
                    borderRadius: 1.5,
                    textTransform: 'none',
                    px: 1.75,
                    flexShrink: 0,
                  }}
                >
                  {t('settings.reverseProxy.actions.browse')}
                </Button>
              </Stack>
            )}
          </Stack>

          <Stack
            sx={{ ...reverseProxyCard, display: 'flex', flexDirection: 'column' }}
            spacing={1.25}
          >
            <Stack
              direction="row"
              sx={{
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 1,
              }}
            >
              <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
                {t('settings.reverseProxy.proxy.title')}
              </Typography>
              {globalSettings.autoSyncMixedPort && (
                <Chip
                  size="small"
                  label={t('settings.reverseProxy.proxy.autoSync')}
                  sx={{
                    height: 22,
                    borderRadius: 1.5,
                    fontSize: 11.5,
                    fontWeight: 600,
                    bgcolor: alpha(
                      theme.palette.primary.main,
                      isDark ? 0.18 : 0.1,
                    ),
                    color: 'primary.main',
                    border: `1px solid ${alpha(theme.palette.primary.main, 0.25)}`,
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
                  sx={{ fontSize: 12, fontWeight: 500 }}
                >
                  {t('settings.reverseProxy.policy.title')}
                </Typography>
                <Button
                  size="small"
                  startIcon={<TuneRounded sx={{ fontSize: 15 }} />}
                  onClick={adjustPolicy}
                  sx={{
                    minWidth: 0,
                    py: 0.15,
                    px: 0.75,
                    fontSize: 12,
                    borderRadius: 1.5,
                    textTransform: 'none',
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
              <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center' }}>
                <Button
                  size="small"
                  startIcon={<PublicRounded sx={{ fontSize: 15 }} />}
                  disabled={blocked}
                  onClick={() => void run(probe)}
                  sx={{ textTransform: 'none', borderRadius: 1.5, px: 1 }}
                >
                  {t('settings.reverseProxy.proxy.probe')}
                </Button>
                <Button
                  size="small"
                  startIcon={<SyncRounded sx={{ fontSize: 15 }} />}
                  disabled={blocked}
                  onClick={() => void run(syncPort, false)}
                  sx={{ textTransform: 'none', borderRadius: 1.5, px: 1 }}
                >
                  {t('settings.reverseProxy.proxy.syncNow')}
                </Button>
              </Stack>
              <Typography variant="caption" color="text.secondary">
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
              sx={{ borderRadius: 1.5, px: 2.25, textTransform: 'none' }}
            >
              {t('settings.reverseProxy.actions.connect')}
            </Button>
            <Button
              variant="contained"
              disableElevation
              disabled={blocked || state !== 'connected'}
              onClick={() => void run(spbEnable)}
              sx={{ borderRadius: 1.5, px: 2.25, textTransform: 'none' }}
            >
              {t('settings.reverseProxy.actions.enable')}
            </Button>
            <Button
              variant="outlined"
              disabled={blocked || state !== 'enabled'}
              onClick={() => void run(spbDisable)}
              sx={{ borderRadius: 1.5, px: 2, textTransform: 'none' }}
            >
              {t('settings.reverseProxy.actions.disable')}
            </Button>
          </Stack>

          <Stack direction="row" spacing={0.75} sx={{ alignItems: 'center' }}>
            <Button
              size="small"
              startIcon={<ContentCopyRounded sx={{ fontSize: 15 }} />}
              onClick={() =>
                void run(async () => {
                  await writeText(SYNC_COMMAND)
                  showNotice.success(t('settings.reverseProxy.feedback.copied'))
                }, false)
              }
              sx={{ textTransform: 'none', borderRadius: 1.5, px: 1.25 }}
            >
              {t('settings.reverseProxy.actions.copySync')}
            </Button>
            <Button
              size="small"
              color="error"
              disabled={blocked || (!connected && state !== 'reconnecting')}
              onClick={() => void run(spbDisconnect)}
              sx={{ textTransform: 'none', borderRadius: 1.5, px: 1.25 }}
            >
              {t('settings.reverseProxy.actions.disconnect')}
            </Button>
          </Stack>
        </Stack>

        <Stack spacing={0.75}>
          <Stack
            direction="row"
            sx={{
              justifyContent: 'space-between',
              alignItems: 'center',
              px: 0.25,
            }}
          >
            <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
              {t('settings.reverseProxy.log.title')}
            </Typography>
            <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center' }}>
              <Button
                size="small"
                disabled={blocked || state !== 'enabled'}
                onClick={() => void run(spbTestProxy)}
                sx={{ textTransform: 'none', borderRadius: 1.5, px: 1 }}
              >
                {t('settings.reverseProxy.log.test')}
              </Button>
              <IconButton
                size="small"
                aria-label={t('settings.reverseProxy.log.more')}
                onClick={(event) => setMenu(event.currentTarget)}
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
              p: 1.5,
              listStyle: 'none',
              minHeight: 96,
              maxHeight: 168,
              overflow: 'auto',
              fontFamily: reverseProxyMonoFont,
              fontSize: 12.5,
              lineHeight: 1.6,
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
                fontSize: 12.5,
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
