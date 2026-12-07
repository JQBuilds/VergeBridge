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
