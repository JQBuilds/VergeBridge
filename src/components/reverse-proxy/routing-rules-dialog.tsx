import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  TextField,
} from '@mui/material'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { DEFAULT_DIRECT_DOMAINS } from '@/services/reverse-proxy'

export function RoutingRulesDialog({
  domains,
  busy,
  onSave,
  onClose,
}: {
  domains: string
  busy: boolean
  onSave: (domains: string) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [value, setValue] = useState(() => domains.split(',').join('\n'))

  return (
    <Dialog open fullWidth maxWidth="sm" onClose={busy ? undefined : onClose}>
      <DialogTitle>{t('settings.reverseProxy.policy.rules')}</DialogTitle>
      <DialogContent>
        <TextField
          fullWidth
          multiline
          minRows={8}
          maxRows={14}
          margin="dense"
          disabled={busy}
          label={t('settings.reverseProxy.policy.domains')}
          helperText={t('settings.reverseProxy.policy.domainsHint')}
          value={value}
          onChange={(event) => setValue(event.target.value)}
        />
      </DialogContent>
      <DialogActions sx={{ flexWrap: 'wrap' }}>
        <Button
          disabled={busy}
          onClick={() => setValue(DEFAULT_DIRECT_DOMAINS.split(',').join('\n'))}
        >
          {t('settings.reverseProxy.policy.reset')}
        </Button>
        <Button disabled={busy} onClick={onClose}>
          {t('settings.reverseProxy.actions.cancel')}
        </Button>
        <Button
          disabled={busy}
          variant="contained"
          onClick={() => onSave(value)}
        >
          {t('settings.reverseProxy.actions.save')}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
