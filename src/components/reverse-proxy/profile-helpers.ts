import type { ReverseProxyProfile } from '@/services/reverse-proxy'

export function extractParentDirectory(
  filePath?: string | null,
): string | undefined {
  const trimmed = filePath?.trim()
  if (!trimmed) return undefined
  const normalized = trimmed.replace(/[\\/]+$/, '')
  if (!normalized) return undefined
  const slashIdx = Math.max(
    normalized.lastIndexOf('/'),
    normalized.lastIndexOf('\\'),
  )
  if (slashIdx === -1) return undefined
  if (slashIdx === 0) return '/'
  const parent = normalized.slice(0, slashIdx)
  // Handle Windows drive root like "C:" -> "C:\"
  if (/^[A-Za-z]:$/.test(parent)) {
    return `${parent}\\`
  }
  return parent
}

export function resolveKeyPickerDefaultDir(options: {
  currentKeyPath?: string | null
  keyPathValid?: boolean
  lastKeyDirectory?: string | null
  defaultSshDir?: string | null
}): string | undefined {
  if (options.keyPathValid) {
    const parent = extractParentDirectory(options.currentKeyPath)
    if (parent) return parent
  }
  const lastDir = options.lastKeyDirectory?.trim()
  if (lastDir) return lastDir
  const defaultDir = options.defaultSshDir?.trim()
  if (defaultDir) return defaultDir
  return undefined
}

export function resolveInitialProfileId(options: {
  searchSelection: string | null
  activeProfileId: string | null
  lastSelectedProfileId?: string | null
  profiles: { id: string }[]
}): string | undefined {
  if (options.searchSelection === '') return undefined
  const available = new Set(options.profiles.map((p) => p.id))
  for (const candidate of [
    options.searchSelection,
    options.activeProfileId,
    options.lastSelectedProfileId ?? null,
  ]) {
    if (candidate && available.has(candidate)) {
      return candidate
    }
  }
  return options.profiles[0]?.id
}

export function hasUnsavedChanges(
  profile: ReverseProxyProfile | undefined,
  edits: Partial<ReverseProxyProfile>,
): boolean {
  if (!profile) return false
  return (Object.keys(edits) as (keyof ReverseProxyProfile)[]).some((key) => {
    const edited = edits[key]
    if (edited === undefined) return false
    return edited !== profile[key]
  })
}
