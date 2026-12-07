"""Safe pure-Python SSH Config parsing, key inspection, and profile sync/migration.

Security boundary:
- Never invokes `ssh -G` or executes `Match exec` / `ProxyCommand` from SSH config.
- Never reads, logs, or returns SSH private key contents (at most inspects the
  first 64 bytes of a candidate file to detect .pub / private key headers).
"""
from __future__ import annotations

import getpass
import glob
import hashlib
import io
import os
import shlex
import socket
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

import paramiko


class _SafeSSHConfig(paramiko.SSHConfig):
    """Avoid Paramiko's eager str(LazyFqdn) -> socket.getfqdn() DNS stall on macOS."""

    def _tokenize(self, config, target_hostname, key, value):
        if not isinstance(value, str) or ("%" not in value and "~" not in value):
            return value
        allowed_tokens = self._allowed_tokens(key)
        if not allowed_tokens:
            return value
        configured_hostname = (
            target_hostname
            if key == "hostname"
            else config.get("hostname", target_hostname)
        )
        port = config.get("port", 22)
        local_hostname = socket.gethostname()
        short_hostname = local_hostname.split(".")[0]
        homedir = os.path.expanduser("~")
        user = getpass.getuser()
        remoteuser = config.get("user", user)
        tokenized = value
        if "%C" in allowed_tokens and "%C" in tokenized:
            tohash = short_hostname + target_hostname + repr(port) + remoteuser
            tokenized = tokenized.replace(
                "%C", hashlib.sha1(tohash.encode()).hexdigest()
            )
        for token, repl in (
            ("%d", homedir),
            ("%h", configured_hostname),
            ("%L", short_hostname),
            ("%l", local_hostname),
            ("%n", target_hostname),
            ("%p", str(port)),
            ("%r", remoteuser),
            ("%u", user),
            ("~", homedir),
        ):
            if token in allowed_tokens and token in tokenized:
                tokenized = tokenized.replace(token, str(repl))
        return tokenized

SSH_MANAGED_FIELDS = (
    "host",
    "port",
    "username",
    "key_path",
    "identity_files",
    "identities_only",
)

_PUBLIC_KEY_PREFIXES = (
    b"ssh-ed25519 ",
    b"ssh-rsa ",
    b"ecdsa-sha2-",
    b"sk-ssh-",
    b"sk-ecdsa-",
    b"ssh-dss ",
)

_PRIVATE_KEY_PREFIXES = (
    b"-----BEGIN ",
    b"PuTTY-User-Key-File-",
)

_MAX_INCLUDE_DEPTH = 8
_MAX_INCLUDE_FILES = 64


@dataclass(frozen=True)
class SshHostEntry:
    alias: str
    host: str
    port: int
    username: str
    identity_files: tuple[str, ...]
    effective_key_path: str
    identities_only: bool
    warnings: tuple[str, ...] = ()
    unsupported_reason: str | None = None


@dataclass(frozen=True)
class ParsedSshConfig:
    path: str
    hosts: dict[str, SshHostEntry]
    skipped: dict[str, str]
    warnings: tuple[str, ...]
    included_files: tuple[str, ...]
    signature: tuple[tuple[str, int, int], ...]
    error: str | None = None


def default_ssh_paths() -> dict[str, str]:
    home = Path.home()
    ssh_dir = home / ".ssh"
    return {
        "defaultSshDir": str(ssh_dir if ssh_dir.is_dir() else home),
        "defaultSshConfigPath": str(ssh_dir / "config"),
    }


def _file_sig(path: Path) -> tuple[str, int, int]:
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), -1, -1)


def normalize_key_path(raw: str) -> str:
    return raw.strip()


def expand_key_path(raw: str) -> Path:
    return Path(raw.strip()).expanduser()


def inspect_key_path(raw: str) -> dict:
    """Validate a private key path without ever exposing its body."""
    cleaned = normalize_key_path(raw)
    if not cleaned:
        return {
            "status": "empty",
            "expandedPath": "",
            "parentDir": "",
            "reason": "",
        }
    if any(ord(c) < 32 for c in cleaned):
        return {
            "status": "invalid_format",
            "expandedPath": "",
            "parentDir": "",
            "reason": "私钥路径包含非法控制字符",
        }
    expanded = expand_key_path(cleaned)
    parent_dir = str(expanded.parent) if str(expanded.parent) else ""
    if not expanded.exists():
        return {
            "status": "missing",
            "expandedPath": str(expanded),
            "parentDir": parent_dir,
            "reason": "找不到选中的 SSH 私钥文件",
        }
    if not expanded.is_file():
        return {
            "status": "not_a_file",
            "expandedPath": str(expanded),
            "parentDir": parent_dir,
            "reason": "所选路径不是有效文件",
        }
    if expanded.suffix.lower() == ".pub":
        return {
            "status": "public_key",
            "expandedPath": str(expanded),
            "parentDir": parent_dir,
            "reason": "不能选择 .pub 公钥文件，请选择对应的 SSH 私钥文件",
        }
    try:
        with expanded.open("rb") as fh:
            head = fh.read(64)
    except OSError:
        return {
            "status": "unreadable",
            "expandedPath": str(expanded),
            "parentDir": parent_dir,
            "reason": "无法读取选中的 SSH 私钥文件，请检查文件权限",
        }
    stripped_head = head.lstrip()
    if any(stripped_head.startswith(prefix) for prefix in _PUBLIC_KEY_PREFIXES):
        return {
            "status": "public_key",
            "expandedPath": str(expanded),
            "parentDir": parent_dir,
            "reason": "该文件内容为 SSH 公钥而非私钥，请选择对应的私钥文件",
        }
    if stripped_head and not any(stripped_head.startswith(prefix) for prefix in _PRIVATE_KEY_PREFIXES):
        return {
            "status": "invalid_format",
            "expandedPath": str(expanded),
            "parentDir": parent_dir,
            "reason": "所选文件不是标准 SSH 私钥格式（PEM / OpenSSH）",
        }
    return {
        "status": "valid",
        "expandedPath": str(expanded),
        "parentDir": parent_dir,
        "reason": "",
    }


def resolve_identity_files(identity_files: list[str] | tuple[str, ...]) -> tuple[list[str], str]:
    """Preserve ordered IdentityFile list and pick the first valid existing private key."""
    deduped: list[str] = []
    seen: set[str] = set()
    for item in identity_files:
        cleaned = normalize_key_path(item)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        deduped.append(cleaned)
    for candidate in deduped:
        info = inspect_key_path(candidate)
        if info["status"] == "valid":
            return deduped, candidate
    return deduped, (deduped[0] if deduped else "")


def _split_directive(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    # OpenSSH allows `Key Value` or `Key=Value`.
    for sep in (" ", "\t", "="):
        if sep in stripped:
            idx = min(
                (stripped.find(c) for c in (" ", "\t", "=") if stripped.find(c) != -1),
                default=-1,
            )
            if idx != -1:
                key = stripped[:idx].strip()
                rest = stripped[idx:].lstrip(" \t=")
                return key, rest
    return stripped, ""


def _split_include_patterns(rest: str) -> list[str]:
    try:
        return shlex.split(rest, posix=True)
    except ValueError:
        return rest.split()


def _expand_ssh_config_lines(
    path: Path,
    *,
    depth: int,
    visited: set[Path],
    included_files: list[str],
    warnings: list[str],
) -> list[str]:
    if depth > _MAX_INCLUDE_DEPTH:
        warnings.append(f"Include nesting exceeded limit ({_MAX_INCLUDE_DEPTH}) at {path}")
        return []
    resolved = path.expanduser().resolve()
    if resolved in visited:
        warnings.append(f"Skipped cyclic Include: {path}")
        return []
    if len(included_files) >= _MAX_INCLUDE_FILES:
        warnings.append(f"Include file count exceeded limit ({_MAX_INCLUDE_FILES})")
        return []
    visited.add(resolved)
    included_files.append(str(resolved))

    text = resolved.read_text(encoding="utf-8-sig")
    out: list[str] = []
    in_match_block = False

    for raw_line in text.splitlines():
        parsed = _split_directive(raw_line)
        if parsed is None:
            out.append(raw_line)
            continue
        key, rest = parsed
        key_lower = key.lower()

        if key_lower == "match":
            in_match_block = True
            if "exec" in rest.lower():
                warnings.append(
                    f"Unsupported `Match exec` block in {resolved.name} was skipped for safety (commands are never executed)."
                )
            else:
                warnings.append(
                    f"Unsupported `Match` block in {resolved.name} was skipped."
                )
            continue
        if key_lower == "host":
            in_match_block = False
            out.append(raw_line)
            continue
        if in_match_block:
            # Skip directives inside unsupported Match blocks rather than leaking them into previous Host.
            continue

        if key_lower == "include":
            patterns = _split_include_patterns(rest)
            base_dir = resolved.parent
            ssh_dir = Path.home() / ".ssh"
            for pat in patterns:
                expanded_pat = os.path.expanduser(pat)
                if not os.path.isabs(expanded_pat):
                    # OpenSSH resolves relative Include against ~/.ssh (or current config dir for non-default paths).
                    candidate = base_dir / expanded_pat
                    matches = sorted(glob.glob(str(candidate)))
                    if not matches and base_dir != ssh_dir:
                        matches = sorted(glob.glob(str(ssh_dir / expanded_pat)))
                else:
                    matches = sorted(glob.glob(expanded_pat))
                for match_str in matches:
                    match_path = Path(match_str)
                    if match_path.is_file():
                        out.extend(
                            _expand_ssh_config_lines(
                                match_path,
                                depth=depth + 1,
                                visited=visited,
                                included_files=included_files,
                                warnings=warnings,
                            )
                        )
            continue

        out.append(raw_line)

    visited.discard(resolved)
    return out


def parse_ssh_config(path: Path) -> ParsedSshConfig:
    """Safely parse an OpenSSH client config file (including Include & wildcards)."""
    target = path.expanduser()
    if not target.is_file():
        return ParsedSshConfig(
            path=str(target),
            hosts={},
            skipped={},
            warnings=(),
            included_files=(),
            signature=(_file_sig(target),),
            error="SSH Config file not found",
        )

    included_files: list[str] = []
    warnings: list[str] = []
    try:
        expanded_lines = _expand_ssh_config_lines(
            target,
            depth=0,
            visited=set(),
            included_files=included_files,
            warnings=warnings,
        )
        parser = _SafeSSHConfig()
        parser.parse(io.StringIO("\n".join(expanded_lines) + "\n"))
    except Exception as exc:
        sigs = tuple(_file_sig(Path(f)) for f in included_files) or (_file_sig(target),)
        return ParsedSshConfig(
            path=str(target),
            hosts={},
            skipped={},
            warnings=tuple(dict.fromkeys(warnings)),
            included_files=tuple(included_files),
            signature=sigs,
            error=f"Failed to parse SSH Config: {exc}",
        )

    hosts: dict[str, SshHostEntry] = {}
    skipped: dict[str, str] = {}

    for alias in sorted(parser.get_hostnames()):
        if any(c in alias for c in "*?!"):
            continue
        cfg = parser.lookup(alias)
        host_warnings: list[str] = []
        if cfg.get("proxycommand") or cfg.get("proxyjump"):
            reason = "ProxyJump / ProxyCommand is not supported"
            skipped[alias] = reason
            continue
        raw_port = cfg.get("port", "22")
        try:
            port = int(raw_port)
            if not (1 <= port <= 65535):
                raise ValueError("port out of range")
        except (TypeError, ValueError):
            port = 22
            host_warnings.append(f"Invalid Port '{raw_port}', falling back to 22")

        raw_identities = cfg.get("identityfile", [])
        if isinstance(raw_identities, str):
            raw_identities = [raw_identities]
        ordered_identities, effective_key = resolve_identity_files(list(raw_identities))
        identities_only = str(cfg.get("identitiesonly", "")).strip().lower() == "yes"

        hosts[alias] = SshHostEntry(
            alias=alias,
            host=str(cfg.get("hostname", alias)).strip(),
            port=port,
            username=str(cfg.get("user", "")).strip(),
            identity_files=tuple(ordered_identities),
            effective_key_path=effective_key,
            identities_only=identities_only,
            warnings=tuple(host_warnings),
        )

    sigs = tuple(_file_sig(Path(f)) for f in included_files)
    return ParsedSshConfig(
        path=str(target),
        hosts=hosts,
        skipped=skipped,
        warnings=tuple(dict.fromkeys(warnings)),
        included_files=tuple(included_files),
        signature=sigs,
        error=None,
    )


class SshConfigCache:
    """mtime+size cache so 1s SWR polling never re-parses SSH config files."""

    def __init__(self):
        self._entries: dict[str, ParsedSshConfig] = {}

    def invalidate(self, path: Path | None = None):
        if path is None:
            self._entries.clear()
        else:
            self._entries.pop(str(path.expanduser()), None)

    def get(self, path: Path) -> ParsedSshConfig:
        key = str(path.expanduser())
        cached = self._entries.get(key)
        if cached is not None:
            current_sig = tuple(_file_sig(Path(p)) for p, _, _ in cached.signature)
            if current_sig == cached.signature:
                return cached
        parsed = parse_ssh_config(path)
        self._entries[key] = parsed
        return parsed


def _paths_equivalent(a: str, b: str) -> bool:
    a_clean, b_clean = a.strip(), b.strip()
    if a_clean == b_clean:
        return True
    if not a_clean or not b_clean:
        return False
    try:
        return os.path.normcase(str(Path(a_clean).expanduser())) == os.path.normcase(
            str(Path(b_clean).expanduser())
        )
    except Exception:
        return False


def diff_profile_vs_entry(profile, entry: SshHostEntry) -> list[dict]:
    overrides = set(getattr(profile, "manual_overrides", []) or [])
    changes: list[dict] = []

    if entry.host and profile.host != entry.host:
        changes.append({
            "field": "host",
            "oldValue": profile.host,
            "newValue": entry.host,
            "overridden": "host" in overrides,
        })
    if entry.port and int(profile.port) != int(entry.port):
        changes.append({
            "field": "port",
            "oldValue": int(profile.port),
            "newValue": int(entry.port),
            "overridden": "port" in overrides,
        })
    if entry.username and profile.username != entry.username:
        changes.append({
            "field": "username",
            "oldValue": profile.username,
            "newValue": entry.username,
            "overridden": "username" in overrides,
        })
    if entry.effective_key_path and not _paths_equivalent(profile.key_path, entry.effective_key_path):
        changes.append({
            "field": "key_path",
            "oldValue": profile.key_path,
            "newValue": entry.effective_key_path,
            "overridden": "key_path" in overrides,
        })
    current_files = list(getattr(profile, "identity_files", []) or [])
    if list(entry.identity_files) != current_files and (
        entry.identity_files or current_files
    ):
        # Avoid noisy diff when only single key_path matches identically.
        if not (len(entry.identity_files) == 1 and not current_files and _paths_equivalent(profile.key_path, entry.identity_files[0])):
            changes.append({
                "field": "identity_files",
                "oldValue": current_files,
                "newValue": list(entry.identity_files),
                "overridden": "identity_files" in overrides,
            })
    if bool(getattr(profile, "identities_only", False)) != bool(entry.identities_only):
        changes.append({
            "field": "identities_only",
            "oldValue": bool(getattr(profile, "identities_only", False)),
            "newValue": bool(entry.identities_only),
            "overridden": "identities_only" in overrides,
        })
    return changes


def compute_profile_sync_status(
    profile,
    cache: SshConfigCache,
    default_config_path: Path | None = None,
) -> dict:
    key_status = (
        inspect_key_path(profile.key_path)
        if profile.auth == "SSH 密钥 / Agent"
        else {"status": "empty", "expandedPath": "", "parentDir": "", "reason": ""}
    )
    config_source = getattr(profile, "config_source", "manual") or "manual"
    ssh_config_path = getattr(profile, "ssh_config_path", "") or ""
    ssh_host_alias = getattr(profile, "ssh_host_alias", "") or ""
    overrides = list(getattr(profile, "manual_overrides", []) or [])
    default_cfg = default_config_path or (Path.home() / ".ssh" / "config")

    if config_source == "ssh_config" and ssh_host_alias:
        cfg_path = Path(ssh_config_path).expanduser() if ssh_config_path else default_cfg
        parsed = cache.get(cfg_path)
        if parsed.error:
            state = "source_missing" if "not found" in parsed.error.lower() else "parse_error"
            return {
                "profileId": profile.id,
                "configSource": "ssh_config",
                "sshConfigPath": str(cfg_path),
                "sshHostAlias": ssh_host_alias,
                "syncState": state,
                "keyStatus": key_status,
                "changes": [],
                "manualOverrides": overrides,
                "warnings": list(parsed.warnings),
                "error": parsed.error,
                "suggestedAlias": None,
                "suggestedConfigPath": None,
                "lastSyncedAt": getattr(profile, "last_synced_at", None),
            }
        if ssh_host_alias in parsed.skipped:
            return {
                "profileId": profile.id,
                "configSource": "ssh_config",
                "sshConfigPath": str(cfg_path),
                "sshHostAlias": ssh_host_alias,
                "syncState": "unsupported",
                "keyStatus": key_status,
                "changes": [],
                "manualOverrides": overrides,
                "warnings": [*parsed.warnings, parsed.skipped[ssh_host_alias]],
                "error": parsed.skipped[ssh_host_alias],
                "suggestedAlias": None,
                "suggestedConfigPath": None,
                "lastSyncedAt": getattr(profile, "last_synced_at", None),
            }
        entry = parsed.hosts.get(ssh_host_alias)
        if entry is None:
            return {
                "profileId": profile.id,
                "configSource": "ssh_config",
                "sshConfigPath": str(cfg_path),
                "sshHostAlias": ssh_host_alias,
                "syncState": "host_missing",
                "keyStatus": key_status,
                "changes": [],
                "manualOverrides": overrides,
                "warnings": list(parsed.warnings),
                "error": f"Host alias '{ssh_host_alias}' was not found in {cfg_path}",
                "suggestedAlias": None,
                "suggestedConfigPath": None,
                "lastSyncedAt": getattr(profile, "last_synced_at", None),
            }
        changes = diff_profile_vs_entry(profile, entry)
        non_overridden = [c for c in changes if not c["overridden"]]
        sync_state = "update_available" if non_overridden else "in_sync"
        return {
            "profileId": profile.id,
            "configSource": "ssh_config",
            "sshConfigPath": str(cfg_path),
            "sshHostAlias": ssh_host_alias,
            "syncState": sync_state,
            "keyStatus": key_status,
            "changes": changes,
            "manualOverrides": overrides,
            "warnings": [*parsed.warnings, *entry.warnings],
            "error": None,
            "suggestedAlias": None,
            "suggestedConfigPath": None,
            "lastSyncedAt": getattr(profile, "last_synced_at", None),
        }

    # Manual or legacy profile: check default ~/.ssh/config for a safe exact-alias migration suggestion.
    cfg_path = Path(ssh_config_path).expanduser() if ssh_config_path else default_cfg
    parsed = cache.get(cfg_path)
    suggested_alias = None
    changes: list[dict] = []
    warnings: list[str] = []
    if not parsed.error and profile.name in parsed.hosts:
        entry = parsed.hosts[profile.name]
        # Only suggest migration when exact Host alias matches profile.name (never blind IP merge).
        suggested_alias = entry.alias
        changes = diff_profile_vs_entry(profile, entry)
        warnings = [*parsed.warnings, *entry.warnings]

    has_actionable_migration = bool(
        suggested_alias
        and (
            key_status["status"] in ("missing", "unreadable", "public_key", "invalid_format")
            or bool(changes)
        )
    )
    return {
        "profileId": profile.id,
        "configSource": "manual",
        "sshConfigPath": ssh_config_path or None,
        "sshHostAlias": ssh_host_alias or None,
        "syncState": "migration_available" if has_actionable_migration else "manual",
        "keyStatus": key_status,
        "changes": changes if suggested_alias else [],
        "manualOverrides": overrides,
        "warnings": warnings,
        "error": None,
        "suggestedAlias": suggested_alias,
        "suggestedConfigPath": str(cfg_path) if suggested_alias else None,
        "lastSyncedAt": getattr(profile, "last_synced_at", None),
    }


def apply_ssh_config_to_profile(
    profile,
    entry: SshHostEntry,
    *,
    ssh_config_path: str,
    respect_overrides: bool = True,
    clear_overrides: bool = False,
    link_source: bool = False,
):
    """Apply SSH Config entry fields while preserving profile ID and all proxy/routing/IDE settings."""
    overrides = set() if clear_overrides else set(getattr(profile, "manual_overrides", []) or [])
    updates: dict = {}

    if entry.host and (not respect_overrides or "host" not in overrides):
        updates["host"] = entry.host
    if entry.port and (not respect_overrides or "port" not in overrides):
        updates["port"] = int(entry.port)
    if entry.username and (not respect_overrides or "username" not in overrides):
        updates["username"] = entry.username
    if entry.effective_key_path and (not respect_overrides or "key_path" not in overrides):
        updates["key_path"] = entry.effective_key_path
        updates["auth"] = "SSH 密钥 / Agent"
    if not respect_overrides or "identity_files" not in overrides:
        updates["identity_files"] = list(entry.identity_files)
    if not respect_overrides or "identities_only" not in overrides:
        updates["identities_only"] = bool(entry.identities_only)

    if link_source or getattr(profile, "config_source", "manual") == "ssh_config":
        updates["config_source"] = "ssh_config"
        updates["ssh_config_path"] = ssh_config_path
        updates["ssh_host_alias"] = entry.alias

    updates["manual_overrides"] = sorted(overrides)
    updates["last_synced_at"] = int(time.time() * 1000)

    return replace(profile, **updates)
