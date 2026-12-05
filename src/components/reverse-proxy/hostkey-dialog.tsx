import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Typography,
} from '@mui/material'
import { useLockFn } from 'ahooks'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  spbRespondHostKey,
  type PendingHostKey,
} from '@/services/reverse-proxy'

import { reverseProxyMonoFont } from './display'

export function HostkeyDialog({
  pending,
  refresh,
  onError,
}: {
  pending: PendingHostKey | null | undefined
  refresh: () => Promise<unknown>
  onError: (error: unknown) => void
}) {
  const { t } = useTranslation()
  const [answered, setAnswered] = useState<string>()
  const [busy, setBusy] = useState(false)
  const respond = useLockFn(async (accept: boolean) => {
    if (!pending) return
    setBusy(true)
    try {
      await spbRespondHostKey(pending.requestId, accept)
      setAnswered(pending.requestId)
      await refresh()
    } catch (error) {
      onError(error)
    } finally {
      setBusy(false)
    }
  })

  return (
    <Dialog
      open={!!pending && pending.requestId !== answered}
      fullWidth
      maxWidth="sm"
    >
      <DialogTitle>{t('settings.reverseProxy.hostKey.title')}</DialogTitle>
      <DialogContent>
        <Typography>
          {t('settings.reverseProxy.hostKey.message', {
            host: pending?.hostname,
          })}
        </Typography>
        <Typography
          sx={{
            mt: 1,
            fontFamily: reverseProxyMonoFont,
            userSelect: 'text',
            overflowWrap: 'anywhere',
          }}
        >
          {pending?.algorithm} {pending?.fingerprint}
        </Typography>
      </DialogContent>
      <DialogActions>
        <Button disabled={busy} onClick={() => void respond(false)}>
          {t('settings.reverseProxy.hostKey.reject')}
        </Button>
        <Button
          disabled={busy}
          variant="contained"
          onClick={() => void respond(true)}
        >
          {t('settings.reverseProxy.hostKey.accept')}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
