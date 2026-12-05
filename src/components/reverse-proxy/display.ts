import type { Theme } from '@mui/material/styles'

export const reverseProxyMonoFont =
  "'Cascadia Mono', 'JetBrains Mono', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace"

export function getReverseProxySurfaces(isDark: boolean) {
  return isDark
    ? {
        cardBg: '#282a36',
        cardBorder: 'rgba(255, 255, 255, 0.08)',
        hairline: 'rgba(255, 255, 255, 0.08)',
        subtleBg: 'rgba(255, 255, 255, 0.04)',
        subtleHoverBg: 'rgba(255, 255, 255, 0.08)',
        inputBg: 'rgba(255, 255, 255, 0.045)',
        inputDisabledBg: 'rgba(255, 255, 255, 0.025)',
        inputFocusBg: 'rgba(255, 255, 255, 0.07)',
        inputBorder: 'rgba(255, 255, 255, 0.11)',
        inputHoverBorder: 'rgba(255, 255, 255, 0.24)',
        pillBg: 'rgba(255, 255, 255, 0.06)',
        pillBorder: 'rgba(255, 255, 255, 0.10)',
        disabledBtnBg: 'rgba(255, 255, 255, 0.06)',
        disabledBtnText: 'rgba(255, 255, 255, 0.34)',
        sparkBaseline: 'rgba(255, 255, 255, 0.18)',
      }
    : {
        cardBg: '#ffffff',
        cardBorder: 'rgba(15, 23, 42, 0.06)',
        hairline: 'rgba(15, 23, 42, 0.07)',
        subtleBg: '#f6f7f9',
        subtleHoverBg: '#eef1f5',
        inputBg: '#f7f8fa',
        inputDisabledBg: '#f2f4f7',
        inputFocusBg: '#ffffff',
        inputBorder: 'rgba(15, 23, 42, 0.10)',
        inputHoverBorder: 'rgba(15, 23, 42, 0.22)',
        pillBg: '#f3f5f8',
        pillBorder: 'rgba(15, 23, 42, 0.08)',
        disabledBtnBg: '#eef1f5',
        disabledBtnText: '#9aa3b2',
        sparkBaseline: 'rgba(15, 23, 42, 0.14)',
      }
}

export const reverseProxyCard = {
  p: 2,
  minWidth: 0,
  borderRadius: 2.5,
  backgroundColor: (theme: Theme) =>
    getReverseProxySurfaces(theme.palette.mode === 'dark').cardBg,
  border: (theme: Theme) =>
    `1px solid ${getReverseProxySurfaces(theme.palette.mode === 'dark').cardBorder}`,
}

export function formatEndpoint(host?: string | null, port?: number | null) {
  if (!host) return '—'
  return port
    ? `${host.includes(':') && !host.startsWith('[') ? `[${host}]` : host}:${port}`
    : host
}
