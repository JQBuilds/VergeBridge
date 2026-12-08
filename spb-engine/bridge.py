"""SSH reverse proxy transport and per-user Bash integration."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import posixpath
import shlex
import socket
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Callable

import paramiko

from ide_integration import (
    build_remote_ide_inspect_command,
    build_remote_ide_restart_command,
    merge_ide_config_status,
    parse_json_output,
)
from routing import DEFAULT_DIRECT_DOMAINS, normalize_domains
from shell_rc import END, START, inspect_bashrc, plan_bashrc_removal, plan_bashrc_update
from ssh_auth import VergeAuthStrategy, collect_profile_key_paths, open_ssh_agent
from ssh_config_sync import (
    SSH_MANAGED_FIELDS,
    diff_profile_vs_entry,
    inspect_key_path,
    parse_ssh_config,
)
from vscode_proxy import RemoteVSCodeProxy

def _default_app_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SSHProxyBridge"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", str(Path.home() / ".config"))) / "SSHProxyBridge"
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "SSHProxyBridge"


APP_DIR = _default_app_dir()
ASSET_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
SYNC_COMMAND = 'source "$HOME/.config/ssh-proxy-bridge/proxy.sh"'
HEARTBEAT_INTERVAL = 10
HEARTBEAT_TIMEOUT = 6
HEARTBEAT_RETRY = 2
RECONNECT_DELAYS = (1, 2, 4, 8, 15)
FORWARD_TIMEOUT = 12


def tuned_transport(sock, **kwargs):
    """Use hardware-backed AEAD when available; keep legacy server fallbacks."""
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    transport = paramiko.Transport(sock, default_window_size=8 * 1024 * 1024, **kwargs)
    options = transport.get_security_options()
    preferred = ("aes128-gcm@openssh.com", "aes256-gcm@openssh.com")
    options.ciphers = tuple(c for c in preferred if c in options.ciphers) + tuple(
        c for c in options.ciphers if c not in preferred)
    return transport


@dataclass
class Profile:
    id: str = ""
    name: str = "我的服务器"
    host: str = ""
    port: int = 22
    username: str = ""
    auth: str = "密码登录"
    key_path: str = ""
    proxy_host: str = "127.0.0.1"
    proxy_port: int = 7890
    remote_port: int = 17890
    vscode_proxy: bool = False
    smart_routing: bool = True
    stable_relay: bool = True
    direct_domains: str = DEFAULT_DIRECT_DOMAINS
    config_source: str = "manual"
    ssh_config_path: str = ""
    ssh_host_alias: str = ""
    identity_files: list[str] = field(default_factory=list)
    identities_only: bool = False
    manual_overrides: list[str] = field(default_factory=list)
    last_synced_at: int | None = None

    @property
    def routing_domains(self):
        return normalize_domains(self.direct_domains) if self.smart_routing else ""

    def validate(self, *, allow_missing_key: bool = False):
        for name in ("name", "host", "username", "proxy_host"):
            value = getattr(self, name).strip()
            if not value or any(ord(c) < 32 for c in value):
                raise ValueError({"name": "请填写配置名称", "host": "请填写服务器地址",
                                  "username": "请填写 SSH 用户名", "proxy_host": "请填写本机代理地址"}[name])
            setattr(self, name, value)
        for name in ("port", "proxy_port", "remote_port"):
            value = int(getattr(self, name))
            if not (1 <= value <= 65535):
                raise ValueError("端口必须在 1–65535 之间")
            setattr(self, name, value)
        if self.remote_port < 1024:
            raise ValueError("服务器代理端口请选择 1024–65535，避免要求管理员权限")
        if self.auth not in ("密码登录", "SSH 密钥 / Agent"):
            raise ValueError("请选择有效的登录方式")
        if type(self.vscode_proxy) is not bool:
            raise ValueError("VS Code / Codex 选项必须是开关值")
        if type(self.smart_routing) is not bool:
            raise ValueError("国内镜像直连选项必须是开关值")
        if type(self.stable_relay) is not bool:
            raise ValueError("固定代理入口选项必须是开关值")
        if self.config_source not in ("manual", "ssh_config"):
            raise ValueError("配置来源必须是 manual 或 ssh_config")
        if not isinstance(self.ssh_config_path, str):
            raise ValueError("SSH Config 路径必须是字符串")
        if not isinstance(self.ssh_host_alias, str):
            raise ValueError("SSH Host 别名必须是字符串")
        self.ssh_config_path = self.ssh_config_path.strip()
        self.ssh_host_alias = self.ssh_host_alias.strip()
        if self.identity_files is None:
            self.identity_files = []
        if not isinstance(self.identity_files, list) or not all(isinstance(item, str) for item in self.identity_files):
            raise ValueError("identity_files 必须是字符串列表")
        self.identity_files = [item.strip() for item in self.identity_files if item.strip()]
        if type(self.identities_only) is not bool:
            raise ValueError("identities_only 必须是开关值")
        if self.manual_overrides is None:
            self.manual_overrides = []
        if not isinstance(self.manual_overrides, list) or not all(isinstance(item, str) for item in self.manual_overrides):
            raise ValueError("manual_overrides 必须是字符串列表")
        self.manual_overrides = sorted({item for item in self.manual_overrides if item in SSH_MANAGED_FIELDS})
        if self.last_synced_at is not None and (type(self.last_synced_at) is not int or self.last_synced_at < 0):
            raise ValueError("last_synced_at 必须是有效时间戳")
        self.key_path = self.key_path.strip()
        self.direct_domains = normalize_domains(self.direct_domains)
        if self.auth != "密码登录" and self.key_path and not allow_missing_key:
            key_info = inspect_key_path(self.key_path)
            if key_info["status"] != "valid":
                raise ValueError(key_info["reason"] or "找不到选中的 SSH 私钥文件")
        if not self.id:
            self.id = uuid.uuid4().hex
        return self


class ProfileStore:
    def __init__(self, directory: Path = APP_DIR):
        self.directory = directory
        self.path = directory / "profiles.json"

    def load(self) -> list[Profile]:
        if not self.path.exists():
            return []
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError("配置文件格式错误")
        allowed = {f.name for f in fields(Profile)}
        profiles: list[Profile] = []
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("配置文件条目格式错误")
            filtered = {k: v for k, v in item.items() if k in allowed}
            # Defensive defaults for legacy profiles or null fields.
            if filtered.get("config_source") not in ("manual", "ssh_config"):
                filtered["config_source"] = "manual"
            if filtered.get("identity_files") is None:
                filtered["identity_files"] = []
            if filtered.get("manual_overrides") is None:
                filtered["manual_overrides"] = []
            profiles.append(Profile(**filtered))
        return profiles

    def save(self, profiles: list[Profile]):
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([asdict(p) for p in profiles], ensure_ascii=False, indent=2)
        temporary = self.directory / f".profiles.{uuid.uuid4().hex}.tmp"
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
        finally:
            try:
                if temporary.exists():
                    temporary.unlink()
            except OSError:
                pass


def unique_imports(existing: list[Profile], incoming: list[Profile]) -> tuple[list[Profile], list[Profile]]:
    """Skip endpoints already saved or encountered in this import; keep user settings."""
    def endpoint(profile):
        return (profile.host.strip().casefold(), int(profile.port), profile.username.strip())

    seen = {endpoint(profile) for profile in existing}
    added, duplicates = [], []
    for profile in incoming:
        key = endpoint(profile)
        if key in seen:
            duplicates.append(profile)
        else:
            seen.add(key)
            added.append(profile)
    return added, duplicates


def import_ssh_config_detailed(path: Path) -> tuple[list[Profile], list[str], list[str], dict]:
    """Parse SSH Config with Include/wildcard/multi-IdentityFile support and source metadata."""
    parsed = parse_ssh_config(path)
    if parsed.error:
        raise ValueError(parsed.error)
    now_ms = int(time.time() * 1000)
    result: list[Profile] = []
    for alias, entry in parsed.hosts.items():
        result.append(
            Profile(
                id=uuid.uuid4().hex,
                name=alias,
                host=entry.host,
                port=entry.port,
                username=entry.username,
                auth="SSH 密钥 / Agent",
                key_path=entry.effective_key_path,
                config_source="ssh_config",
                ssh_config_path=parsed.path,
                ssh_host_alias=alias,
                identity_files=list(entry.identity_files),
                identities_only=entry.identities_only,
                manual_overrides=[],
                last_synced_at=now_ms,
            )
        )
    skipped = sorted(parsed.skipped.keys())
    return result, skipped, list(parsed.warnings), parsed.hosts


def classify_imports(
    existing: list[Profile],
    incoming: list[Profile],
    host_entries: dict,
) -> tuple[list[Profile], list[Profile], list[dict]]:
    """Classify imported SSH Config profiles into added, duplicates, and updatable existing profiles."""
    def endpoint(profile):
        return (profile.host.strip().casefold(), int(profile.port), profile.username.strip())

    by_alias = {
        p.ssh_host_alias: p for p in existing if p.config_source == "ssh_config" and p.ssh_host_alias
    }
    by_name = {p.name: p for p in existing}
    seen_endpoints = {endpoint(p) for p in existing}

    added: list[Profile] = []
    duplicates: list[Profile] = []
    updatable: list[dict] = []

    for profile in incoming:
        alias = profile.ssh_host_alias or profile.name
        matched = by_alias.get(alias) or by_name.get(alias)
        if matched is not None:
            duplicates.append(profile)
            entry = host_entries.get(alias)
            if entry is not None:
                changes = diff_profile_vs_entry(matched, entry)
                if changes or matched.config_source != "ssh_config":
                    updatable.append({
                        "profileId": matched.id,
                        "name": matched.name,
                        "alias": alias,
                        "configSource": matched.config_source,
                        "sshConfigPath": profile.ssh_config_path,
                        "changes": changes,
                    })
            continue

        key = endpoint(profile)
        if key in seen_endpoints:
            duplicates.append(profile)
        else:
            seen_endpoints.add(key)
            added.append(profile)

    return added, duplicates, updatable


def import_ssh_config(path: Path) -> tuple[list[Profile], list[str]]:
    result, skipped, _, _ = import_ssh_config_detailed(path)
    return result, skipped


class ConfirmHostKey(paramiko.MissingHostKeyPolicy):
    def __init__(self, confirm: Callable[[str, str, str], bool]):
        self.confirm = confirm

    def missing_host_key(self, client, hostname, key):
        fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
        if not self.confirm(hostname, key.get_name(), fingerprint):
            raise paramiko.SSHException("已取消首次连接的服务器指纹确认")
        client.get_host_keys().add(hostname, key.get_name(), key)
        client.save_host_keys(client._host_keys_filename)


class Bridge:
    def __init__(self, emit: Callable[[str, str], None], confirm_host: Callable,
                 directory: Path = APP_DIR):
        self.emit, self.confirm_host, self.directory = emit, confirm_host, directory
        self.client: paramiko.SSHClient | None = None
        self.profile: Profile | None = None
        self.remote_base = ""
        self.enabled = False
        self.token = uuid.uuid4().hex
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.monitor: threading.Thread | None = None
        self.forwarding = False
        self.tunnel_port = 0
        self.relay_active = False
        self.streams: set = set()
        self.stream_lock = threading.Lock()
        self.active_relays = 0
        self.bytes_up = self.bytes_down = 0
        self.started = 0.0
        # Session-only credentials support reconnect; never written to profiles.
        self._secret = ""
        self.reconnecting = False
        self.ide_config_results: dict[str, dict] = {}
        self.last_bashrc_status: str | None = None
        self.remote_login_shell: str = ""

    @property
    def connected(self):
        t = self.client.get_transport() if self.client else None
        return bool(t and t.is_active() and t.is_authenticated())

    def command(self, script: str, timeout: float = 15) -> str:
        if not self.connected:
            raise RuntimeError("SSH 连接已断开，请重新连接")
        transport = self.client.get_transport()
        deadline = time.monotonic() + timeout
        channel = transport.open_session(timeout=timeout)
        channel.settimeout(timeout)
        # Paramiko's exec request waits on an Event and ignores settimeout().
        # Closing the channel also bounds that phase, not only output reads.
        expired = threading.Event()
        def expire():
            expired.set()
            try:
                channel.close()
            except (OSError, EOFError):
                pass
        timer = threading.Timer(max(.001, deadline - time.monotonic()), expire)
        timer.daemon = True
        timer.start()
        try:
            channel.exec_command("sh -c " + shlex.quote(script))
            out, err = bytearray(), bytearray()
            while True:
                if channel.recv_ready():
                    out.extend(channel.recv(65536))
                if channel.recv_stderr_ready():
                    err.extend(channel.recv_stderr(65536))
                if len(out) + len(err) > 2_000_000:
                    raise RuntimeError("服务器响应过大，操作已停止")
                if expired.is_set() or time.monotonic() >= deadline:
                    raise TimeoutError("服务器操作超时")
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break
                time.sleep(0.015)
            status = channel.recv_exit_status()
            if status != 0:
                detail = err.decode("utf-8", "replace").strip() or out.decode("utf-8", "replace").strip()
                raise RuntimeError(detail or f"服务器命令失败 ({status})")
            return out.decode("utf-8", "replace").strip()
        except Exception as exc:
            if expired.is_set():
                raise TimeoutError("服务器操作超时") from exc
            raise
        finally:
            timer.cancel()
            try:
                channel.close()
            except (OSError, EOFError):
                pass

    def connect(self, profile: Profile, secret: str):
        with self.lock:
            if self.client:
                self._disconnect()
            self.profile = profile.validate()
            self.stop = threading.Event()
            self._secret = secret
            try:
                self._open_connection()
            except Exception:
                self._secret = ""
                raise
            self.monitor = threading.Thread(target=self._monitor, daemon=True)
            self.monitor.start()
            self.emit("state", "connected")
            self.emit("log", "SSH 已连接；已启用连接保活与断线自动重连。")

    def _open_connection(self):
        profile, secret = self.profile, self._secret
        self.directory.mkdir(parents=True, exist_ok=True)
        known_hosts = self.directory / "known_hosts"
        known_hosts.touch(exist_ok=True)
        client = paramiko.SSHClient()
        self.client = client
        system_hosts = Path.home() / ".ssh" / "known_hosts"
        if system_hosts.is_file():
            client.load_system_host_keys(str(system_hosts))
        client.load_host_keys(str(known_hosts))
        client.set_missing_host_key_policy(paramiko.RejectPolicy() if self.reconnecting
                                           else ConfirmHostKey(self.confirm_host))
        configured_key_paths = collect_profile_key_paths(profile) if profile.auth == "SSH 密钥 / Agent" else []
        self.emit("log", f"正在连接 {profile.username}@{profile.host}:{profile.port}…")
        agent_session = open_ssh_agent() if profile.auth == "SSH 密钥 / Agent" else None
        try:
            if agent_session is None:
                from ssh_auth import AgentSession
                agent_session = AgentSession(available=False, source="unused", keys=[])
            strategy = VergeAuthStrategy(
                username=profile.username,
                auth_mode=profile.auth,
                secret=secret,
                configured_key_paths=configured_key_paths,
                identities_only=bool(profile.identities_only),
                agent_session=agent_session,
                log_cb=lambda msg: self.emit("log", msg),
            )
            client.connect(
                hostname=profile.host,
                port=profile.port,
                username=profile.username,
                auth_strategy=strategy,
                timeout=12,
                banner_timeout=12,
                auth_timeout=20,
                channel_timeout=15,
                transport_factory=tuned_transport,
            )
            if self.stop.is_set():
                raise RuntimeError("连接已取消")
            if strategy.used_method == "agent_matched":
                self.emit("log", "已通过 SSH Agent 匹配身份完成认证（无需私钥口令）。")
            elif strategy.used_method == "agent_unmatched":
                self.emit("log", "已通过 SSH Agent 完成认证。")
            client.get_transport().set_keepalive(10)
            self.command('[ "$(uname -s)" = Linux ] || { echo "This tool requires Linux" >&2; exit 1; }; command -v bash >/dev/null')
            # Resolve home without assuming /home/<username>.
            with client.open_sftp() as sftp:
                self.remote_base = posixpath.join(sftp.normalize("."), ".config", "ssh-proxy-bridge")
            transport = client.get_transport()
            self.emit("log", f"SSH 加密：{transport.local_cipher}；TCP 低延迟转发已启用。")
        except Exception:
            client.close()
            self.client = None
            raise
        finally:
            if agent_session is not None:
                agent_session.close()

    def _read_sftp_bounded(self, sftp, path: str, limit: int = 2_000_000) -> tuple[bytes, int | None]:
        try:
            st = sftp.stat(path)
            mode = (st.st_mode & 0o777) if st.st_mode is not None else None
            with sftp.file(path, "r") as stream:
                data = stream.read(limit + 1)
        except FileNotFoundError:
            return b"", None
        if len(data) > limit:
            raise RuntimeError(f"{posixpath.basename(path)} 超过 2MB，未修改；请手动检查后重试")
        return data, mode

    def _atomic_write_bashrc(self, sftp, bashrc: str, original: bytes, updated: bytes, mode: int | None):
        temporary = f"{bashrc}.{self.token}.tmp"
        target_mode = mode if mode is not None else 0o644
        try:
            with sftp.file(temporary, "w") as stream:
                stream.write(updated)
            sftp.chmod(temporary, target_mode)
            current, _ = self._read_sftp_bounded(sftp, bashrc)
            if current != original:
                raise RuntimeError(".bashrc 在修改期间发生并发变更，已中止写入以保护最新内容，请重试。")
            sftp.posix_rename(temporary, bashrc)
        finally:
            try:
                sftp.remove(temporary)
            except FileNotFoundError:
                pass

    def _install(self):
        # Files live in this SSH user's home; no sudo or system configuration.
        self.command('umask 077; mkdir -p "$HOME/.config/ssh-proxy-bridge"; chmod 700 "$HOME/.config/ssh-proxy-bridge"')
        try:
            self.remote_login_shell = self.command('printf "%s" "${SHELL:-}"', timeout=5).strip()
        except Exception:
            self.remote_login_shell = ""
        with self.client.open_sftp() as sftp:
            for local, remote in (
                ("remote_hook.sh", "proxy.sh"),
                ("remote_control.sh", "control.sh"),
                ("remote_relay.py", "relay.py"),
            ):
                content = (ASSET_DIR / local).read_text(encoding="utf-8").replace("\r\n", "\n")
                destination = posixpath.join(self.remote_base, remote)
                temporary = destination + "." + self.token
                try:
                    with sftp.file(temporary, "w") as stream:
                        stream.write(content.encode("utf-8"))
                    sftp.chmod(temporary, 0o600)
                    sftp.posix_rename(temporary, destination)
                finally:
                    try:
                        sftp.remove(temporary)
                    except FileNotFoundError:
                        pass
            home = posixpath.dirname(posixpath.dirname(self.remote_base))
            bashrc = posixpath.join(home, ".bashrc")
            original, mode = self._read_sftp_bounded(sftp, bashrc)
            text = original.decode("utf-8", "replace")
            plan = plan_bashrc_update(text)
            self.last_bashrc_status = plan.status
            if plan.changed:
                backup = bashrc + ".ssh-proxy-bridge.backup"
                try:
                    sftp.stat(backup)
                    has_initial_backup = True
                except FileNotFoundError:
                    has_initial_backup = False
                if not has_initial_backup:
                    with sftp.file(backup, "w") as stream:
                        stream.write(original)
                    sftp.chmod(backup, 0o600)
                elif plan.status in ("migrated", "migrated_duplicates"):
                    pre_migrate = bashrc + ".ssh-proxy-bridge.pre-migrate.backup"
                    with sftp.file(pre_migrate, "w") as stream:
                        stream.write(original)
                    sftp.chmod(pre_migrate, 0o600)
                self._atomic_write_bashrc(sftp, bashrc, original, plan.content.encode("utf-8"), mode)
                if plan.status == "installed":
                    self.emit("log", "已在 .bashrc 顶部添加 Bash 同步入口（支持非交互式 SSH），并备份原 .bashrc。")
                elif plan.status == "migrated":
                    self.emit("log", "已自动将旧版 .bashrc 代理同步入口迁移至非交互式返回之前，新 SSH 会话和 IDE 后台可直接继承代理。")
                elif plan.status == "migrated_duplicates":
                    self.emit("log", "已自动清理重复的 .bashrc 托管块并迁移至文件顶部。")
            if self.remote_login_shell and posixpath.basename(self.remote_login_shell) != "bash":
                self.emit(
                    "log",
                    f"检测到远程默认 Shell 为 {self.remote_login_shell}（非 Bash）：自动注入仅适用于 ~/.bashrc，请按需在对应 Shell 中加载 ~/.config/ssh-proxy-bridge/proxy.sh。",
                )

    def _control(self, operation: str, token: str | None = None):
        args = [operation, token or self.token, str(self.profile.remote_port), self.profile.routing_domains]
        if self.relay_active and self.tunnel_port:
            args.append(str(self.tunnel_port))
        return self.command(
            'sh "$HOME/.config/ssh-proxy-bridge/control.sh" ' + " ".join(shlex.quote(x) for x in args),
            timeout=HEARTBEAT_TIMEOUT if operation == "refresh" else 15,
        )

    def _editor_managers(self, sftp, home: str):
        return (
            ("vscode", RemoteVSCodeProxy(sftp, home, self.remote_base, self.token)),
            (
                "antigravity_legacy",
                RemoteVSCodeProxy(
                    sftp,
                    home,
                    self.remote_base,
                    self.token,
                    server_dir=".antigravity-server",
                    journal_name="antigravity-proxy.json",
                    require_server_dir=True,
                ),
            ),
        )

    def _configure_vscode(self):
        results: dict[str, dict] = {}
        configured: list[str] = []
        skipped: list[str] = []
        with self.client.open_sftp() as sftp:
            home = posixpath.dirname(posixpath.dirname(self.remote_base))
            for target_id, manager in self._editor_managers(sftp, home):
                try:
                    status = manager.apply(self.profile.remote_port, self.profile.routing_domains)
                    results[target_id] = {"status": status, "error": None}
                    if status == "configured":
                        configured.append(target_id)
                    else:
                        skipped.append(target_id)
                except Exception as exc:
                    results[target_id] = {"status": "failed", "error": str(exc)}
                    self.ide_config_results = results
                    raise
        self.ide_config_results = results
        summary_parts = []
        if configured:
            summary_parts.append("已写入配置：" + ", ".join(configured))
        if skipped:
            summary_parts.append("未检测到目录已跳过：" + ", ".join(skipped))
        summary_parts.append("Antigravity Hub / Codex 通过非交互式 Bash 环境变量继承代理")
        self.emit("log", "远程 IDE 代理同步完成（" + "；".join(summary_parts) + "）。如旧后台进程未继承代理，请在诊断中重启对应后台。")

    def _restore_vscode(self, force=False):
        if not self.remote_base:
            return
        restored = False
        with self.client.open_sftp() as sftp:
            home = posixpath.dirname(posixpath.dirname(self.remote_base))
            for _, manager in self._editor_managers(sftp, home):
                if manager.restore(force=force):
                    restored = True
        if restored:
            self.emit("log", "已恢复远程编辑器原代理设置，保留期间手动修改的配置。")

    def inspect_shell_status(self) -> dict:
        if not self.connected or not self.remote_base:
            return {
                "connected": False,
                "loginShell": "",
                "isBash": None,
                "bashrc": None,
                "nonInteractiveProxy": None,
                "nonInteractiveNoProxy": None,
                "nonInteractiveOk": False,
            }
        home = posixpath.dirname(posixpath.dirname(self.remote_base))
        bashrc = posixpath.join(home, ".bashrc")
        with self.client.open_sftp() as sftp:
            original, _ = self._read_sftp_bounded(sftp, bashrc)
        bashrc_info = inspect_bashrc(original.decode("utf-8", "replace"))
        login_shell = self.remote_login_shell
        if not login_shell:
            try:
                login_shell = self.command('printf "%s" "${SHELL:-}"', timeout=5).strip()
                self.remote_login_shell = login_shell
            except Exception:
                login_shell = ""
        is_bash = (posixpath.basename(login_shell) == "bash") if login_shell else True
        # Simulate real non-interactive SSH Bash execution sourcing ~/.bashrc.
        probe_script = (
            'bash -c \'[ -r "$HOME/.bashrc" ] && . "$HOME/.bashrc"; '
            'printf "%s\\n%s\\n%s\\n" "${http_proxy-}" "${https_proxy-}" "${no_proxy-}"\''
        )
        non_http = non_https = non_no_proxy = ""
        try:
            lines = self.command(probe_script, timeout=8).splitlines()
            non_http = lines[0] if len(lines) > 0 else ""
            non_https = lines[1] if len(lines) > 1 else ""
            non_no_proxy = lines[2] if len(lines) > 2 else ""
        except Exception:
            pass
        expected = f"http://127.0.0.1:{self.profile.remote_port}" if (self.enabled and self.profile) else None
        non_ok = bool(expected and non_http == expected and non_https == expected)
        return {
            "connected": True,
            "loginShell": login_shell,
            "isBash": is_bash,
            "bashrc": bashrc_info,
            "expectedProxy": expected,
            "nonInteractiveHttpProxy": non_http or None,
            "nonInteractiveHttpsProxy": non_https or None,
            "nonInteractiveNoProxy": non_no_proxy or None,
            "nonInteractiveOk": non_ok,
        }

    def inspect_ide_status(self) -> dict:
        if not self.connected:
            raise RuntimeError("请先连接服务器")
        expected_port = self.profile.remote_port if (self.enabled and self.profile) else None
        editor_sync = bool(self.profile and self.profile.vscode_proxy)
        raw = self.command(build_remote_ide_inspect_command(expected_port), timeout=15)
        parsed = parse_json_output(raw)
        merged = merge_ide_config_status(parsed, self.ide_config_results, editor_sync)
        merged["shell"] = self.inspect_shell_status()
        merged["checkedAt"] = int(time.time() * 1000)
        return merged

    def restart_ide_backend(self, target: str, pids: list[int] | None = None) -> dict:
        if not self.connected:
            raise RuntimeError("请先连接服务器")
        raw = self.command(build_remote_ide_restart_command(target, pids), timeout=15)
        result = parse_json_output(raw)
        stopped = result.get("stopped", [])
        still = result.get("stillRunning", [])
        self.emit(
            "log",
            f"已向远程 {target} 后台进程发送温和停止信号（已停止 {len(stopped)} 个，仍在运行 {len(still)} 个）。请重新连接对应 IDE 并验证代理环境。",
        )
        return result

    def _relay_supported(self) -> bool:
        if not self.profile or not self.profile.stable_relay or not self.remote_base:
            return False
        try:
            return self.command("command -v python3 >/dev/null 2>&1 && echo OK", timeout=5).strip() == "OK"
        except Exception:
            return False

    def _ensure_remote_relay(self, port: int) -> tuple[bool, str]:
        try:
            out = self.command(
                f'python3 "$HOME/.config/ssh-proxy-bridge/relay.py" ensure {int(port)}',
                timeout=10,
            ).strip()
        except Exception as exc:
            return False, str(exc)
        if out.startswith("OK "):
            return True, out
        return False, out or "relay_unavailable"

    def _stop_remote_relay(self):
        try:
            if not self.remote_base or not self.connected:
                return
            self.command(
                'if [ -f "$HOME/.config/ssh-proxy-bridge/relay.py" ] && command -v python3 >/dev/null 2>&1; then '
                'python3 "$HOME/.config/ssh-proxy-bridge/relay.py" stop >/dev/null 2>&1 || true; fi',
                timeout=8,
            )
        except Exception:
            pass

    def enable(self):
        with self.lock:
            if not self.connected:
                raise RuntimeError("请先连接服务器")
            if self.enabled:
                return
            # A TCP check catches the most common local misconfiguration early.
            with socket.create_connection((self.profile.proxy_host, self.profile.proxy_port), timeout=4):
                pass
            transport = self.client.get_transport()
            requested_port = self.profile.remote_port
            claimed = False
            self.relay_active = False
            self.tunnel_port = 0
            try:
                if self._relay_supported():
                    ephemeral = None
                    try:
                        ephemeral = self._forward_call(
                            transport,
                            lambda: transport.request_port_forward("127.0.0.1", 0, handler=self._accept),
                        )
                    except paramiko.SSHException as exc:
                        if str(exc) == "TCP forwarding request denied":
                            self.emit("log", "服务器限制了临时隧道端口，回退为直连隧道模式。")
                        else:
                            raise
                    if isinstance(ephemeral, int) and 1024 <= ephemeral <= 65535:
                        self.forwarding = True
                        self.tunnel_port = ephemeral
                        self._verify_loopback_listener(ephemeral)
                        self._install()
                        ok, detail = self._ensure_remote_relay(self.profile.remote_port)
                        if ok:
                            self.relay_active = True
                        else:
                            self._cancel_forward()
                            self.emit("log", f"固定代理入口不可用（{detail}），已自动回退为直连隧道模式。")
                if not self.relay_active:
                    self._request_forward(transport)
                    self.tunnel_port = self.profile.remote_port
                    # Detect sshd GatewayPorts=yes, which can force a wildcard bind.
                    self._verify_loopback_listener()
                    self._install()
                try:
                    self._control("on")
                except RuntimeError as exc:
                    if "Another Proxy Bridge instance is active" not in str(exc):
                        raise
                    raise RuntimeError("服务器上另一个工具会话仍在管理代理。请先关闭旧会话，"
                                       "或点击“恢复直连”释放旧代理状态，再点击“开启代理”。") from exc
                claimed = True
                if self.profile.vscode_proxy:
                    self._configure_vscode()
                self.enabled = True
                self.started = time.monotonic()
                self.bytes_up = self.bytes_down = 0
                if self.profile.remote_port != requested_port:
                    self.emit("remote_port", (self.profile.id, self.profile.remote_port))
                self.emit("state", "enabled")
                if self.relay_active:
                    self.emit(
                        "log",
                        f"代理已开启（固定入口）：127.0.0.1:{self.profile.remote_port} → 隧道 {self.tunnel_port} → 本机 {self.profile.proxy_host}:{self.profile.proxy_port}",
                    )
                else:
                    self.emit(
                        "log",
                        f"代理已开启：服务器 127.0.0.1:{self.profile.remote_port} → 本机 {self.profile.proxy_host}:{self.profile.proxy_port}",
                    )
                if self.profile.smart_routing:
                    self.emit("log", "自动分流已开启：直连名单中的国内镜像直接下载，其他地址使用代理；已有下载需重新启动。")
            except Exception:
                if claimed:
                    try:
                        self._restore_vscode()
                    except Exception as exc:
                        self.emit("log", f"VS Code 设置待恢复：{exc}。重新连接后可点击“恢复直连”重试。")
                    try:
                        self._control("off")
                    except Exception as exc:
                        self.emit("log", f"代理租约未清除：{exc}")
                try:
                    self._cancel_forward()
                finally:
                    self.relay_active = False
                    self.tunnel_port = 0
                    self.profile.remote_port = requested_port
                raise

    def _request_forward(self, transport):
        try:
            self._forward_call(transport, lambda: transport.request_port_forward(
                "127.0.0.1", self.profile.remote_port, handler=self._accept))
        except paramiko.SSHException as exc:
            if str(exc) != "TCP forwarding request denied":
                raise
            try:
                occupied = bool(self._listener_addresses(timeout=5)) if self.connected else False
            except Exception:
                occupied = False
            if not occupied:
                raise paramiko.SSHException(self._forwarding_denied_reason()) from exc
            self.emit("log", f"服务器端口 {self.profile.remote_port} 已有监听，正在申请自动分配空闲端口…")
            try:
                # Port zero asks sshd to bind an available port atomically.
                port = self._forward_call(transport, lambda: transport.request_port_forward(
                    "127.0.0.1", 0, handler=self._accept))
            except paramiko.SSHException as retry_exc:
                if str(retry_exc) != "TCP forwarding request denied":
                    raise
                raise paramiko.SSHException(
                    "服务器也拒绝了自动分配空闲端口的请求。\n\n" + self._forwarding_denied_reason()
                ) from retry_exc
            self.profile.remote_port = port
            self.emit("log", f"已自动改用服务器端口 {port}；终端与 VS Code 代理将使用此端口。")
        self.forwarding = True

    @staticmethod
    def _forward_call(transport, operation):
        # SSH global requests have no timeout in Paramiko. A silent peer must
        # not hold the bridge lock forever during enable/disable/reconnect.
        expired = threading.Event()
        def expire():
            expired.set()
            transport.close()
        timer = threading.Timer(FORWARD_TIMEOUT, expire)
        timer.daemon = True
        timer.start()
        try:
            result = operation()
            if expired.is_set():
                raise TimeoutError("服务器隧道操作超时")
            return result
        except Exception as exc:
            if expired.is_set():
                raise TimeoutError("服务器隧道操作超时") from exc
            raise
        finally:
            timer.cancel()

    def _listener_addresses(self, timeout=15, port: int | None = None):
        target_port = self.profile.remote_port if port is None else port
        port_hex = f"{target_port:04X}"
        script = ('test -r /proc/net/tcp || { echo "Cannot verify loopback binding" >&2; exit 1; }; '
                  "awk '$4 == \"0A\" { print $2 }' /proc/net/tcp /proc/net/tcp6 2>/dev/null")
        return [item.rsplit(":", 1)[0] for item in self.command(script, timeout=timeout).splitlines()
                if item.upper().endswith(":" + port_hex)]

    def _forwarding_denied_reason(self):
        endpoint = f"127.0.0.1:{self.profile.remote_port}"
        if not self.connected:
            return "申请反向隧道时 SSH 连接已中断，请重新连接服务器后重试。"
        try:
            occupied = bool(self._listener_addresses(timeout=5))
        except Exception:
            detail = "未能读取服务器端口状态，暂时无法区分端口占用与 SSH 转发限制。"
        else:
            detail = ("检测到服务器该端口已有监听，可能与当前请求冲突。"
                      if occupied else
                      "未检测到服务器该端口的监听，可能受到 SSH 转发策略限制；也可能是临时端口冲突。")
        return (f"服务器拒绝建立反向隧道（{endpoint}）。\n\n{detail}\n\n"
                "请先检查系统托盘中的旧工具或其他 SSH 隧道，关闭不再使用的连接；关闭窗口仍会在后台运行。"
                "也可断开当前 SSH，把“服务器代理端口”换成空闲端口（例如 17891），保存后重新连接并开启代理。"
                "本机代理端口保持代理软件的实际设置。\n\n"
                "如果换端口仍失败，请管理员检查当前用户的 AllowTcpForwarding（yes 或 remote）、"
                "DisableForwarding（no）、PermitListen（允许上述地址和端口），以及 Match 用户规则"
                "和登录密钥的 restrict / no-port-forwarding / permitlisten 限制。")

    def _verify_loopback_listener(self, port: int | None = None):
        addresses = self._listener_addresses(port=port)
        if not addresses or any(a.upper() not in ("0100007F", "00000000000000000000000001000000") for a in addresses):
            raise RuntimeError("服务器未将代理端口限制在回环地址。请管理员设置 GatewayPorts no 或 clientspecified 后重试。")

    def _accept(self, channel, origin, server):
        # Callback runs in Paramiko's transport thread; never block it.
        with self.stream_lock:
            reject = not self.forwarding or len(self.streams) >= 512
            if not reject:
                self.streams.add(channel)
        # Even close() may wait for key exchange. Do it off the transport thread.
        threading.Thread(target=channel.close if reject else self._relay,
                         args=() if reject else (channel,), daemon=True).start()

    def _relay(self, channel):
        local = None
        counted = False
        try:
            local = socket.create_connection((self.profile.proxy_host, self.profile.proxy_port), timeout=5)
            local.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Do not expire idle CONNECT streams (downloads/interactive tools).
            # disable() closes both endpoints to unblock these reads.
            local.settimeout(None)
            channel.settimeout(None)
            with self.stream_lock:
                if not self.forwarding:
                    return
                self.streams.add(local)
                self.active_relays += 1
                counted = True
            my_client = self.client
            # Independent pumps preserve TCP half-close (used by some clients).
            def pump(source, target, direction):
                try:
                    while self.forwarding and self.client is my_client and self.connected:
                        try:
                            data = source.recv(256 * 1024)
                        except socket.timeout:
                            continue
                        if not data:
                            break
                        target.sendall(data)
                        if direction == "up":
                            self.bytes_up += len(data)
                        else:
                            self.bytes_down += len(data)
                except (OSError, EOFError):
                    pass
                finally:
                    try:
                        if isinstance(target, socket.socket):
                            target.shutdown(socket.SHUT_WR)
                        else:
                            target.shutdown_write()
                    except (OSError, EOFError):
                        pass
            sender = threading.Thread(target=pump, args=(channel, local, "up"), daemon=True)
            sender.start()
            pump(local, channel, "down")
            sender.join()
        except (OSError, EOFError) as exc:
            self.emit("log", f"一次代理连接未完成：{exc}")
        finally:
            channel.close()
            if local:
                local.close()
            with self.stream_lock:
                self.streams.discard(channel)
                if local:
                    self.streams.discard(local)
                if counted:
                    self.active_relays = max(0, self.active_relays - 1)

    def _close_streams(self):
        with self.stream_lock:
            streams = list(self.streams)
            self.streams.clear()
        for stream in streams:
            try:
                if isinstance(stream, socket.socket):
                    stream.shutdown(socket.SHUT_RDWR)
                stream.close()
            except (OSError, EOFError):
                pass

    def _cancel_forward(self):
        if self.forwarding:
            cancel_port = self.tunnel_port or (self.profile.remote_port if self.profile else 0)
            try:
                if self.connected and cancel_port:
                    transport = self.client.get_transport()
                    self._forward_call(transport, lambda: transport.cancel_port_forward(
                        "127.0.0.1", cancel_port))
            finally:
                self.forwarding = False
                self.relay_active = False
                self.tunnel_port = 0
                self._close_streams()

    def disable(self, force=True):
        with self.lock:
            if not self.connected:
                raise RuntimeError("SSH 已断开；已加载同步脚本的终端会在租约到期后恢复原设置")
            try:
                try:
                    self._restore_vscode(force=force)
                finally:
                    self.command('if [ -f "$HOME/.config/ssh-proxy-bridge/control.sh" ]; then sh "$HOME/.config/ssh-proxy-bridge/control.sh" off ' +
                                 shlex.quote("force" if force else self.token) + '; fi')
            finally:
                self.enabled = False
                self._cancel_forward()
                self.emit("state", "connected")
            self.emit("log", "代理已关闭，隧道已释放。已同步的 Bash 终端会在下一次提示符时恢复原设置。")

    def request_stop(self):
        """Interrupt in-flight connect/reconnect/remote waits during bounded shutdown."""
        self.stop.set()
        self._close_streams()
        client = self.client
        if client is not None and (self.reconnecting or not self.connected):
            try:
                client.close()
            except Exception:
                pass

    def _disconnect(self):
        self.stop.set()
        self._secret = ""
        self.reconnecting = False
        self.ide_config_results = {}
        try:
            if self.enabled and self.connected:
                self.disable(force=False)
        finally:
            self.enabled = False
            self._close_streams()
            if self.client:
                self.client.close()
            self.client = None
            self.forwarding = False

    def disconnect(self, timeout: float | None = None):
        # Wake a reconnect backoff immediately and interrupt an in-flight login.
        self.stop.set()
        if self.reconnecting and self.client:
            self.client.close()
        if timeout is None:
            with self.lock:
                try:
                    self._disconnect()
                finally:
                    self.emit("state", "disconnected")
                    self.emit("log", "SSH 已断开。")
            return
        done = threading.Event()

        def worker():
            try:
                with self.lock:
                    try:
                        self._disconnect()
                    finally:
                        self.emit("state", "disconnected")
                        self.emit("log", "SSH 已断开。")
            finally:
                done.set()

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        if not done.wait(timeout):
            # Remote did not respond within shutdown budget; tear down local transport
            # and rely on the remote 45s lease for safe fallback.
            self._close_streams()
            client = self.client
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            self.enabled = False
            self.forwarding = False
            self.emit("state", "disconnected")

    def _monitor(self):
        # Capture the event to prevent an old monitor surviving a reconnect.
        stop_event = self.stop
        failures = 0
        interval = HEARTBEAT_INTERVAL
        while not stop_event.wait(interval):
            with self.lock:
                if stop_event.is_set() or self.stop is not stop_event:
                    return
                try:
                    if not self.connected:
                        raise RuntimeError("SSH 连接中断")
                    if self.enabled:
                        # Local proxy restarts must not tear down healthy SSH.
                        self._control("refresh")
                    else:
                        self.command(":", timeout=HEARTBEAT_TIMEOUT)
                    if failures:
                        self.emit("log", "连接检查已恢复，继续使用现有隧道。")
                    failures, interval = 0, HEARTBEAT_INTERVAL
                    continue
                except Exception as exc:
                    if stop_event.is_set():
                        return
                    if "Proxy ownership was released" in str(exc):
                        self.emit("log", "代理已被另一会话关闭，停止自动重连。")
                        self._disconnect()
                        self.emit("state", "disconnected")
                        return
                    failures += 1
                    if self.connected and failures < 3:
                        self.emit("log", f"连接检查暂时失败（{failures}/3）：{exc}；保留隧道并重试。")
                        interval = HEARTBEAT_RETRY
                        continue
                    restore_proxy = self.enabled
                    self.emit("log", f"SSH 连接异常：{exc}；正在自动重连并恢复代理。")
                    self.reconnecting = True
                    self._drop_connection()
                    self.emit("state", "reconnecting")
            if not self._recover(stop_event, restore_proxy):
                return
            failures, interval = 0, HEARTBEAT_INTERVAL

    def _drop_connection(self):
        """Drop only this transport; keep credentials, owner and reconnect event."""
        self.enabled = self.forwarding = self.relay_active = False
        self.tunnel_port = 0
        self._close_streams()
        if self.client:
            self.client.close()
        self.client = None

    def _recover(self, stop_event, restore_proxy):
        for attempt, delay in enumerate(RECONNECT_DELAYS, 1):
            if stop_event.wait(delay):
                return False
            with self.lock:
                if stop_event.is_set() or self.stop is not stop_event:
                    return False
                self.emit("log", f"自动重连 {attempt}/{len(RECONNECT_DELAYS)}…")
                try:
                    self._open_connection()
                    if stop_event.is_set():
                        self._drop_connection()
                        return False
                    if restore_proxy:
                        self.enable()
                    else:
                        self.emit("state", "connected")
                    self.reconnecting = False
                    self.emit("log", "SSH 已自动重连" + ("，代理与租约已恢复。已有下载如已中断需重新启动。" if restore_proxy else "。"))
                    return True
                except Exception as exc:
                    self.emit("log", f"自动重连未完成：{exc}")
                    self._drop_connection()
                    if isinstance(exc, (paramiko.AuthenticationException, paramiko.BadHostKeyException)):
                        break
                    if "另一个工具会话" in str(exc):
                        break
        with self.lock:
            if self.stop is not stop_event or stop_event.is_set():
                return False
            self.reconnecting = False
            self._secret = ""
            stop_event.set()
            self.emit("state", "disconnected")
            self.emit("log", "自动重连未成功，请检查网络后手动连接。Bash 租约在最后续期后 45 秒到期；VS Code 如仍指向旧隧道，重连后点击“恢复直连”并重载窗口。")
        return False

    def test_proxy(self):
        with self.lock:
            if not self.enabled:
                raise RuntimeError("请先开启代理")
            # Explicit flags bypass NO_PROXY inherited by the exec environment.
            port = self.profile.remote_port
        # Independent SSH channel: an external site cannot block lease refresh.
        script = ('command -v curl >/dev/null || { echo "服务器未安装 curl，无法检测" >&2; exit 1; }; '
                      f'curl --noproxy \'\' --proxy http://127.0.0.1:{port} '
                      '--connect-timeout 6 --max-time 15 --silent --show-error --output /dev/null '
                      '--head --write-out \'HTTP %{http_code} · 首字节 %{time_starttransfer}s · 总计 %{time_total}s\' https://github.com')
        result = self.command(script, timeout=20)
        self.emit("log", f"服务器经本机代理访问 GitHub：{result}（连通性检测）")
        return result

    def uninstall(self):
        with self.lock:
            self.disable(force=True)
            self._stop_remote_relay()
            with self.client.open_sftp() as sftp:
                bashrc = posixpath.join(posixpath.dirname(posixpath.dirname(self.remote_base)), ".bashrc")
                original, mode = self._read_sftp_bounded(sftp, bashrc)
                text = original.decode("utf-8", "replace")
                updated, removed = plan_bashrc_removal(text)
                if removed:
                    self._atomic_write_bashrc(sftp, bashrc, original, updated.encode("utf-8"), mode)
            # Keep proxy.sh so shells that already installed the hook can restore.
            self.emit("log", "已移除 .bashrc 的自动同步入口。原配置备份与恢复脚本保留，不影响新终端。")
