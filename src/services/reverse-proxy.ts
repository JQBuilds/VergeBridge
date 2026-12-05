import useSWR from 'swr'

import {
  getReverseProxyMixedPort,
  getReverseProxyState,
  requestReverseProxy,
} from './cmds'

export const PASSWORD_AUTH = '密码登录'
export const KEY_AUTH = 'SSH 密钥 / Agent'

export interface ReverseProxyProfile {
  id: string
  name: string
  host: string
  port: number
  username: string
  auth: typeof PASSWORD_AUTH | typeof KEY_AUTH
  key_path: string
  proxy_host: string
  proxy_port: number
  remote_port: number
  vscode_proxy: boolean
  smart_routing: boolean
  stable_relay: boolean
  direct_domains: string
}

export interface ReverseProxySettings {
  autoSyncMixedPort: boolean
}

export interface PendingHostKey {
  requestId: string
  hostname: string
  algorithm: string
  fingerprint: string
}

export interface ReverseProxySnapshot {
  state:
    | 'disconnected'
    | 'connecting'
    | 'connected'
    | 'enabled'
    | 'reconnecting'
  activity: string | null
  error: string | null
  localState: 'unknown' | 'reachable' | 'unreachable'
  activeProfileId: string | null
  relayActive: boolean
  tunnelPort: number
  remotePort: number | null
  proxyHost: string | null
  proxyPort: number | null
  bytesUp: number
  bytesDown: number
  upBps: number
  downBps: number
  activeRelays: number
  startedAt: number | null
  uptimeSec: number
  history30s: { up: number; down: number }[]
  logs: { timestamp: number; message: string }[]
  pendingHostKey: PendingHostKey | null
  profiles: ReverseProxyProfile[]
  globalSettings: ReverseProxySettings
}

type ProfilesResult = { profiles: ReverseProxyProfile[] }
type Acknowledged = { ok: true }

const post = <Result>(path: string, body: object = {}) =>
  requestReverseProxy<Result>(path, body)

export const spbGetState = () => getReverseProxyState<ReverseProxySnapshot>()
export const spbGetMixedPort = getReverseProxyMixedPort

export const useReverseProxyState = () =>
  useSWR('spb/state', spbGetState, {
    refreshInterval: 1000,
    dedupingInterval: 500,
    errorRetryInterval: 1000,
  })

export const useReverseProxyMixedPort = (enabled: boolean) =>
  useSWR(enabled ? 'spb/mixed-port' : null, spbGetMixedPort, {
    refreshInterval: 1000,
    dedupingInterval: 500,
  })

export const spbSaveProfile = (profile: ReverseProxyProfile) =>
  post<ProfilesResult & { profile: ReverseProxyProfile }>('/profiles/save', {
    profile,
  })

export const spbDeleteProfile = (id: string) =>
  post<ProfilesResult>('/profiles/delete', { id })

export const spbImportProfiles = (path: string) =>
  post<
    ProfilesResult & {
      added: ReverseProxyProfile[]
      duplicates: ReverseProxyProfile[]
      skipped: string[]
    }
  >('/profiles/import', { path })

export const spbSaveSettings = (settings: Partial<ReverseProxySettings>) =>
  post<{ globalSettings: ReverseProxySettings }>('/settings', settings)

export const spbConnect = (profile: ReverseProxyProfile, secret: string) =>
  post<Acknowledged>('/connect', { profile, secret })

export const spbEnable = () => post<Acknowledged>('/enable')
export const spbDisable = () => post<Acknowledged>('/disable')
export const spbDisconnect = () => post<Acknowledged>('/disconnect')
export const spbTestProxy = () =>
  post<Acknowledged & { result: string }>('/test-proxy')
export const spbProbeLocal = (host: string, port: number) =>
  post<{ reachable: boolean; localState: 'reachable' | 'unreachable' }>(
    '/probe-local',
    { host, port },
  )
export const spbUninstall = () => post<Acknowledged>('/uninstall')
export const spbClearLogs = () => post<Acknowledged>('/logs/clear')

export const spbRespondHostKey = (requestId: string, accept: boolean) =>
  post<Acknowledged>('/hostkey/respond', { requestId, accept })

export interface MirrorSource {
  url: string
  route: string
}

export interface MirrorInspection {
  pip: {
    index: string
    extra: string
    route: string
    installed: boolean
    error?: string
  }
  conda: {
    executable: string
    urls: (MirrorSource & { channel: string })[]
    error?: string
  }
  models: (MirrorSource & { name: string; installed: boolean })[]
  warnings: string[]
  system: {
    apt: { file: string; urls: string[] }[]
    docker: { file: string; mirrors: string[] }[]
    docker_running?: string[] | null
    notes: string[]
  }
  backups: {
    id: string
    kind: string
    target: string
    created: number
    restored: boolean
  }[]
}

export type MirrorProbeMode = 'current' | 'direct' | 'proxy'
export type MirrorPreview = {
  id: string
  target: string
  changed: boolean
  diff: string
  note: string
}
export type MirrorProbe = MirrorSource & {
  final_url: string
  final_route: string
  status: number
  bytes: number
  first_byte_s: number
  total_s: number
  sample_kb_s: number
}

type MirrorOperations = {
  discover: {
    args: Record<string, never>
    result: { environments: { python: string; name: string }[]; conda: string }
  }
  inspect: { args: { python: string }; result: MirrorInspection }
  probe: {
    args: { url: string; mode: MirrorProbeMode; sample: boolean }
    result: MirrorProbe
  }
  preview: {
    args: { python: string } & (
      | { kind: 'pip'; url: string; scope: 'user' | 'site' }
      | { kind: 'conda'; channels: string[] }
    )
    result: MirrorPreview
  }
  apply: {
    args: { id: string }
    result: { message: string; backup_id?: string }
  }
  restore: { args: { id: string }; result: { message: string } }
}

export async function spbCallMirrors<Operation extends keyof MirrorOperations>(
  operation: Operation,
  args: MirrorOperations[Operation]['args'],
) {
  const { result } = await post<
    Acknowledged & { result: MirrorOperations[Operation]['result'] }
  >('/mirrors/call', { operation, args })
  return result
}

// Keep this list in sync with DEFAULT_DIRECT_DOMAINS in spb-engine/routing.py.
export const DEFAULT_DIRECT_DOMAINS = [
  '.modelscope.cn',
  '.modelscope.net',
  '.hf-mirror.com',
  '.tuna.tsinghua.edu.cn',
  '.mirrors.ustc.edu.cn',
  '.mirrors.aliyun.com',
  '.pypi.aliyun.com',
  '.npmmirror.com',
  '.mirrors.cloud.tencent.com',
  '.mirrors.huaweicloud.com',
  '.repo.huaweicloud.com',
  '.mirrors.sjtug.sjtu.edu.cn',
  '.mirror.sjtu.edu.cn',
  '.mirrors.bfsu.edu.cn',
  '.mirrors.nju.edu.cn',
  '.mirrors.cernet.edu.cn',
  '.pypi.doubanio.com',
  '.gitee.com',
  '.oss-cn-beijing.aliyuncs.com',
  '.oss-cn-hangzhou.aliyuncs.com',
  '.oss-cn-shanghai.aliyuncs.com',
  '.oss-cn-shenzhen.aliyuncs.com',
  '.oss-cn-guangzhou.aliyuncs.com',
  '.oss-cn-wulanchabu.aliyuncs.com',
  '.cn-beijing.oss.aliyuncs.com',
  '.cn-hangzhou.oss.aliyuncs.com',
  '.cn-shanghai.oss.aliyuncs.com',
  '.cn-shenzhen.oss.aliyuncs.com',
  '.cn-guangzhou.oss.aliyuncs.com',
  '.cn-wulanchabu.oss.aliyuncs.com',
].join(',')
