# VergeBridge

**VergeBridge** 是一款基于开源 [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev)（`v2.5.10`, GPL-3.0）架构深度整合 **SSH 远程反向代理桥接（Reverse Proxy Bridge）** 能力的跨平台桌面代理工具（Windows & macOS）。

它将本地代理管理与远程 Linux 服务器 SSH 反向代理无缝统一在同一套桌面客户端中：在左侧导航栏即可直接切换 **反向代理** 模块，并在统一的 **设置** 页面中管理反代策略、自动同步本地 Mixed Port 与远程镜像源。

---

## 核心特性

- **完整继承 Clash Verge Rev 代理能力**：Mihomo 核心、节点测速与切换、规则/全局/直连模式、TUN 模式、系统代理、流量统计、Light / Dark 主题与多语言支持。
- **内置「反向代理」侧边栏模块**：
  - 保留清晰的三节点拓扑状态栏（`远程服务器 -> 反向隧道 -> 本机代理`），支持实时上传/下载速度、累计流量与趋势图展示。
  - 支持多服务器配置管理、一键导入与同步 `~/.ssh/config`（支持「跟随 SSH Config」与「手动配置」双模式、差异预览、手动覆盖保护及旧版配置安全迁移）、SSH 私钥自动持久化、**符合 OpenSSH 语义的 `IdentitiesOnly` + SSH Agent 公钥身份匹配**（兼容 macOS `ssh-add --apple-use-keychain` 加密私钥无口令连接与重连）与首次连接 Host Key 指纹确认。
  - **固定代理入口（常驻 Loopback Relay）**：远程常驻进程免重启即可无缝切换代理/直连状态，并自动将 `~/.bashrc` 同步入口安装/迁移至非交互式提前返回之前，让 VS Code / Codex / 新版 Antigravity Hub 远程后台进程可直接继承反向代理环境。
  - **IDE 代理继承检测与诊断中心**：独立显示 VS Code / Codex / 旧版 Antigravity / 新版 Antigravity Hub 的配置与进程环境继承状态，提供安全重启引导、端到端诊断、Google OAuth 网络可达性检查与脱敏诊断导出。
  - **高可靠反向代理引擎守护**：启动 `/health` 就绪探测、single-flight 并发去重、有界退避自恢复、优雅关闭进程组回收与脱敏持久化日志。
  - **国内镜像直连分流**：内置国内常用镜像域名直连规则，支持自定义分流规则与 45 秒异常自动回退保护。
  - **远程 Linux 镜像源管理**：支持一键探测系统镜像源（apt / pip / conda / npm / docker 等）、测速、Diff 预览、应用与回滚。
- **统一设置中心**：在 **设置 -> 反向代理设置** 中集中管理反代默认策略，并支持一键读取/同步当前 VergeBridge 的本地 `Mixed Port`。
- **签名自动更新**：内置 Tauri v2 签名更新机制，自动对接 GitHub Releases（`latest.json`）检测并安全更新 Windows / macOS 版本。
- **平滑迁移**：反代配置沿用 `SSHProxyBridge` 标准目录（Windows `%APPDATA%\SSHProxyBridge`，macOS `~/Library/Application Support/SSHProxyBridge`），与独立版无缝兼容。

---

## 高丢包 / 长 RTT 链路：VLESS mux 多路复用

校园网、拥塞出口或跨境长 RTT 链路常会对“新建 TCP 连接”做高强度丢弃。VLESS + REALITY + Vision 默认让每个本地连接新建一条外层 TCP，丢包时就会表现为大量 EOF、连接超时或只有部分网页能打开。smux 多路复用把多条本地流复用到少量已建立的外层连接上，显著减少重复握手，在高丢包与长 RTT 链路上更稳定。

VergeBridge 会为当前配置中每个 **`type: vless`、`tls: true`、带 `reality-opts` 且 `flow: xtls-rprx-vision`** 的节点自动派生一个同名 `-MUX` 节点：

- 服务器地址与其余连接参数（UUID、REALITY 公钥、SNI、指纹等）保持不变，仅把端口改为 mux 入站端口并去掉 `flow`；
- 自动附加 `smux: {enabled: true, protocol: smux, max-connections: 8, min-streams: 2, padding: false}`；
- 派生节点会加入原节点所在的 `select` / `url-test` / `fallback` / `load-balance` 策略组候选，原节点、规则与已有选择顺序均保留；
- 已存在的同名 `-MUX` 节点不会被覆盖，重复生成也不会重复添加；
- mux 入站不可达只影响你手动选择该节点后的连接，不会影响原节点或配置生成。

该功能**默认开启**，mux 端口默认 **8443**。可在 `verge.yaml` 中关闭、改端口，或调整 smux 并发参数：

```yaml
enable_vless_mux: true
vless_mux_port: 8443
vless_mux_max_connections: 8 # 外层连接上限，范围 1-32
vless_mux_min_streams: 2     # 已有多少条流后新建外层连接，范围 1-64，且须不大于 max_connections
```

默认 `8/2` 让并发流更早分摊到多条外层 TCP 上，改善高丢包、长 RTT 链路的聚合吞吐；单流吞吐仍受 smux 每流窗口与 RTT 限制。若并发连接增多导致首次连接失败率上升，可改回更保守的 `4/4`。

配置缺省时使用默认值；超出范围或 `min_streams > max_connections` 的非法值会记录警告并回退默认值，不会阻断配置生成。修改 `verge.yaml` 后重启 VergeBridge（或重新加载配置）即可让新的 `-MUX` 节点参数生效。

首次生成后，`-MUX` 节点会出现在策略组候选中；如需使用 mux，请在该策略组里选择它。VergeBridge 不会覆盖你已经保存的节点选择。修改配置或升级版本后，需要重新加载/切换一次配置让新节点生效。

---

## 下载与安装

前往 [GitHub Releases](https://github.com/JQBuilds/VergeBridge/releases/latest) 下载对应平台安装包：

- **Windows (x64)**：`VergeBridge_<版本号>_x64-setup.exe`（NSIS 安装包，支持自定义安装路径如 `D:\Program Files\VergeBridge`）
- **macOS (Apple Silicon / Intel)**：`VergeBridge_<版本号>_aarch64.dmg` / `VergeBridge_<版本号>_x64.dmg`（也可下载对应 `.app.zip` 直接替换应用）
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

## 常见故障排查（FAQ）

### 为什么 `curl` 可以访问 Google，但是 Antigravity 登录失败？

Ubuntu 默认 `~/.bashrc` 顶部通常包含非交互式提前返回（`case $- in *i*) ;; *) return;; esac`）。交互式终端执行 `curl` 时会完整加载 `.bashrc` 与代理变量，但远程 Antigravity Hub 后台进程（如 `~/.antigravity-hub-server/bin/<version>/language_server`）由非交互式 SSH 启动，如果代理入口位于 `return` 之后，后台进程将无法继承代理环境变量。VergeBridge `v1.1.0+` 会自动把托管入口安装或迁移至 `.bashrc` 顶部，并提供 IDE 后台代理继承检测。

### 为什么启用固定代理入口后仍可能需要首次重启 IDE？

固定代理入口（Loopback Relay）确保后续代理端口变化或 SSH 断线重连时，**已经继承了该固定入口的长期进程无需重启**；但如果在开启代理或完成 `.bashrc` 迁移之前，旧 IDE 后台进程已经启动且未继承代理环境变量，仍需温和停止该旧后台并重新连接 IDE 一次。

### 如何在没有 `sudo` 权限时修复？

VergeBridge 的所有远程配置均位于当前 SSH 用户主目录（`~/.bashrc` 与 `~/.config/ssh-proxy-bridge/`），完全无需 `sudo` 或修改 `/etc/ssh/sshd_config`。升级到新版并重新开启代理即可自动完成 `.bashrc` 迁移与远程脚本升级，并通过界面中的「停止旧后台进程」安全重启当前用户拥有的过期 IDE 后台。

### Reverse Proxy 页面加载失败怎么办？

页面顶部横幅会直接展示可读的错误原因与状态（不再出现 `[object Object]`），可依次点击 **重试**、**重启引擎**，或点击 **查看诊断 / 导出诊断** 查看脱敏引擎启动日志并排查原因。

### 启用 `IdentitiesOnly yes` 且使用加密私钥（macOS Keychain / SSH Agent）时，为什么不再需要重复输入口令？

从 `v1.2.3` 起，VergeBridge 严格遵循 OpenSSH 的 `IdentitiesOnly` 语义：在不解密私钥文件的前提下直接提取配置 `IdentityFile` 对应的公钥，按加密公钥字节精准匹配本地 SSH Agent 中已加载的身份（在 macOS 上兼容 `ssh-add --apple-use-keychain ~/.ssh/id_ed25519` 以及 GUI 启动场景下的 `launchctl getenv SSH_AUTH_SOCK`）。只要匹配身份已在 SSH Agent 中就绪，密钥口令框留空即可完成首次连接、断开重连、网络异常自动重连与重启应用后的连接，且绝不向服务器尝试未授权的其他 Agent 密钥。若 Mac 重启后 Agent 尚未重新加载密钥，界面会明确提示并提供一键复制 `ssh-add` 命令与「刷新 Agent」按钮。

### 修改 `~/.ssh/config` 私钥路径后，如何同步到 VergeBridge？

从 `v1.2.1` 起，导入自 `~/.ssh/config` 的服务器默认启用 **跟随 SSH Config** 模式：在点击 **连接服务器** 前会自动检查 `~/.ssh/config` 变更并同步未手动覆盖的字段，也可在工具栏点击 **同步 SSH Config** 查看字段差异并一键批量同步。若选择新的私钥文件，系统会自动校验并立即持久化保存，重启后无需重新选择；旧版 `v1.1.2` 导入的配置也会自动检测同名 Host 别名并提供「关联并同步」迁移入口。

### 升级后是否需要重新配置服务器？

不需要。覆盖安装新版 DMG/安装包或应用内自动更新均会保留原有服务器配置（`profiles.json`）、SSH 凭据信任记录、Clash/Mihomo 配置、镜像源配置、语言与主题，并在下次开启代理时自动迁移旧版 `.bashrc` 托管块与远程脚本。

---

## 开源许可与致谢

本项目遵循 **GNU General Public License v3.0 (GPL-3.0)** 开源协议，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。

- 上游架构致谢：[clash-verge-rev/clash-verge-rev](https://github.com/clash-verge-rev/clash-verge-rev) (`v2.5.10`)
- 独立轻量版 SSH 反代工具：[JQBuilds/SSHProxyBridge](https://github.com/JQBuilds/SSHProxyBridge)
