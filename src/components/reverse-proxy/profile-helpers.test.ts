import { describe, expect, it } from 'vitest'

import { KEY_AUTH, type ReverseProxyProfile } from '@/services/reverse-proxy'

import {
  extractParentDirectory,
  hasUnsavedChanges,
  resolveInitialProfileId,
  resolveKeyPickerDefaultDir,
} from './profile-helpers'

const SAMPLE_PROFILE: ReverseProxyProfile = {
  id: 'prof-1',
  name: 'server-a',
  host: '10.0.0.1',
  port: 22,
  username: 'alice',
  auth: KEY_AUTH,
  key_path: '/home/alice/.ssh/id_ed25519',
  proxy_host: '127.0.0.1',
  proxy_port: 7897,
  remote_port: 17890,
  vscode_proxy: true,
  smart_routing: true,
  stable_relay: true,
  direct_domains: '',
}

describe('extractParentDirectory', () => {
  it('extracts POSIX and Windows parent directories', () => {
    expect(extractParentDirectory('/Users/alice/.ssh/id_ed25519')).toBe(
      '/Users/alice/.ssh',
    )
    expect(extractParentDirectory('C:\\Users\\alice\\.ssh\\id_ed25519')).toBe(
      'C:\\Users\\alice\\.ssh',
    )
    expect(extractParentDirectory('C:\\id_ed25519')).toBe('C:\\')
    expect(extractParentDirectory('/id_ed25519')).toBe('/')
  })

  it('returns undefined for empty or bare filenames', () => {
    expect(extractParentDirectory('')).toBeUndefined()
    expect(extractParentDirectory(null)).toBeUndefined()
    expect(extractParentDirectory('id_ed25519')).toBeUndefined()
  })
})

describe('resolveKeyPickerDefaultDir', () => {
  it('prefers valid current key parent, then lastKeyDirectory, then defaultSshDir', () => {
    expect(
      resolveKeyPickerDefaultDir({
        currentKeyPath: '/Users/alice/keys/id_ed25519',
        keyPathValid: true,
        lastKeyDirectory: '/Users/alice/last',
        defaultSshDir: '/Users/alice/.ssh',
      }),
    ).toBe('/Users/alice/keys')

    expect(
      resolveKeyPickerDefaultDir({
        currentKeyPath: '/Users/alice/deleted/id_old',
        keyPathValid: false,
        lastKeyDirectory: '/Users/alice/last',
        defaultSshDir: '/Users/alice/.ssh',
      }),
    ).toBe('/Users/alice/last')

    expect(
      resolveKeyPickerDefaultDir({
        currentKeyPath: '/Users/alice/deleted/id_old',
        keyPathValid: false,
        lastKeyDirectory: null,
        defaultSshDir: '/Users/alice/.ssh',
      }),
    ).toBe('/Users/alice/.ssh')

    expect(resolveKeyPickerDefaultDir({})).toBeUndefined()
  })
})

describe('resolveInitialProfileId', () => {
  const profiles = [{ id: 'a' }, { id: 'b' }, { id: 'c' }]

  it('follows priority: explicit new -> search -> active -> lastSelected -> first', () => {
    expect(
      resolveInitialProfileId({
        searchSelection: '',
        activeProfileId: 'b',
        lastSelectedProfileId: 'c',
        profiles,
      }),
    ).toBeUndefined()

    expect(
      resolveInitialProfileId({
        searchSelection: 'c',
        activeProfileId: 'b',
        lastSelectedProfileId: 'a',
        profiles,
      }),
    ).toBe('c')

    expect(
      resolveInitialProfileId({
        searchSelection: null,
        activeProfileId: 'b',
        lastSelectedProfileId: 'c',
        profiles,
      }),
    ).toBe('b')

    expect(
      resolveInitialProfileId({
        searchSelection: null,
        activeProfileId: null,
        lastSelectedProfileId: 'c',
        profiles,
      }),
    ).toBe('c')

    expect(
      resolveInitialProfileId({
        searchSelection: null,
        activeProfileId: null,
        lastSelectedProfileId: 'deleted-id',
        profiles,
      }),
    ).toBe('a')
  })
})

describe('hasUnsavedChanges', () => {
  it('detects real edits and ignores identical values', () => {
    expect(hasUnsavedChanges(undefined, { host: '1.2.3.4' })).toBe(false)
    expect(hasUnsavedChanges(SAMPLE_PROFILE, {})).toBe(false)
    expect(
      hasUnsavedChanges(SAMPLE_PROFILE, {
        host: SAMPLE_PROFILE.host,
        port: SAMPLE_PROFILE.port,
      }),
    ).toBe(false)
    expect(hasUnsavedChanges(SAMPLE_PROFILE, { port: 2222 })).toBe(true)
  })
})
