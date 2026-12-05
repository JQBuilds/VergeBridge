import {
  Alert,
  Box,
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  LinearProgress,
  MenuItem,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material'
import { useLockFn } from 'ahooks'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  spbCallMirrors,
  type MirrorInspection,
  type MirrorPreview,
  type MirrorProbe,
  type MirrorProbeMode,
} from '@/services/reverse-proxy'

export function MirrorManagerDialog({
  environments,
  connected,
  onClose,
  onError,
}: {
  environments: { python: string; name: string }[]
  connected: boolean
  onClose: () => void
  onError: (error: unknown) => void
}) {
  const { t, i18n } = useTranslation()
  const [python, setPython] = useState(environments[0]?.python ?? '')
  const [inspection, setInspection] = useState<MirrorInspection>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [url, setUrl] = useState('')
  const [mode, setMode] = useState<MirrorProbeMode>('current')
  const [sample, setSample] = useState(false)
  const [probe, setProbe] = useState<MirrorProbe>()
  const [kind, setKind] = useState<'pip' | 'conda'>('pip')
  const [scope, setScope] = useState<'user' | 'site'>('user')
  const [source, setSource] = useState('')
  const [preview, setPreview] = useState<MirrorPreview>()
  const [restoreId, setRestoreId] = useState<string>()
  const blocked = busy || !connected
  const inspect = async () =>
    setInspection(await spbCallMirrors('inspect', { python }))

  const run = useLockFn(async (action: () => Promise<unknown>) => {
    setBusy(true)
    setMessage('')
    try {
      await action()
    } catch (error) {
      onError(error)
    } finally {
      setBusy(false)
    }
  })
  const changeSource = (value: string) => {
    setSource(value)
    setPreview(undefined)
  }
  const previewChanges = async () => {
    setPreview(undefined)
    const plan =
      kind === 'pip'
        ? await spbCallMirrors('preview', {
            python,
            kind,
            scope,
            url: source.trim(),
          })
        : await spbCallMirrors('preview', {
            python,
            kind,
            channels: source.split(/[\s,，]+/).filter(Boolean),
          })
    setPreview(plan)
  }
  const apply = async (id: string) => {
    const result = await spbCallMirrors('apply', { id })
    setPreview(undefined)
    setMessage(result.message)
    await inspect()
  }
  const restore = async (id: string) => {
    const result = await spbCallMirrors('restore', { id })
    setRestoreId(undefined)
    setPreview(undefined)
    setMessage(result.message)
    await inspect()
  }
  const chooseUrl = (value: string) => {
    setUrl(value)
    setProbe(undefined)
  }
  const rows = inspection
    ? [
        { name: 'pip', url: inspection.pip.index, route: inspection.pip.route },
        ...inspection.pip.extra
          .split(/\s+/)
          .filter(Boolean)
          .map((url) => ({ name: 'pip (extra-index-url)', url, route: '' })),
        ...inspection.conda.urls.map(({ channel, ...row }) => ({
          name: `Conda · ${channel}`,
          ...row,
        })),
        ...inspection.models,
        ...inspection.system.apt.flatMap(({ file, urls }) =>
          urls.map((url) => ({ name: 'APT', url, route: file })),
        ),
        ...inspection.system.docker.flatMap(({ file, mirrors }) =>
          mirrors.map((url) => ({ name: 'Docker', url, route: file })),
        ),
        ...(inspection.system.docker_running ?? []).map((url) => ({
          name: 'Docker',
          url,
          route: '',
        })),
      ]
    : []
  const sources = new Map(
    rows.map((row) => [JSON.stringify([row.name, row.url, row.route]), row]),
  )
  const warnings = inspection
    ? [
        ...new Set(
          [
            ...inspection.warnings,
            ...inspection.system.notes,
            inspection.pip.error,
            inspection.conda.error,
          ].filter((warning): warning is string => Boolean(warning)),
        ),
      ]
    : []
  const date = new Intl.DateTimeFormat(i18n.language, {
    dateStyle: 'short',
    timeStyle: 'short',
  })

  return (
    <Dialog
      open
      fullWidth
      maxWidth="md"
      onClose={busy ? undefined : onClose}
      scroll="paper"
    >
      <DialogTitle>{t('settings.reverseProxy.mirrors.title')}</DialogTitle>
      {busy && <LinearProgress />}
      <DialogContent dividers>
        <Stack spacing={2}>
          {!connected && (
            <Alert severity="warning">
              {t('settings.reverseProxy.mirrors.connectFirst')}
            </Alert>
          )}
          {message && <Alert severity="success">{message}</Alert>}
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <TextField
              select
              size="small"
              fullWidth
              label={t('settings.reverseProxy.mirrors.environment')}
              disabled={blocked || environments.length === 0}
              value={python}
              onChange={(event) => {
                setPython(event.target.value)
                setInspection(undefined)
                setPreview(undefined)
                setProbe(undefined)
                setMessage('')
                setRestoreId(undefined)
              }}
            >
              {environments.map(({ python, name }) => (
                <MenuItem key={python} value={python}>
                  {name}
                </MenuItem>
              ))}
            </TextField>
            <Button
              variant="outlined"
              disabled={blocked || !python}
              onClick={() => void run(inspect)}
            >
              {t('settings.reverseProxy.mirrors.inspect')}
            </Button>
          </Stack>
          {!environments.length && (
            <Alert severity="warning">
              {t('settings.reverseProxy.mirrors.noEnvironment')}
            </Alert>
          )}
          {!!warnings.length && (
            <Alert severity="warning">
              <Box component="ul" sx={{ m: 0, pl: 2 }}>
                {warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </Box>
            </Alert>
          )}
          {inspection && (
            <TableContainer>
              <Table
                size="small"
                aria-label={t('settings.reverseProxy.mirrors.sources')}
              >
                <TableHead>
                  <TableRow>
                    <TableCell>
                      {t('settings.reverseProxy.mirrors.source')}
                    </TableCell>
                    <TableCell>
                      {t('settings.reverseProxy.mirrors.url')}
                    </TableCell>
                    <TableCell>
                      {t('settings.reverseProxy.mirrors.route')}
                    </TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {[...sources].map(([id, row]) => (
                    <TableRow key={id}>
                      <TableCell>{row.name}</TableCell>
                      <TableCell
                        sx={{ overflowWrap: 'anywhere', userSelect: 'text' }}
                      >
                        {row.url}
                        {/^https?:\/\//.test(row.url) && (
                          <Button
                            size="small"
                            disabled={blocked}
                            onClick={() => chooseUrl(row.url)}
                          >
                            {t('settings.reverseProxy.mirrors.useUrl')}
                          </Button>
                        )}
                      </TableCell>
                      <TableCell sx={{ overflowWrap: 'anywhere' }}>
                        {row.route || '—'}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
          )}
          <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
            {t('settings.reverseProxy.mirrors.probeTitle')}
          </Typography>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <TextField
              fullWidth
              size="small"
              label={t('settings.reverseProxy.mirrors.url')}
              value={url}
              disabled={blocked}
              onChange={(event) => chooseUrl(event.target.value)}
            />
            <TextField
              select
              size="small"
              label={t('settings.reverseProxy.mirrors.route')}
              value={mode}
              disabled={blocked}
              sx={{ minWidth: 140 }}
              onChange={(event) => {
                setMode(event.target.value as MirrorProbeMode)
                setProbe(undefined)
              }}
            >
              <MenuItem value="current">
                {t('settings.reverseProxy.mirrors.current')}
              </MenuItem>
              <MenuItem value="direct">
                {t('settings.reverseProxy.mirrors.direct')}
              </MenuItem>
              <MenuItem value="proxy">
                {t('settings.reverseProxy.mirrors.proxy')}
              </MenuItem>
            </TextField>
            <Button
              variant="outlined"
              disabled={blocked || !url.trim()}
              onClick={() =>
                void run(async () => {
                  setProbe(undefined)
                  setProbe(
                    await spbCallMirrors('probe', {
                      url: url.trim(),
                      mode,
                      sample,
                    }),
                  )
                })
              }
            >
              {t('settings.reverseProxy.mirrors.probe')}
            </Button>
          </Stack>
          <FormControlLabel
            control={
              <Checkbox
                checked={sample}
                disabled={blocked}
                onChange={(_, checked) => {
                  setSample(checked)
                  setProbe(undefined)
                }}
              />
            }
            label={t('settings.reverseProxy.mirrors.sample')}
          />
          {probe && (
            <Alert
              severity={probe.status < 400 ? 'success' : 'warning'}
              sx={{ overflowWrap: 'anywhere' }}
            >
              {t('settings.reverseProxy.mirrors.probeResult', {
                status: probe.status,
                first: probe.first_byte_s,
                total: probe.total_s,
                bytes: probe.bytes,
                speed: probe.sample_kb_s,
              })}
              <Box sx={{ userSelect: 'text' }}>
                {probe.final_url} · {probe.final_route}
              </Box>
            </Alert>
          )}
          <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
            {t('settings.reverseProxy.mirrors.edit')}
          </Typography>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <TextField
              select
              size="small"
              label={t('settings.reverseProxy.mirrors.source')}
              value={kind}
              disabled={blocked}
              sx={{ minWidth: 105 }}
              onChange={(event) => {
                setKind(event.target.value === 'conda' ? 'conda' : 'pip')
                changeSource('')
              }}
            >
              <MenuItem value="pip">pip</MenuItem>
              <MenuItem value="conda">Conda</MenuItem>
            </TextField>
            {kind === 'pip' && (
              <TextField
                select
                size="small"
                label={t('settings.reverseProxy.mirrors.scope')}
                value={scope}
                disabled={blocked}
                sx={{ minWidth: 140 }}
                onChange={(event) => {
                  setScope(event.target.value === 'site' ? 'site' : 'user')
                  setPreview(undefined)
                }}
              >
                <MenuItem value="user">
                  {t('settings.reverseProxy.mirrors.userScope')}
                </MenuItem>
                <MenuItem value="site">
                  {t('settings.reverseProxy.mirrors.envScope')}
                </MenuItem>
              </TextField>
            )}
            <TextField
              fullWidth
              size="small"
              multiline={kind === 'conda'}
              maxRows={5}
              label={t(
                kind === 'pip'
                  ? 'settings.reverseProxy.mirrors.pipUrl'
                  : 'settings.reverseProxy.mirrors.channels',
              )}
              disabled={blocked}
              value={source}
              onChange={(event) => changeSource(event.target.value)}
            />
            <Button
              variant="outlined"
              disabled={blocked || !python || !source.trim()}
              onClick={() => void run(previewChanges)}
            >
              {t('settings.reverseProxy.mirrors.preview')}
            </Button>
          </Stack>
          {preview && (
            <Stack spacing={1}>
              <Alert severity="info">{preview.note}</Alert>
              <Typography
                variant="body2"
                sx={{ overflowWrap: 'anywhere', userSelect: 'text' }}
              >
                {preview.target}
              </Typography>
              <Box
                component="pre"
                sx={{
                  m: 0,
                  p: 1,
                  bgcolor: 'action.hover',
                  borderRadius: 1,
                  maxHeight: 240,
                  overflow: 'auto',
                  userSelect: 'text',
                }}
              >
                {preview.diff || t('settings.reverseProxy.mirrors.noChanges')}
              </Box>
              <Button
                sx={{ alignSelf: 'start' }}
                variant="contained"
                disabled={blocked || !preview.changed}
                onClick={() => void run(() => apply(preview.id))}
              >
                {t('settings.reverseProxy.mirrors.apply')}
              </Button>
            </Stack>
          )}
          {inspection && (
            <>
              <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
                {t('settings.reverseProxy.mirrors.backups')}
              </Typography>
              {!inspection.backups.length && (
                <Typography variant="body2">
                  {t('settings.reverseProxy.mirrors.noBackups')}
                </Typography>
              )}
              {inspection.backups.map((backup) => (
                <Stack
                  key={backup.id}
                  direction="row"
                  sx={{
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: 1,
                  }}
                >
                  <Typography
                    variant="body2"
                    sx={{ overflowWrap: 'anywhere', minWidth: 0 }}
                  >
                    {backup.kind} · {date.format(backup.created * 1000)} ·{' '}
                    {backup.target}
                  </Typography>
                  {backup.restored ? (
                    <Typography variant="caption">
                      {t('settings.reverseProxy.mirrors.restored')}
                    </Typography>
                  ) : restoreId === backup.id ? (
                    <Stack direction="row">
                      <Button
                        disabled={blocked}
                        onClick={() => setRestoreId(undefined)}
                      >
                        {t('settings.reverseProxy.actions.cancel')}
                      </Button>
                      <Button
                        color="warning"
                        variant="contained"
                        disabled={blocked}
                        onClick={() => void run(() => restore(backup.id))}
                      >
                        {t('settings.reverseProxy.mirrors.confirmRestore')}
                      </Button>
                    </Stack>
                  ) : (
                    <Button
                      disabled={blocked}
                      onClick={() => setRestoreId(backup.id)}
                    >
                      {t('settings.reverseProxy.mirrors.restore')}
                    </Button>
                  )}
                </Stack>
              ))}
            </>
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
