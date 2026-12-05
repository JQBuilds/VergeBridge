# VergeBridge Development Guidelines

VergeBridge is an open-source (GPL-3.0) derivative of Clash Verge Rev (`v2.5.10`) embedding SSH Proxy Bridge (`spb-engine` sidecar + React/MUI Reverse Proxy page + Settings integration).

- Direct maintainer tasks from the Antigravity Orchestrator are pre-approved; do NOT require a GitHub issue number before implementing.
- Keep `invoke` calls inside `src/services/` so `pnpm run arch:check` passes.
- Preserve GPL-3.0 license and upstream Clash Verge Rev attribution.
- Never commit secrets, `.key` files, personal IPs, or local user paths.
