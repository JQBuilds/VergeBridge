# VergeBridge

**VergeBridge** 是一款基于开源 [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev)（`v2.5.10`, GPL-3.0）架构深度整合 **SSH 远程反向代理桥接（Reverse Proxy Bridge）** 能力的跨平台桌面代理工具（Windows & macOS）。

它将本地代理管理与远程 Linux 服务器 SSH 反向代理无缝统一在同一套桌面客户端中：在左侧导航栏即可直接切换 **反向代理** 模块，并在统一的 **设置** 页面中管理反代策略、自动同步本地 Mixed Port 与远程镜像源。

---

## 核心特性

- **完整继承 Clash Verge Rev 代理能力**：Mihomo 核心、节点测速与切换、规则/全局/直连模式、TUN 模式、系统代理、流量统计、Light / Dark 主题与多语言支持。
- **内置「反向代理」侧边栏模块**：
  - 保留清晰的三节点拓扑状态栏（`远程服务器 -> 反向隧道 -> 本机代理`），支持实时上传/下载速度、累计流量与趋势图展示。
  - 支持多服务器配置管理、一键导入 `~/.ssh/config`、SSH 密钥/密码登录与首次连接 Host Key 指纹确认。
  - **固定代理入口（常驻 Loopback Relay）**：远程常驻进程免重启即可无缝切换代理/直连状态，并自动同步 VS Code / Codex / Antigravity 远程代理配置，避免远程登录回调 502 错误。
  - **国内镜像直连分流**：内置国内常用镜像域名直连规则，支持自定义分流规则与 45 秒异常自动回退保护。
  - **远程 Linux 镜像源管理**：支持一键探测系统镜像源（apt / pip / conda / npm / docker 等）、测速、Diff 预览、应用与回滚。
- **统一设置中心**：在 **设置 -> 反向代理设置** 中集中管理反代默认策略，并支持一键读取/同步当前 VergeBridge 的本地 `Mixed Port`。
- **签名自动更新**：内置 Tauri v2 签名更新机制，自动对接 GitHub Releases（`latest.json`）检测并安全更新 Windows / macOS 版本。
- **平滑迁移**：反代配置沿用 `SSHProxyBridge` 标准目录（Windows `%APPDATA%\SSHProxyBridge`，macOS `~/Library/Application Support/SSHProxyBridge`），与独立版无缝兼容。

---

## 下载与安装

前往 [GitHub Releases](https://github.com/JQBuilds/VergeBridge/releases/latest) 下载对应平台安装包：

- **Windows (x64)**：`VergeBridge_<版本号>_x64-setup.exe`（NSIS 安装包，支持自定义安装路径如 `D:\Program Files\VergeBridge`）
- **macOS (Apple Silicon / Intel)**：`VergeBridge_<版本号>_aarch64.dmg` / `VergeBridge_<版本号>_x64.dmg`
  - 详细安装与 Gatekeeper 放行步骤请阅读：[docs/INSTALL_MACOS.md](docs/INSTALL_MACOS.md)

---

## 技术架构

```text
VergeBridge (Tauri v2 Desktop App)
├── Frontend: React 19 + TypeScript + MUI v9 + i18next
│   ├── 左侧导航新增「反向代理」页面 (src/pages/reverse-proxy.tsx)
│   └── 设置页新增「反向代理设置」卡片 (src/components/setting/setting-reverse-proxy.tsx)
├── Rust Core (src-tauri)
│   ├── Mihomo 代理核心与系统代理 / TUN 管理
│   └── ReverseProxyManager (src-tauri/src/core/reverse_proxy.rs) 懒加载并守护 spb-engine
└── Headless Sidecar: spb-engine (PyInstaller 单文件, 零 Qt 依赖)
    └── 127.0.0.1 随机端口 + X-SPB-Token 鉴权 + Paramiko 反向隧道 / Relay / 镜像源管理
```

---

## 本地开发与构建

### 环境要求
- Node.js 24+ & pnpm 12+
- Rust Toolchain（stable）
- Python 3.12+（用于构建 `spb-engine` sidecar）

### 构建步骤

```bash
# 1. 安装前端依赖并准备 Mihomo / Geo 资源
pnpm install
pnpm run prebuild

# 2. 编译 spb-engine sidecar（Windows PowerShell / macOS Bash）
# Windows:
pwsh -File scripts/build-spb-engine.ps1
# macOS:
bash scripts/build-spb-engine.sh

# 3. 构建桌面安装包
pnpm run build
```

---

## 开源许可与致谢

本项目遵循 **GNU General Public License v3.0 (GPL-3.0)** 开源协议，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。

- 上游架构致谢：[clash-verge-rev/clash-verge-rev](https://github.com/clash-verge-rev/clash-verge-rev) (`v2.5.10`)
- 独立轻量版 SSH 反代工具：[JQBuilds/SSHProxyBridge](https://github.com/JQBuilds/SSHProxyBridge)
