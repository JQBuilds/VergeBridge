import { Alert, Box, Button, Stack, Switch } from '@mui/material'
import { useLockFn } from 'ahooks'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router'

import { HostkeyDialog } from '@/components/reverse-proxy/hostkey-dialog'
import { MirrorManagerDialog } from '@/components/reverse-proxy/mirror-manager-dialog'
import { RoutingRulesDialog } from '@/components/reverse-proxy/routing-rules-dialog'
import { showNotice } from '@/services/notice-service'
import {
  spbCallMirrors,
  spbRetryEngine,
  spbSaveProfile,
  spbSaveSettings,
  useReverseProxyState,
  type ReverseProxyProfile,
} from '@/services/reverse-proxy'
import { formatReverseProxyError } from '@/utils/reverse-proxy-error'

import { SettingItem, SettingList } from './mods/setting-comp'

export default function SettingReverseProxy({
  onError,
}: {
  onError: (error: unknown) => void
}) {
  const { t } = useTranslation()
  const { data, error, mutate } = useReverseProxyState()
  const [search, setSearch] = useSearchParams()
  const [busy, setBusy] = useState(false)
  const [editingRules, setEditingRules] = useState(false)
  const [environments, setEnvironments] = useState<
    { python: string; name: string }[] | null
  >(null)
  const connected = data?.state === 'connected' || data?.state === 'enabled'
  const selectedId = search.get('reverseProxyProfile') ?? data?.activeProfileId
  const profile =
    data?.profiles.find(({ id }) => id === selectedId) ?? data?.profiles[0]
  const blocked = busy || Boolean(error) || Boolean(data?.activity)
  const run = useLockFn(async (action: () => Promise<unknown>) => {
    setBusy(true)
    try {
      await action()
      await mutate()
    } catch (err) {
      onError(err)
    } finally {
      setBusy(false)
    }
  })

  const saveProfile = async (changes: Partial<ReverseProxyProfile>) => {
    if (!profile) return
    await spbSaveProfile({ ...profile, ...changes })
    if (connected && profile.id === data?.activeProfileId) {
      showNotice.info(t('settings.reverseProxy.policy.reconnect'))
    }
  }

  const openMirrors = () => {
    if (!connected) {
      showNotice.info(t('settings.reverseProxy.mirrors.connectFirst'))
      return
    }
    void run(async () => {
      const result = await spbCallMirrors('discover', {})
      setEnvironments(result.environments)
    })
  }

  return (
    <>
      <SettingList title={t('settings.reverseProxy.policy.title')}>
        {error && (
          <Box component="li" sx={{ px: 2, listStyle: 'none' }}>
            <Alert
              severity="error"
              action={
                <Button
                  color="inherit"
                  size="small"
                  disabled={busy}
                  onClick={() => void run(() => spbRetryEngine())}
                >
                  {t('settings.reverseProxy.engine.retry')}
                </Button>
              }
            >
              {t('settings.reverseProxy.feedback.unavailable', {
                error: formatReverseProxyError(error, t).summary,
              })}
            </Alert>
          </Box>
        )}
        <SettingItem label={t('settings.reverseProxy.policy.autoSync')}>
          <Switch
            checked={data?.globalSettings.autoSyncMixedPort ?? false}
            disabled={!data || blocked}
            slotProps={{
              input: {
                'aria-label': t('settings.reverseProxy.policy.autoSync'),
              },
            }}
            onChange={(_, checked) =>
              void run(() => spbSaveSettings({ autoSyncMixedPort: checked }))
            }
          />
        </SettingItem>
        {profile && data && (
          <SettingItem label={t('settings.reverseProxy.policy.profile')}>
            <Box
              component="select"
              aria-label={t('settings.reverseProxy.policy.profile')}
              value={profile.id}
              disabled={busy || editingRules}
              sx={{
                maxWidth: '55%',
                p: 0.75,
                bgcolor: 'background.paper',
                color: 'text.primary',
                borderColor: 'divider',
                borderRadius: 1,
              }}
              onChange={(event: React.ChangeEvent<HTMLSelectElement>) => {
                setSearch(
                  { reverseProxyProfile: event.target.value },
                  { replace: true },
                )
              }}
            >
              {data.profiles.map(({ id, name }) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </Box>
          </SettingItem>
        )}
        <SettingItem
          label={t('settings.reverseProxy.policy.smartRouting')}
          secondary={
            data && !profile
              ? t('settings.reverseProxy.feedback.saveFirst')
              : undefined
          }
        >
          <Stack direction="row" sx={{ alignItems: 'center' }}>
            <Button
              size="small"
              disabled={!profile || blocked}
              onClick={() => setEditingRules(true)}
            >
              {t('settings.reverseProxy.policy.rules')}
            </Button>
            <Switch
              checked={profile?.smart_routing ?? false}
              disabled={!profile || blocked}
              slotProps={{
                input: {
                  'aria-label': t('settings.reverseProxy.policy.smartRouting'),
                },
              }}
              onChange={(_, checked) =>
                void run(() => saveProfile({ smart_routing: checked }))
              }
            />
          </Stack>
        </SettingItem>
        <SettingItem label={t('settings.reverseProxy.policy.stableRelay')}>
          <Switch
            checked={profile?.stable_relay ?? false}
            disabled={!profile || blocked}
            slotProps={{
              input: {
                'aria-label': t('settings.reverseProxy.policy.stableRelay'),
              },
            }}
            onChange={(_, checked) =>
              void run(() => saveProfile({ stable_relay: checked }))
            }
          />
        </SettingItem>
        <SettingItem label={t('settings.reverseProxy.policy.editorSync')}>
          <Switch
            checked={profile?.vscode_proxy ?? false}
            disabled={!profile || blocked}
            slotProps={{
              input: {
                'aria-label': t('settings.reverseProxy.policy.editorSync'),
              },
            }}
            onChange={(_, checked) =>
              void run(() => saveProfile({ vscode_proxy: checked }))
            }
          />
        </SettingItem>
        <SettingItem label={t('settings.reverseProxy.mirrors.title')}>
          <Button
            size="small"
            aria-label={t('settings.reverseProxy.mirrors.title')}
            disabled={blocked}
            onClick={openMirrors}
          >
            {t('settings.reverseProxy.mirrors.manage')}
          </Button>
        </SettingItem>
      </SettingList>
      {editingRules && profile && (
        <RoutingRulesDialog
          key={profile.id}
          domains={profile.direct_domains}
          busy={busy}
          onClose={() => setEditingRules(false)}
          onSave={(direct_domains) =>
            void run(async () => {
              await saveProfile({ direct_domains })
              setEditingRules(false)
            })
          }
        />
      )}
      {environments && (
        <MirrorManagerDialog
          environments={environments}
          connected={connected}
          onClose={() => setEnvironments(null)}
          onError={onError}
        />
      )}
      <HostkeyDialog
        pending={data?.pendingHostKey}
        refresh={() => mutate()}
        onError={onError}
      />
    </>
  )
}
