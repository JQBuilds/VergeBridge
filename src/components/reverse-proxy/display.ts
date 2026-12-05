import type { Theme } from '@mui/material/styles'

export const reverseProxyMonoFont =
  "'Cascadia Mono', 'JetBrains Mono', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace"

export const reverseProxyCard = {
  p: 2,
  minWidth: 0,
  borderRadius: 2,
  backgroundColor: (theme: Theme) =>
    theme.palette.mode === 'dark' ? '#282a36' : '#ffffff',
}

export function formatEndpoint(host?: string | null, port?: number | null) {
  if (!host) return '—'
  return port
    ? `${host.includes(':') && !host.startsWith('[') ? `[${host}]` : host}:${port}`
    : host
}
