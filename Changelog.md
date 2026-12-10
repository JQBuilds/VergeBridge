<!-- Release-notes skeleton. Entries accumulate in ./Changelog.md as PRs land;
     before publishing a release, distill them:
     - user-visible changes only — no dev tooling, CI fixes, or refactors whose
       effect is already covered by another entry
     - describe outcomes, not internals: no internal module names, IPC or
       protocol details, or implementation mechanics — write what the user
       observes, not how the code achieves it
     - one line per theme: merge entries that share a root cause
     - each entry fits a single readable line (about 60 CJK characters); if it
       overflows, it is packing multiple themes or detail that belongs in the
       linked issue/PR — split it or drop the detail
     - line grammar: open with a verb (修复/新增/优化), with the platform
       first (Windows/macOS/Linux) when the change is platform-specific;
       merge sub-symptoms as 主题：症状、症状; full-width punctuation,
       「」 for UI labels, backticks for config keys and commands
     - platform entries sit under their platform heading (bold, emoji
       prefixed, ordered Windows/macOS/Linux, combined for pairs like
       macOS/Linux) at the end of their section;
       scripts-workflow/group_platforms.sh regroups, --check verifies
     HTML comments are stripped by the update dialog's sanitizer and hidden on
     GitHub, so they never reach users. -->
## v1.2.5

<details>
<summary><strong> ✨ 新增功能 </strong></summary>

- 新增 `vless_mux_max_connections`（默认 8，范围 1-32）与 `vless_mux_min_streams`（默认 2，范围 1-64）配置项，可调整 `-MUX` 节点的并发承载连接数
- 优化 VLESS mux 默认参数为 8/2：并发流更早分摊到多条外层 TCP，改善高丢包、长 RTT 链路的聚合吞吐；非法值自动回退默认并记录警告

</details>

## v1.2.4

<details>
<summary><strong> ✨ 新增功能 </strong></summary>

- 新增 VLESS + REALITY + Vision 节点的 smux 多路复用自动派生：自动生成带 `-MUX` 后缀的候选节点，减少高丢包、长 RTT 链路上的重复 TCP 握手与 EOF
- 新增 `enable_vless_mux` 与 `vless_mux_port` 配置项，默认开启、默认端口 8443，可随时关闭并恢复原节点行为
- 新增策略组中的 `-MUX` 候选：原节点、规则与已保存的节点选择保持不变

</details>

## v1.2.3

<details>
<summary><strong> 🐞 修复问题 </strong></summary>

- 修复启用 `IdentitiesOnly yes` 且使用加密私钥时错误禁用 SSH Agent，导致已在 Agent 中解锁的私钥仍报 `Private key file is encrypted` 且每次重连需重复输入口令的问题
- 修复启用 `IdentitiesOnly yes` 但配置密钥路径为空或失效时意外放宽限制、扫描其他 Agent 或默认私钥的问题
- 修复不同认证失败原因被笼统提示为私钥加密的问题，改为精确区分口令错误、服务器拒绝公钥、Agent 不可用、Agent 无匹配身份与 Host Key 验证失败
- **🍎 macOS** 修复通过 Finder / Dock / LaunchServices 启动时子进程可能未继承 `SSH_AUTH_SOCK` 的问题，增加仅限当前用户的安全 `launchctl getenv SSH_AUTH_SOCK` 回退探测

</details>

<details>
<summary><strong> ✨ 新增功能 </strong></summary>

- 新增符合 OpenSSH 语义的 SSH Agent 公钥身份精确匹配机制：免解密提取 OpenSSH 加密私钥内置公钥（以及传统加密 PEM 的 `.pub` 回退），仅向服务器提供与配置 `IdentityFile` 匹配的 Agent 密钥，绝不尝试未授权身份
- 新增「反向代理」服务器连接区的 SSH Agent 与认证状态指示条（展示匹配身份已加载、口令可选提示、一键复制 `ssh-add` 加载命令与「刷新 Agent」按钮），并在诊断中心新增 SSH Agent 检测项

</details>

## v1.2.1

<details>
<summary><strong> 🐞 修复问题 </strong></summary>

- 修复在「反向代理」页面重新选择 SSH 私钥或点击「连接服务器」后未自动持久化保存，导致退出重启后恢复为旧私钥路径的问题
- 修复重复导入已更新的 `~/.ssh/config` 时仅静默跳过重复项、无法更新已有服务器私钥与端口配置的问题
- 修复重启 VergeBridge 后未记住上次选中的服务器配置的问题
- **🍎 macOS** 修复解析含 `IdentityFile` 的 `~/.ssh/config` 时因 Paramiko 触发阻塞式 `socket.getfqdn()` 反向 DNS 查询导致接口超时或卡顿的问题

</details>

<details>
<summary><strong> ✨ 新增功能 </strong></summary>

- 新增「跟随 SSH Config」与「手动配置」双模式及「同步 SSH Config」管理面板：支持安全解析 `Include`、通配符、`IdentitiesOnly` 与多 `IdentityFile`，展示字段差异、保护手动覆盖项，并支持单条与批量一键同步
- 新增旧版配置安全迁移引导：升级自 `v1.1.2` 及更早版本的服务器配置自动检测 `~/.ssh/config` 同名 Host 与失效私钥，一键「关联并同步」即可修复并完整保留代理端口、分流与 IDE 设置
- 新增私钥失效即时告警与快捷修复操作（重新选择密钥、同步该配置、刷新 SSH Config、使用 SSH Agent）以及未保存新建配置的「保存并连接」入口

</details>

<details>
<summary><strong> 🚀 优化改进 </strong></summary>

- 优化私钥文件选择器默认目录与严格校验（拒绝 `.pub` 公钥、缺失文件或非法格式且不覆盖既有有效密钥），支持留空私钥路径以启用 SSH Agent
- 优化配置文件写入可靠性：服务端局部更新与原子落盘（临时文件 + `fsync` + 原子替换）避免并发写入损坏

</details>

## v1.1.2

<details>
<summary><strong> 🐞 修复问题 </strong></summary>

- 修复非交互式 SSH 会话无法继承反向代理环境的问题：将 `~/.bashrc` 托管同步块安装于非交互式提前返回之前，并为旧版用户自动安全迁移
- 修复「反向代理」及「设置」页面在引擎报错时显示 `[object Object]` 的问题，改为展示可读的结构化错误原因与脱敏详情
- 修复远程 IDE 代理配置跳过未安装编辑器时仍输出统一成功日志的问题，并兼容新版 Antigravity Hub（`~/.antigravity-hub-server/`）
- 修复 Python 反向代理引擎关闭时可能无界等待活动任务或未及时回收进程的问题，改为有界优雅关闭与进程组回收

</details>

<details>
<summary><strong> ✨ 新增功能 </strong></summary>

- 新增「IDE 集成与代理继承状态」面板，独立展示 VS Code / Codex / 旧版 Antigravity / 新版 Antigravity Hub 的配置与进程环境继承状态，并提供经用户确认的安全重启旧后台入口
- 新增「反向代理诊断中心」与「导出诊断」，支持按需检测本机混合端口、SSH 隧道、固定入口、非交互式 Shell、IDE 后台、国内镜像分流及 Google OAuth 网络可达性，并持久化记录脱敏引擎日志
- 新增「反向代理」引擎状态恢复控制（重试、重启引擎、缓存离线状态标识与异常重启会话中断提示）

</details>

<details>
<summary><strong> 🚀 优化改进 </strong></summary>

- 优化反向代理引擎启动与通信可靠性：增加 `/health` 就绪探测、single-flight 并发去重、只读请求有界退避自恢复及远程脚本版本自动升级

</details>

## v2.5.10

<details>
<summary><strong> 🐞 修复问题 </strong></summary>

- 修复全局模式缺少 `GLOBAL` 策略组，无法单独选择全局出口
- 修复服务模式下，SSH 节点的 `private-key` 使用私钥文件时内核无法启动
- 修复服务模式下，内核更新的 GEO 数据库不会同步回应用目录，导致使用新分类的规则无法通过校验
- 修复订阅的 DNS 配置变化后，「DNS 覆写」实际已关闭但开关仍显示开启且没有提示

**🖥️ Windows**

- Windows：修复安装程序重新安装或覆盖时未提示退出运行中应用，导致卸载报错或覆盖失败

</details>

<details>
<summary><strong> ✨ 新增功能 </strong></summary>


</details>

<details>
<summary><strong> 🚀 优化改进 </strong></summary>


</details>
