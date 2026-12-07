import { describe, expect, it } from 'vitest'

import {
  formatReverseProxyError,
  parseReverseProxyError,
  sanitizeReverseProxyErrorText,
} from './reverse-proxy-error'

const mockT = (key: string) => key

describe('reverse-proxy-error', () => {
  it('never renders [object Object] for Tauri CommandFailure objects', () => {
    const tauriFailure = {
      code: 'SPB_ENGINE_HANDSHAKE_TIMEOUT',
      detail: 'Engine startup handshake timed out after 25s.',
    }
    const formatted = formatReverseProxyError(tauriFailure, mockT)
    expect(formatted.summary).toBe(
      'settings.reverseProxy.engineErrors.handshakeTimeout',
    )
    expect(formatted.detail).toBe(
      'Engine startup handshake timed out after 25s.',
    )
    expect(formatted.summary).not.toContain('[object Object]')
    expect(formatted.detail).not.toContain('[object Object]')
  })

  it('handles plain strings, Error instances, nested objects, and unknown values', () => {
    expect(formatReverseProxyError('plain error', mockT).summary).toBe(
      'plain error',
    )
    expect(formatReverseProxyError(new Error('js boom'), mockT).summary).toBe(
      'js boom',
    )
    expect(
      formatReverseProxyError({ error: { message: 'nested msg' } }, mockT)
        .summary,
    ).toBe('nested msg')
    expect(formatReverseProxyError({}, mockT).summary).toBe(
      'settings.reverseProxy.engineErrors.unknown',
    )
    expect(formatReverseProxyError(null, mockT).summary).toBe(
      'settings.reverseProxy.engineErrors.unknown',
    )
  })

  it('redacts sensitive tokens and passwords from error details', () => {
    const raw =
      'Failed with X-SPB-Token: deadbeef1234 password=secretpass access_token=tok999'
    const sanitized = sanitizeReverseProxyErrorText(raw)
    expect(sanitized).not.toContain('deadbeef1234')
    expect(sanitized).not.toContain('secretpass')
    expect(sanitized).not.toContain('tok999')
    expect(parseReverseProxyError({ detail: raw }).detail).not.toContain(
      'secretpass',
    )
  })
})
