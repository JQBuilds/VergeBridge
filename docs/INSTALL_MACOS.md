# VergeBridge macOS 安装与使用说明

本文档说明如何在 macOS（Apple Silicon `M1/M2/M3/M4` 与 Intel `x64`）上安装、首次运行、配置并自动更新 **VergeBridge**。

---

## 1. 系统要求

- **macOS 11.0 (Big Sur)** 及以上版本
- 架构支持：
  - **Apple Silicon (`arm64` / `aarch64`)**：下载 `VergeBridge_<版本号>_aarch64.dmg`
  - **Intel (`x86_64` / `x64`)**：下载 `VergeBridge_<版本号>_x64.dmg`

> 不确定芯片架构？点击左上角 **苹果菜单 -> 关于本机**，或执行 `uname -m`（输出 `arm64` 为 Apple Silicon，`x86_64` 为 Intel）。

---

## 2. 从 GitHub Releases 安装（推荐）

1. 打开发布页：<https://github.com/JQBuilds/VergeBridge/releases/latest>
2. 根据本机架构下载对应的 `.dmg` 安装镜像。
3. （可选）校验文件 SHA-256：
   ```bash
   shasum -a 256 VergeBridge_*_*.dmg
   ```
4. 双击打开 `.dmg`，将 **VergeBridge.app** 拖入 **Applications（应用程序）** 文件夹。

---

## 3. 首次启动 Gatekeeper 放行说明

由于开源版本未使用付费 Apple Developer 证书进行公证（Notarization），macOS 首次打开时可能会提示“无法验证开发者”或“应用已损坏”。请任选以下一种方式放行：

### 方式一：终端一键移除隔离属性（推荐）
```bash
xattr -cr "/Applications/VergeBridge.app"
open "/Applications/VergeBridge.app"
```

### 方式二：系统设置手动允许
1. 尝试打开 VergeBridge 后，打开 **系统设置 -> 隐私与安全性**。
2. 在页面底部找到被拦截的 VergeBridge 提示，点击 **仍要打开（Open Anyway）** 并输入系统密码确认。

---

## 4. 数据与配置目录

VergeBridge 的反代引擎 (`spb-engine`) 与独立版 SSH Proxy Bridge 共享配置目录，切换无需重复录入服务器信息：

- **反代服务器配置与规则**：`~/Library/Application Support/SSHProxyBridge/`
  - `profiles.json`：服务器连接配置
  - `settings.json`：反代策略与参数
  - `routing.json`：国内镜像直连分流规则
  - `known_hosts`：SSH 主机密钥信任记录
- **SSH 密钥默认位置**：`~/.ssh/`（可在反代页面直接导入 `~/.ssh/config`）
- **代理核心配置（Clash / Mihomo）**：`~/Library/Application Support/io.github.jqbuilds.vergebridge/`

---

## 5. 使用内置反代功能

1. 启动 VergeBridge 后，在左侧导航栏点击 **反向代理（Reverse Proxy）**。
2. 点击 **导入配置** 从 `~/.ssh/config` 导入远程服务器（默认开启 **跟随 SSH Config** 模式，支持 `Include`、通配符与多 `IdentityFile`），或点击 **新建配置** 手动填写。
   - 重新选择 SSH 私钥后会自动校验并立即持久化保存，重启应用不再丢失；留空私钥路径即可自动使用 SSH Agent 或 `~/.ssh` 默认密钥。
   - **SSH Agent 与 Apple Keychain 兼容（`v1.2.3+`）**：对于已配置 `IdentitiesOnly yes` 的加密私钥，使用 `ssh-add --apple-use-keychain ~/.ssh/id_ed25519` 加载至系统 SSH Agent 后，VergeBridge 会按公钥精准匹配该身份并免口令完成连接与重连（不会尝试其他未授权密钥）；若系统重启后 Agent 尚未加载密钥，可按界面提示运行 `ssh-add` 后点击 **刷新 Agent**。
   - 修改本地 `~/.ssh/config` 后，可点击工具栏 **同步 SSH Config** 查看差异并一键同步，或在连接前自动同步。
3. 顶部三节点拓扑卡会实时显示：`远程服务器 -> 反向隧道 -> 本机代理` 状态与 1 秒级上传/下载速度。
4. 在左侧 **设置（Settings） -> 反向代理设置** 中可：
   - 一键同步当前 VergeBridge 的 **Mixed Port** 到反代配置
   - 配置国内镜像直连分流规则、固定代理入口、VS Code / Codex / Antigravity 自动同步
   - 打开 **镜像源管理**（支持探测、Diff 预览、一键应用与恢复）

---

## 6. 软件自动更新与覆盖升级

VergeBridge 内置 Tauri v2 签名自动更新器：
- 更新源：`https://github.com/JQBuilds/VergeBridge/releases/latest/download/latest.json`
- 在 **设置 -> Verge 设置** 中点击 **检查更新** 即可检测并下载经过签名验证的新版本（支持 `darwin-aarch64` 与 `darwin-x86_64`）。
- **平滑覆盖升级**：直接下载新版 `.dmg` 拖入 `/Applications` 覆盖安装，或使用应用内自动更新，均会完整保留已有服务器配置、SSH Host Key 记录、Clash/Mihomo 配置、镜像源配置、语言与主题；从 `v1.1.2` 及更早版本升级后，若原有配置的旧私钥路径已失效，新版会自动检测 `~/.ssh/config` 中的同名 Host 并在顶部提示「查看并同步 / 一键同步」，保留原有 Profile ID、代理端口与 IDE 设置的同时完成关联迁移；首次连接远程服务器并开启代理时，也会自动迁移旧版 `~/.bashrc` 代理同步块并更新远程脚本。
- 如遇反向代理异常或 Antigravity Hub 后台未继承代理，可在 **反向代理** 页面点击 **诊断** 查看引擎脱敏日志、运行端到端检测或导出脱敏诊断报告。

---

## 7. 从源码在 macOS 本地构建（开发者）

如需在 macOS 上自行从源码打包：

```bash
git clone https://github.com/JQBuilds/VergeBridge.git
cd VergeBridge

# 1. 准备 Python 3.12 环境并构建 spb-engine sidecar
python3 -m pip install -r spb-engine/requirements.txt "pyinstaller>=6,<7" pytest
pytest -q spb-engine/tests

# 2. 安装前端依赖、下载 Mihomo/Geo 数据并编译 sidecar
pnpm install
pnpm run prebuild
bash scripts/build-spb-engine.sh

# 3. 打包 .app 与 .dmg
pnpm tauri build --bundles app,dmg
```

构建产物位于 `target/release/bundle/dmg/`。
