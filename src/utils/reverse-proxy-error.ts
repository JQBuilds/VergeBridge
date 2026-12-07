import { errorDetail } from '@/services/notice-service'
import type { TranslationKey } from '@/types/generated/i18n-keys'

export interface ParsedReverseProxyError {
  code?: string
  detail: string
}

const ENGINE_ERROR_KEY_MAP: Readonly<Record<string, TranslationKey>> = {
  SPB_ENGINE_BINARY_MISSING: 'settings.reverseProxy.engineErrors.binaryMissing',
  SPB_ENGINE_START_FAILED: 'settings.reverseProxy.engineErrors.startFailed',
  SPB_ENGINE_HANDSHAKE_TIMEOUT:
    'settings.reverseProxy.engineErrors.handshakeTimeout',
  SPB_ENGINE_HANDSHAKE_INVALID:
    'settings.reverseProxy.engineErrors.handshakeInvalid',
  SPB_ENGINE_EARLY_EOF: 'settings.reverseProxy.engineErrors.earlyEof',
  SPB_ENGINE_HEALTH_FAILED: 'settings.reverseProxy.engineErrors.healthFailed',
  SPB_ENGINE_CONNECTION_REFUSED:
    'settings.reverseProxy.engineErrors.connectionRefused',
  SPB_ENGINE_STOPPED_UNEXPECTEDLY:
    'settings.reverseProxy.engineErrors.stoppedUnexpectedly',
  SPB_ENGINE_SHUTTING_DOWN: 'settings.reverseProxy.engineErrors.shuttingDown',
  SPB_ENGINE_BACKOFF: 'settings.reverseProxy.engineErrors.backoff',
  SPB_ENGINE_REQUEST_FAILED: 'settings.reverseProxy.engineErrors.requestFailed',
}

const SECRET_PATTERN =
  /(X-SPB-Token|SPB_TOKEN|Authorization|password|passphrase|access_token|refresh_token|client_secret)\s*([:=])\s*([^\s,;"']+)/gi

export function sanitizeReverseProxyErrorText(text: string): string {
  return text.replace(SECRET_PATTERN, '$1$2[REDACTED]').trim()
}

function extractNestedDetail(
  input: unknown,
  seen = new Set<unknown>(),
): ParsedReverseProxyError {
  if (input === null || input === undefined) {
    return { detail: '' }
  }
  if (typeof input === 'string') {
    return { detail: input }
  }
  if (typeof input === 'number' || typeof input === 'boolean') {
    return { detail: String(input) }
  }
  if (input instanceof Error) {
    const code =
      typeof (input as { code?: unknown }).code === 'string'
        ? (input as { code?: string }).code
        : undefined
    return { code, detail: input.message || input.name }
  }
  if (typeof input === 'object') {
    if (seen.has(input)) {
      return { detail: '' }
    }
    seen.add(input)
    const record = input as Record<string, unknown>
    const code = typeof record.code === 'string' ? record.code : undefined

    if (typeof record.detail === 'string' && record.detail.trim()) {
      return { code, detail: record.detail }
    }
    if (typeof record.message === 'string' && record.message.trim()) {
      return { code, detail: record.message }
    }
    if (record.error !== undefined) {
      const nested = extractNestedDetail(record.error, seen)
      if (nested.detail) {
        return { code: code ?? nested.code, detail: nested.detail }
      }
    }
    if (record.cause !== undefined) {
      const nested = extractNestedDetail(record.cause, seen)
      if (nested.detail) {
        return { code: code ?? nested.code, detail: nested.detail }
      }
    }
    const fallback = errorDetail(input)
    if (fallback && fallback !== '[object Object]' && fallback !== '{}') {
      return { code, detail: fallback }
    }
    try {
      const serialized = JSON.stringify(input)
      if (serialized && serialized !== '{}') {
        return { code, detail: serialized }
      }
    } catch {
      // ignore circular JSON
    }
    return { code, detail: '' }
  }
  return { detail: String(input) }
}

export function parseReverseProxyError(
  input: unknown,
): ParsedReverseProxyError {
  const extracted = extractNestedDetail(input)
  const sanitized = sanitizeReverseProxyErrorText(extracted.detail)
  return {
    code: extracted.code,
    detail: sanitized === '[object Object]' ? '' : sanitized,
  }
}

export function formatReverseProxyError(
  input: unknown,
  t: (key: TranslationKey) => string,
): { summary: string; detail: string; code?: string } {
  const { code, detail } = parseReverseProxyError(input)
  const i18nKey = code ? ENGINE_ERROR_KEY_MAP[code] : undefined
  if (i18nKey) {
    const summary = t(i18nKey)
    return { summary, detail, code }
  }
  if (detail) {
    return { summary: detail, detail: '', code }
  }
  return {
    summary: t('settings.reverseProxy.engineErrors.unknown'),
    detail: '',
    code,
  }
}
