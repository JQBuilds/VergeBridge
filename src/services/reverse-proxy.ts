import useSWR from 'swr'

import {
  exportReverseProxyDiagnostics,
  getReverseProxyEngineStatus,
  getReverseProxyMixedPort,
  getReverseProxyState,
  requestReverseProxy,
  restartReverseProxyEngine,
  retryReverseProxyEngine,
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
  config_source?: 'manual' | 'ssh_config'
  ssh_config_path?: string
  ssh_host_alias?: string
  identity_files?: string[]
  identities_only?: boolean
  manual_overrides?: string[]
  last_synced_at?: number | null
}

export interface ReverseProxySettings {
  autoSyncMixedPort: boolean
  lastSelectedProfileId?: string | null
  lastKeyDirectory?: string | null
}

export interface KeyValidationResult {
  status:
    | 'empty'
    | 'valid'
    | 'missing'
    | 'not_a_file'
    | 'unreadable'
    | 'public_key'
    | 'invalid_format'
  expandedPath: string
  parentDir: string
  reason: string
}

interface ProfileSyncChange {
  field: string
  oldValue: unknown
  newValue: unknown
  overridden: boolean
}

interface SshAgentSummary {
  available: boolean
  keyCount: number
  source: string
  error: string | null
}

interface ProfileAuthStatus {
  authMode: 'key' | 'password'
  status:
    | 'agent_matched'
    | 'agent_available_unmatched'
    | 'agent_unavailable'
    | 'key_unencrypted'
    | 'passphrase_required'
    | 'key_missing'
    | 'agent_default'
    | 'password'
  agentAvailable: boolean
  agentKeyCount: number
  matchingIdentityLoaded: boolean
  matchedFingerprint: string | null
  keyEncrypted: boolean | null
  identitiesOnly: boolean
  passphraseOptional: boolean
  pubMismatch: boolean
  loadCommand: string | null
}

export interface ProfileSyncStatus {
  profileId: string
  configSource: 'manual' | 'ssh_config'
  sshConfigPath: string | null
  sshHostAlias: string | null
  syncState:
    | 'in_sync'
    | 'update_available'
    | 'migration_available'
    | 'manual'
    | 'source_missing'
    | 'host_missing'
    | 'parse_error'
    | 'unsupported'
  keyStatus: KeyValidationResult
  authStatus?: ProfileAuthStatus
  changes: ProfileSyncChange[]
  manualOverrides: string[]
  warnings: string[]
  error: string | null
  suggestedAlias: string | null
  suggestedConfigPath: string | null
  lastSyncedAt: number | null
}

interface ImportUpdatableItem {
  profileId: string
  name: string
  alias: string
  configSource: 'manual' | 'ssh_config'
  sshConfigPath: string
  changes: ProfileSyncChange[]
}

export interface SshConfigSyncResult {
  updated: {
    profileId: string
    name: string
    alias: string
    changes: ProfileSyncChange[]
  }[]
  skipped: {
    profileId: string
    name: string
    alias?: string
    reason: string
  }[]
  conflicts: {
    profileId: string
    name: string
    alias: string
    changes: ProfileSyncChange[]
  }[]
  failed: {
    profileId: string
    name: string
    alias?: string
    reason: string
  }[]
  profiles: ReverseProxyProfile[]
  profileSyncStatuses: Record<string, ProfileSyncStatus>
}

export interface PendingHostKey {
  requestId: string
  hostname: string
  algorithm: string
  fingerprint: string
}

type EngineLifecycleState =
  | 'stopped'
  | 'starting'
  | 'ready'
  | 'recovering'
  | 'stopping'
  | 'failed'

export interface ReverseProxyEngineStatus {
  state: EngineLifecycleState
  appVersion: string
  engineVersion: string | null
  os: string
  arch: string
  pid: number | null
  port: number | null
  lastStartupMs: number | null
  startedAtMs: number | null
  recoveryAttempts: number
  consecutiveFailures: number
  nextRetryInMs: number | null
  sessionInterruptedByRestart: boolean
  lastError: {
    code: string
    detail: string
    timestampMs: number
  } | null
  logPath: string | null
  recentLogs: string[]
}

interface IdeProcessInfo {
  pid: number
  name: string
  version: string | null
  startTime: number | null
  proxyMatch: boolean | null
  detectedProxy: string | null
  hasNoProxy: boolean | null
  verificationStatus:
    | 'proxy_inherited'
    | 'proxy_missing'
    | 'proxy_mismatch'
    | 'proxy_inactive'
    | 'verification_unavailable'
}

export interface IdeStatusItem {
  id: 'antigravity_hub' | 'antigravity_legacy' | 'vscode' | 'codex'
  label: string
  installed: boolean
  configMode: 'shell_env' | 'settings_json'
  configStatus:
    | 'configured'
    | 'skipped'
    | 'shell_env'
    | 'failed'
    | 'not_installed'
  configError: string | null
  settingsFileExists: boolean
  settingsProxy: string | null
  processStatus:
    | 'proxy_inherited'
    | 'restart_required'
    | 'verification_unavailable'
    | 'not_running'
    | 'running'
  restartRequired: boolean
  restartCommand: string | null
  processes: IdeProcessInfo[]
}

interface ShellStatusInfo {
  connected: boolean
  loginShell: string
  isBash: boolean | null
  bashrc: {
    present: boolean
    positionOk: boolean
    needsMigration: boolean
    duplicateBlocks: number
    corrupted: boolean
    hasNonInteractiveGuard: boolean
    error: string | null
  } | null
  expectedProxy?: string | null
  nonInteractiveHttpProxy?: string | null
  nonInteractiveHttpsProxy?: string | null
  nonInteractiveNoProxy?: string | null
  nonInteractiveOk: boolean
}

export interface IdeInspectionResult {
  loginShell: string
  expectedProxy: string | null
  items: IdeStatusItem[]
  shell?: ShellStatusInfo
  checkedAt?: number
}

export interface DiagnosticCheckItem {
  id: string
  status: 'pass' | 'warn' | 'fail' | 'skipped' | 'unavailable'
  summary: string
  detail: string
  remediation: string
}

export interface ReverseProxyDiagnosticsResult {
  checkedAt: number
  engineVersion: string
  connected: boolean
  enabled: boolean
  checks: DiagnosticCheckItem[]
  ideStatus: IdeInspectionResult | null
  shellStatus: ShellStatusInfo | null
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
  profileSyncStatuses?: Record<string, ProfileSyncStatus>
  sshAgent?: SshAgentSummary
  defaultSshDir?: string
  defaultSshConfigPath?: string
  globalSettings: ReverseProxySettings
  engineVersion?: string
  ideStatus?: IdeInspectionResult | null
  shellStatus?: ShellStatusInfo | null
}

type ProfilesResult = { profiles: ReverseProxyProfile[] }
type Acknowledged = { ok: true }

const post = <Result>(path: string, body: object = {}) =>
  requestReverseProxy<Result>(path, body)

const spbGetState = () => getReverseProxyState<ReverseProxySnapshot>()
const spbGetEngineStatus = () =>
  getReverseProxyEngineStatus<ReverseProxyEngineStatus>()
export const spbGetMixedPort = getReverseProxyMixedPort

export const useReverseProxyState = () =>
  useSWR('spb/state', spbGetState, {
    refreshInterval: 1000,
    dedupingInterval: 500,
    errorRetryInterval: 2000,
    keepPreviousData: true,
  })

export const useReverseProxyEngineStatus = () =>
  useSWR('spb/engine-status', spbGetEngineStatus, {
    refreshInterval: 2000,
    dedupingInterval: 500,
  })

export const spbRetryEngine = () =>
  retryReverseProxyEngine<ReverseProxyEngineStatus>()

export const spbRestartEngine = () =>
  restartReverseProxyEngine<ReverseProxyEngineStatus>()

export const spbExportDiagnostics = (path: string) =>
  exportReverseProxyDiagnostics(path)

export const spbInspectIde = () => post<IdeInspectionResult>('/ide/inspect')

export const spbRestartIde = (target: IdeStatusItem['id'], pids?: number[]) =>
  post<{
    target: string
    stopped: number[]
    stillRunning: number[]
    skipped: { pid: number; reason: string }[]
    ideStatus?: IdeInspectionResult
  }>('/ide/restart', { target, confirm: true, ...(pids ? { pids } : {}) })

export const spbRunDiagnostics = (includeOauthCheck = false) =>
  post<ReverseProxyDiagnosticsResult>('/diagnostics/run', {
    includeOauthCheck,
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

export const spbPatchProfile = (
  id: string,
  patch: Partial<ReverseProxyProfile>,
  options?: { markManualOverride?: boolean; clearOverrides?: boolean },
) =>
  post<
    ProfilesResult & {
      profile: ReverseProxyProfile
      profileSyncStatuses: Record<string, ProfileSyncStatus>
      savedAt: number
    }
  >('/profiles/patch', {
    id,
    patch,
    ...(options?.markManualOverride !== undefined
      ? { markManualOverride: options.markManualOverride }
      : {}),
    ...(options?.clearOverrides !== undefined
      ? { clearOverrides: options.clearOverrides }
      : {}),
  })

export const spbValidateKeyPath = (path: string) =>
  post<KeyValidationResult>('/profiles/validate-key', { path })

export const spbRefreshSshConfig = (path?: string) =>
  post<{
    profileSyncStatuses: Record<string, ProfileSyncStatus>
    warnings: string[]
  }>('/ssh-config/refresh', path ? { path } : {})

export const spbRefreshSshAgent = () =>
  post<{
    sshAgent: SshAgentSummary
    profileSyncStatuses: Record<string, ProfileSyncStatus>
  }>('/ssh-agent/refresh')

export const spbSyncSshConfig = (payload: {
  profileId?: string
  profileIds?: string[]
  allLinked?: boolean
  includeLegacy?: boolean
  linkLegacy?: boolean
  clearOverrides?: boolean
  respectOverrides?: boolean
  alias?: string
  sshConfigPath?: string
}) => post<SshConfigSyncResult>('/ssh-config/sync', payload)

export const spbDeleteProfile = (id: string) =>
  post<ProfilesResult>('/profiles/delete', { id })

export const spbImportProfiles = (path: string) =>
  post<
    ProfilesResult & {
      added: ReverseProxyProfile[]
      duplicates: ReverseProxyProfile[]
      updatable?: ImportUpdatableItem[]
      skipped: string[]
      warnings?: string[]
      profileSyncStatuses?: Record<string, ProfileSyncStatus>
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

interface MirrorSource {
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
