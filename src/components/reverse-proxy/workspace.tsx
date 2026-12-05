import { MoreVert } from '@mui/icons-material'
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
  List,
  ListItemButton,
  ListItemText,
  Menu,
  MenuItem,
  Stack,
  TextField,
  Typography,
  alpha,
} from '@mui/material'
import { writeText } from '@tauri-apps/plugin-clipboard-manager'
import { open } from '@tauri-apps/plugin-dialog'
import { useLockFn } from 'ahooks'
import { useState } from 'react'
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
  const canDelete = !!profile && state === 'disconnected' && !blocked
  const date = new Intl.DateTimeFormat(i18n.language, { timeStyle: 'medium' })
  const logOccurrences = new Map<string, number>()
  const title =
    confirmation && t(`settings.reverseProxy.dialog.${confirmation}Title`)

  const field = (
    key: 'name' | 'username' | 'host' | 'proxy_host' | 'key_path',
    label: string,
  ) => (
    <TextField
      fullWidth
      size="small"
      disabled={busy}
      label={label}
      value={draft[key]}
      onChange={(event) => update(key, event.target.value)}
    />
  )
  const portField = (
    key: 'port' | 'proxy_port' | 'remote_port',
    label: string,
    auto = false,
  ) => (
    <TextField
      fullWidth
      size="small"
      type="number"
      label={label}
      disabled={auto || busy}
      value={(auto ? effectivePort : draft[key]) || ''}
      slotProps={{
        htmlInput: {
          min: key === 'remote_port' ? 1024 : 1,
          max: 65535,
          step: 1,
        },
      }}
      onChange={(event) => update(key, Number(event.target.value))}
    />
  )

  return (
    <>
      <Stack spacing={1.5}>
        <StatusOverview
          snapshot={snapshot}
          server={formatEndpoint(server?.host, server?.port)}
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
              sm: 'minmax(160px, 1fr) minmax(0, 3fr)',
            },
            gap: 1.5,
            alignItems: 'start',
          }}
        >
          <Stack sx={reverseProxyCard} spacing={1}>
            <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
              <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
                {t('settings.reverseProxy.profiles.title')}
              </Typography>
              <Chip size="small" label={profiles.length} />
            </Stack>
            <List
              dense
              disablePadding
              sx={{ maxHeight: 320, overflowY: 'auto' }}
            >
              {profiles.map((item) => (
                <ListItemButton
                  key={item.id}
                  selected={profile?.id === item.id}
                  disabled={busy}
                  onClick={() => select(item.id)}
                  sx={{ borderRadius: 1 }}
                >
                  <ListItemText
                    primary={item.name}
                    secondary={formatEndpoint(item.host, item.port)}
                    slotProps={{
                      primary: { noWrap: true },
                      secondary: { noWrap: true },
                    }}
                  />
                  {snapshot.activeProfileId === item.id && (
                    <Box
                      sx={{
                        width: 8,
                        height: 8,
                        borderRadius: '50%',
                        bgcolor: 'success.main',
                        flexShrink: 0,
                      }}
                    />
                  )}
                </ListItemButton>
              ))}
              {!profile && (
                <ListItemButton selected>
                  <ListItemText
                    primary={t('settings.reverseProxy.profiles.new')}
                  />
                </ListItemButton>
              )}
            </List>
            <Button
              variant="outlined"
              disabled={busy}
              onClick={() => {
                select('')
                setEdits({})
                setSecret('')
              }}
            >
              {t('settings.reverseProxy.profiles.new')}
            </Button>
            <Button
              disabled={blocked}
              onClick={() => void run(importProfiles, false)}
            >
              {t('settings.reverseProxy.profiles.import')}
            </Button>
            <Button
              color="error"
              disabled={!canDelete}
              onClick={() => setConfirmation('delete')}
            >
              {t('settings.reverseProxy.profiles.delete')}
            </Button>
          </Stack>
          <Stack spacing={1.5}>
            <Stack sx={reverseProxyCard} spacing={1.5}>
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
                >
                  {t('settings.reverseProxy.actions.saveProfile')}
                </Button>
              </Stack>
              <Box
                sx={{
                  display: 'grid',
                  gap: 1.5,
                  gridTemplateColumns: {
                    xs: 'minmax(0, 1fr)',
                    md: 'repeat(2, minmax(0, 1fr))',
                  },
                }}
              >
                {field('name', t('settings.reverseProxy.fields.name'))}
                {field('username', t('settings.reverseProxy.fields.username'))}
                {field('host', t('settings.reverseProxy.fields.host'))}
                {portField('port', t('settings.reverseProxy.fields.sshPort'))}
                <TextField
                  select
                  fullWidth
                  size="small"
                  disabled={busy}
                  label={t('settings.reverseProxy.fields.auth')}
                  value={draft.auth}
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
                </TextField>
                <TextField
                  size="small"
                  type="password"
                  disabled={busy}
                  autoComplete="off"
                  value={secret}
                  label={t(
                    draft.auth === PASSWORD_AUTH
                      ? 'settings.reverseProxy.fields.password'
                      : 'settings.reverseProxy.fields.passphrase',
                  )}
                  onChange={(event) => setSecret(event.target.value)}
                />
              </Box>
              {draft.auth === KEY_AUTH && (
                <Stack direction="row" spacing={1}>
                  {field('key_path', t('settings.reverseProxy.fields.keyPath'))}
                  <Button
                    disabled={busy}
                    onClick={() => void run(chooseKey, false)}
                  >
                    {t('settings.reverseProxy.actions.browse')}
                  </Button>
                </Stack>
              )}
            </Stack>
            <Stack sx={reverseProxyCard} spacing={1.5}>
              <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
                {t('settings.reverseProxy.proxy.title')}
              </Typography>
              <Box
                sx={{
                  display: 'grid',
                  gap: 1.5,
                  gridTemplateColumns: {
                    xs: 'minmax(0, 1fr)',
                    lg: 'repeat(3, minmax(0, 1fr))',
                  },
                }}
              >
                {field(
                  'proxy_host',
                  t('settings.reverseProxy.fields.proxyHost'),
                )}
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
              <Stack
                direction="row"
                sx={{ flexWrap: 'wrap', alignItems: 'center', gap: 0.75 }}
              >
                {globalSettings.autoSyncMixedPort && (
                  <Chip
                    size="small"
                    color="primary"
                    label={t('settings.reverseProxy.proxy.autoSync')}
                  />
                )}
                <Button
                  size="small"
                  disabled={blocked}
                  onClick={() => void run(syncPort, false)}
                >
                  {t('settings.reverseProxy.proxy.syncNow')}
                </Button>
                <Button
                  size="small"
                  disabled={blocked}
                  onClick={() => void run(probe)}
                >
                  {t('settings.reverseProxy.proxy.probe')}
                </Button>
                <Typography variant="caption" color="text.secondary">
                  {t('settings.reverseProxy.proxy.fallback')}
                </Typography>
              </Stack>
              <Stack
                direction="row"
                sx={{ flexWrap: 'wrap', alignItems: 'center', gap: 0.75 }}
              >
                <Chip
                  size="small"
                  variant={draft.smart_routing ? 'filled' : 'outlined'}
                  color={draft.smart_routing ? 'primary' : 'default'}
                  label={t('settings.reverseProxy.proxy.smartRouting')}
                />
                <Chip
                  size="small"
                  variant={draft.stable_relay ? 'filled' : 'outlined'}
                  color={draft.stable_relay ? 'primary' : 'default'}
                  label={t('settings.reverseProxy.proxy.stableRelay')}
                />
                <Chip
                  size="small"
                  variant={draft.vscode_proxy ? 'filled' : 'outlined'}
                  color={draft.vscode_proxy ? 'primary' : 'default'}
                  label={t('settings.reverseProxy.proxy.editorSync')}
                />
                <Button size="small" onClick={adjustPolicy}>
                  {t('settings.reverseProxy.proxy.adjust')}
                </Button>
              </Stack>
            </Stack>
          </Stack>
        </Box>
        <Stack
          sx={{ ...reverseProxyCard, flexWrap: 'wrap', gap: 1 }}
          direction="row"
        >
          <Button
            variant="contained"
            disabled={blocked || state !== 'disconnected'}
            onClick={() => void run(connect)}
          >
            {t('settings.reverseProxy.actions.connect')}
          </Button>
          <Button
            variant="contained"
            disabled={blocked || state !== 'connected'}
            onClick={() => void run(spbEnable)}
          >
            {t('settings.reverseProxy.actions.enable')}
          </Button>
          <Button
            variant="outlined"
            disabled={blocked || state !== 'enabled'}
            onClick={() => void run(spbDisable)}
          >
            {t('settings.reverseProxy.actions.disable')}
          </Button>
          <Button
            onClick={() =>
              void run(async () => {
                await writeText(SYNC_COMMAND)
                showNotice.success(t('settings.reverseProxy.feedback.copied'))
              }, false)
            }
          >
            {t('settings.reverseProxy.actions.copySync')}
          </Button>
          <Button
            color="error"
            disabled={blocked || (!connected && state !== 'reconnecting')}
            onClick={() => void run(spbDisconnect)}
          >
            {t('settings.reverseProxy.actions.disconnect')}
          </Button>
        </Stack>
        <Stack sx={reverseProxyCard} spacing={1}>
          <Stack
            direction="row"
            sx={{
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: 1,
            }}
          >
            <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
              {t('settings.reverseProxy.log.title')}
            </Typography>
            <Stack direction="row" sx={{ alignItems: 'center' }}>
              <Button
                size="small"
                disabled={blocked || state !== 'enabled'}
                onClick={() => void run(spbTestProxy)}
              >
                {t('settings.reverseProxy.log.test')}
              </Button>
              <IconButton
                aria-label={t('settings.reverseProxy.log.more')}
                onClick={(event) => setMenu(event.currentTarget)}
              >
                <MoreVert />
              </IconButton>
            </Stack>
          </Stack>
          <Box
            component="ol"
            sx={{
              m: 0,
              p: 1,
              listStyle: 'none',
              minHeight: 80,
              maxHeight: 220,
              overflow: 'auto',
              borderRadius: 1.5,
              bgcolor: 'action.hover',
              fontFamily: reverseProxyMonoFont,
              fontSize: 12.5,
              lineHeight: 1.55,
              fontVariantNumeric: 'tabular-nums',
              userSelect: 'text',
            }}
          >
            {snapshot.logs.length === 0 && (
              <li>{t('settings.reverseProxy.log.empty')}</li>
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
                    sx={{ mr: 1, color: 'text.secondary' }}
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
              sx={{ whiteSpace: 'pre-wrap', userSelect: 'text' }}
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
