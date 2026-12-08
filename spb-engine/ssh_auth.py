"""OpenSSH-compliant SSH Agent identity matching, IdentitiesOnly enforcement, and auth diagnostics.

Security boundaries:
- Never matches Agent identities by filename or comment; matches strictly by exact
  SSH wire-format public key bytes (`pubkey_blob == agent_key.asbytes()`).
- Extracts public keys from encrypted OpenSSH private keys (`openssh-key-v1`) without
  decrypting them, falling back to sibling `.pub` only for encrypted legacy PEM/PKCS#8.
- Never logs, returns, or persists private key bodies, passphrases, or passwords.
- Never hardcodes UNIX socket paths or connects to another user's SSH Agent socket.
"""
from __future__ import annotations

import base64
import hashlib
import os
import shlex
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import paramiko
from paramiko.agent import AgentSSH, get_agent_connection
from paramiko.auth_strategy import (
    AuthResult,
    AuthStrategy,
    InMemoryPrivateKey,
    OnDiskPrivateKey,
    Password,
    SourceResult,
)

from ssh_config_sync import inspect_key_path

_MAX_KEY_FILE_BYTES = 65536
_OPENSSH_MAGIC = b"openssh-key-v1\x00"
_VALID_SSH_KEY_TYPES = (
    "ssh-ed25519",
    "ssh-rsa",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
    "ssh-dss",
)


class SshAuthError(paramiko.AuthenticationException):
    """Structured SSH authentication failure with an accurate, non-misleading code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class KeyFileIdentity:
    path: str
    exists: bool
    valid: bool
    encrypted: bool | None
    key_type: str | None
    pubkey_blob: bytes | None
    fingerprint: str | None
    source: str
    pub_mismatch: bool = False
    error: str | None = None


def sha256_fingerprint(blob: bytes) -> str:
    digest = hashlib.sha256(blob).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def _read_ssh_string(buf: bytes, offset: int) -> tuple[bytes, int]:
    if offset + 4 > len(buf):
        raise ValueError("Truncated SSH binary string length")
    length = struct.unpack(">I", buf[offset : offset + 4])[0]
    end = offset + 4 + length
    if end > len(buf):
        raise ValueError("Truncated SSH binary string payload")
    return buf[offset + 4 : end], end


def _key_type_from_blob(blob: bytes) -> str | None:
    try:
        raw_type, _ = _read_ssh_string(blob, 0)
        key_type = raw_type.decode("ascii")
        return key_type if key_type in _VALID_SSH_KEY_TYPES else None
    except Exception:
        return None


def parse_openssh_public_key_file(pub_path: Path) -> tuple[str, bytes] | None:
    """Parse an OpenSSH `.pub` file and return `(key_type, wire_blob)` if valid."""
    try:
        if not pub_path.is_file() or pub_path.stat().st_size > _MAX_KEY_FILE_BYTES:
            return None
        text = pub_path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeDecodeError):
        return None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            return None
        declared_type, b64_blob = parts[0], parts[1]
        if declared_type not in _VALID_SSH_KEY_TYPES:
            return None
        try:
            blob = base64.b64decode(b64_blob, validate=True)
        except Exception:
            return None
        embedded_type = _key_type_from_blob(blob)
        if embedded_type != declared_type:
            return None
        return embedded_type, blob
    return None


def _parse_openssh_private_key_pubkey(raw_bytes: bytes) -> tuple[bool, str, bytes] | None:
    """Extract `(encrypted, key_type, pubkey_blob)` from `openssh-key-v1` without decrypting."""
    lines = raw_bytes.splitlines()
    in_body = False
    b64_chunks: list[bytes] = []
    for line in lines:
        stripped = line.strip()
        if stripped == b"-----BEGIN OPENSSH PRIVATE KEY-----":
            in_body = True
            continue
        if stripped == b"-----END OPENSSH PRIVATE KEY-----":
            break
        if in_body:
            b64_chunks.append(stripped)
    if not b64_chunks:
        return None
    try:
        decoded = base64.b64decode(b"".join(b64_chunks), validate=True)
    except Exception:
        return None
    if not decoded.startswith(_OPENSSH_MAGIC):
        return None
    pos = len(_OPENSSH_MAGIC)
    try:
        ciphername, pos = _read_ssh_string(decoded, pos)
        _kdfname, pos = _read_ssh_string(decoded, pos)
        _kdfoptions, pos = _read_ssh_string(decoded, pos)
        if pos + 4 > len(decoded):
            return None
        num_keys = struct.unpack(">I", decoded[pos : pos + 4])[0]
        pos += 4
        if num_keys < 1:
            return None
        pubkey_blob, _ = _read_ssh_string(decoded, pos)
    except ValueError:
        return None
    key_type = _key_type_from_blob(pubkey_blob)
    if not key_type:
        return None
    encrypted = ciphername != b"none"
    return encrypted, key_type, pubkey_blob


def extract_key_identity(key_path: str) -> KeyFileIdentity:
    """Inspect a private key path and extract its public key blob without requiring a passphrase."""
    info = inspect_key_path(key_path)
    expanded_str = info.get("expandedPath") or key_path.strip()
    if info["status"] != "valid":
        return KeyFileIdentity(
            path=expanded_str,
            exists=info["status"] not in ("missing", "empty"),
            valid=False,
            encrypted=None,
            key_type=None,
            pubkey_blob=None,
            fingerprint=None,
            source="none",
            error=info.get("reason") or "找不到选中的 SSH 私钥文件",
        )

    expanded = Path(expanded_str)
    try:
        if expanded.stat().st_size > _MAX_KEY_FILE_BYTES:
            return KeyFileIdentity(
                path=expanded_str,
                exists=True,
                valid=False,
                encrypted=None,
                key_type=None,
                pubkey_blob=None,
                fingerprint=None,
                source="none",
                error="私钥文件体积异常过大",
            )
        raw_bytes = expanded.read_bytes()
    except OSError:
        return KeyFileIdentity(
            path=expanded_str,
            exists=True,
            valid=False,
            encrypted=None,
            key_type=None,
            pubkey_blob=None,
            fingerprint=None,
            source="none",
            error="无法读取选中的 SSH 私钥文件，请检查文件权限",
        )

    pub_path = Path(expanded_str + ".pub")

    # 1. OpenSSH private key format (contains unencrypted public key blob).
    if b"-----BEGIN OPENSSH PRIVATE KEY-----" in raw_bytes:
        parsed = _parse_openssh_private_key_pubkey(raw_bytes)
        if parsed is None:
            return KeyFileIdentity(
                path=expanded_str,
                exists=True,
                valid=False,
                encrypted=None,
                key_type=None,
                pubkey_blob=None,
                fingerprint=None,
                source="none",
                error="OpenSSH 私钥文件格式损坏或无法解析",
            )
        encrypted, key_type, pubkey_blob = parsed
        pub_mismatch = False
        if pub_path.is_file():
            sibling = parse_openssh_public_key_file(pub_path)
            if sibling is None or sibling[1] != pubkey_blob:
                pub_mismatch = True
        return KeyFileIdentity(
            path=expanded_str,
            exists=True,
            valid=True,
            encrypted=encrypted,
            key_type=key_type,
            pubkey_blob=pubkey_blob,
            fingerprint=sha256_fingerprint(pubkey_blob),
            source="openssh_private",
            pub_mismatch=pub_mismatch,
        )

    # 2. Legacy PEM / PKCS#8 private key format.
    is_encrypted_pem = (
        b"-----BEGIN ENCRYPTED PRIVATE KEY-----" in raw_bytes
        or b"Proc-Type: 4,ENCRYPTED" in raw_bytes
        or b"DEK-Info:" in raw_bytes
    )
    if not is_encrypted_pem:
        try:
            pkey = paramiko.PKey.from_path(expanded_str)
            blob = pkey.asbytes()
            key_type = pkey.get_name()
            pub_mismatch = False
            if pub_path.is_file():
                sibling = parse_openssh_public_key_file(pub_path)
                if sibling is None or sibling[1] != blob:
                    pub_mismatch = True
            return KeyFileIdentity(
                path=expanded_str,
                exists=True,
                valid=True,
                encrypted=False,
                key_type=key_type,
                pubkey_blob=blob,
                fingerprint=sha256_fingerprint(blob),
                source="pem_unencrypted",
                pub_mismatch=pub_mismatch,
            )
        except paramiko.PasswordRequiredException:
            is_encrypted_pem = True
        except Exception as exc:
            return KeyFileIdentity(
                path=expanded_str,
                exists=True,
                valid=False,
                encrypted=None,
                key_type=None,
                pubkey_blob=None,
                fingerprint=None,
                source="none",
                error=f"无法解析私钥文件：{exc}",
            )

    # Encrypted legacy PEM/PKCS#8: fall back to sibling `.pub` if valid.
    sibling = parse_openssh_public_key_file(pub_path)
    if sibling is not None:
        key_type, blob = sibling
        return KeyFileIdentity(
            path=expanded_str,
            exists=True,
            valid=True,
            encrypted=True,
            key_type=key_type,
            pubkey_blob=blob,
            fingerprint=sha256_fingerprint(blob),
            source="dot_pub",
        )

    return KeyFileIdentity(
        path=expanded_str,
        exists=True,
        valid=True,
        encrypted=True,
        key_type=None,
        pubkey_blob=None,
        fingerprint=None,
        source="none",
    )


class _DirectAgent(AgentSSH):
    """Paramiko AgentSSH wrapper bound to an explicit validated socket/pipe."""

    def __init__(self, conn):
        super().__init__()
        self._connect(conn)


@dataclass
class AgentSession:
    available: bool
    source: str
    keys: list
    error: str | None = None
    _agent: AgentSSH | None = None

    def close(self):
        if self._agent is not None:
            try:
                self._agent.close()
            except Exception:
                pass
            self._agent = None

    def __enter__(self) -> "AgentSession":
        return self

    def __exit__(self, *_):
        self.close()

    def to_public_dict(self) -> dict:
        return {
            "available": self.available,
            "keyCount": len(self.keys),
            "source": self.source,
            "error": self.error,
        }


def _validate_unix_socket(sock_path: str) -> tuple[bool, str | None]:
    cleaned = sock_path.strip()
    if not cleaned:
        return False, "SSH_AUTH_SOCK is empty"
    try:
        st = os.stat(cleaned)
    except OSError as exc:
        return False, f"SSH Agent socket not accessible: {exc}"
    if not stat.S_ISSOCK(st.st_mode):
        return False, "SSH_AUTH_SOCK does not point to a UNIX socket"
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False, "Refusing to connect to an SSH Agent socket owned by another user"
    return True, None


def _query_macos_launchctl_sock(timeout: float = 2.0) -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        proc = subprocess.run(
            ["/bin/launchctl", "getenv", "SSH_AUTH_SOCK"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def _connect_unix_agent(sock_path: str, timeout: float = 2.0) -> _DirectAgent:
    af_unix = getattr(socket, "AF_UNIX", None)
    if af_unix is None:
        raise OSError("AF_UNIX sockets are not supported on this platform")
    sock = socket.socket(af_unix, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(sock_path)
    except Exception:
        sock.close()
        raise
    return _DirectAgent(sock)


def open_ssh_agent(timeout: float = 2.0) -> AgentSession:
    """Safely connect to the current user's SSH Agent across macOS, Linux, and Windows."""
    if sys.platform == "win32":
        try:
            conn = get_agent_connection()
        except Exception as exc:
            return AgentSession(
                available=False,
                source="unavailable",
                keys=[],
                error=f"Windows SSH Agent unavailable: {exc}",
            )
        if not conn:
            return AgentSession(
                available=False,
                source="unavailable",
                keys=[],
                error="SSH Agent is not running",
            )
        cls_name = conn.__class__.__name__.lower()
        source = "windows_pageant" if "pageant" in cls_name else "windows_openssh_agent"
        try:
            agent = _DirectAgent(conn)
            keys = list(agent.get_keys())
            return AgentSession(available=True, source=source, keys=keys, _agent=agent)
        except Exception as exc:
            try:
                conn.close()
            except Exception:
                pass
            return AgentSession(
                available=False,
                source="unavailable",
                keys=[],
                error=f"Failed querying Windows SSH Agent: {exc}",
            )

    # POSIX (macOS & Linux)
    candidates: list[tuple[str, str]] = []
    env_sock = (os.environ.get("SSH_AUTH_SOCK") or "").strip()
    if env_sock:
        candidates.append(("env_ssh_auth_sock", env_sock))
    if sys.platform == "darwin":
        launchctl_sock = _query_macos_launchctl_sock(timeout=timeout)
        if launchctl_sock and launchctl_sock != env_sock:
            candidates.append(("launchctl_ssh_auth_sock", launchctl_sock))

    if not candidates:
        return AgentSession(
            available=False,
            source="unavailable",
            keys=[],
            error="SSH_AUTH_SOCK is not set",
        )

    last_error: str | None = None
    for source, sock_path in candidates:
        ok, reason = _validate_unix_socket(sock_path)
        if not ok:
            last_error = reason
            continue
        try:
            agent = _connect_unix_agent(sock_path, timeout=timeout)
            keys = list(agent.get_keys())
            return AgentSession(available=True, source=source, keys=keys, _agent=agent)
        except Exception as exc:
            last_error = f"Could not connect to SSH Agent: {exc}"

    return AgentSession(
        available=False,
        source="unavailable",
        keys=[],
        error=last_error or "SSH Agent is unavailable",
    )


@dataclass(frozen=True)
class AgentProbeSnapshot:
    available: bool
    source: str
    key_blobs: frozenset[bytes]
    key_count: int
    error: str | None
    checked_at: float

    def to_public_dict(self) -> dict:
        return {
            "available": self.available,
            "keyCount": self.key_count,
            "source": self.source,
            "error": self.error,
        }


class SshAgentCache:
    """Short-TTL cache so 1s /state polling never hammers the SSH Agent socket."""

    def __init__(self, ttl_sec: float = 2.0):
        self._ttl_sec = ttl_sec
        self._lock = threading.Lock()
        self._cached: AgentProbeSnapshot | None = None

    def invalidate(self):
        with self._lock:
            self._cached = None

    def get(self, force: bool = False) -> AgentProbeSnapshot:
        now = time.monotonic()
        with self._lock:
            if not force and self._cached is not None and (now - self._cached.checked_at) < self._ttl_sec:
                return self._cached
        with open_ssh_agent() as session:
            blobs = frozenset(k.asbytes() for k in session.keys)
            snap = AgentProbeSnapshot(
                available=session.available,
                source=session.source,
                key_blobs=blobs,
                key_count=len(session.keys),
                error=session.error,
                checked_at=time.monotonic(),
            )
        with self._lock:
            self._cached = snap
        return snap


def _build_load_command(key_path: str) -> str | None:
    cleaned = key_path.strip()
    if not cleaned:
        return None
    if sys.platform == "darwin":
        return f"ssh-add --apple-use-keychain {shlex.quote(cleaned)}"
    if sys.platform == "win32":
        return f'ssh-add "{cleaned}"'
    return f"ssh-add {shlex.quote(cleaned)}"


def collect_profile_key_paths(profile) -> list[str]:
    """Build ordered, deduplicated configured IdentityFile list from a Profile."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in [getattr(profile, "key_path", ""), *(getattr(profile, "identity_files", []) or [])]:
        cleaned = (raw or "").strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
    return result


def inspect_profile_auth_status(profile, agent_info: AgentProbeSnapshot) -> dict:
    """Compute UI-friendly SSH authentication & Agent identity matching status."""
    auth_mode = getattr(profile, "auth", "密码登录")
    identities_only = bool(getattr(profile, "identities_only", False))
    if auth_mode == "密码登录":
        return {
            "authMode": "password",
            "status": "password",
            "agentAvailable": agent_info.available,
            "agentKeyCount": agent_info.key_count,
            "matchingIdentityLoaded": False,
            "matchedFingerprint": None,
            "keyEncrypted": None,
            "identitiesOnly": identities_only,
            "passphraseOptional": False,
            "pubMismatch": False,
            "loadCommand": None,
        }

    configured_paths = collect_profile_key_paths(profile)
    if not configured_paths:
        if identities_only:
            return {
                "authMode": "key",
                "status": "key_missing",
                "agentAvailable": agent_info.available,
                "agentKeyCount": agent_info.key_count,
                "matchingIdentityLoaded": False,
                "matchedFingerprint": None,
                "keyEncrypted": None,
                "identitiesOnly": True,
                "passphraseOptional": False,
                "pubMismatch": False,
                "loadCommand": None,
            }
        return {
            "authMode": "key",
            "status": "agent_default" if agent_info.available and agent_info.key_count > 0 else "agent_unavailable",
            "agentAvailable": agent_info.available,
            "agentKeyCount": agent_info.key_count,
            "matchingIdentityLoaded": agent_info.available and agent_info.key_count > 0,
            "matchedFingerprint": None,
            "keyEncrypted": None,
            "identitiesOnly": False,
            "passphraseOptional": agent_info.available and agent_info.key_count > 0,
            "pubMismatch": False,
            "loadCommand": None,
        }

    identities = [extract_key_identity(p) for p in configured_paths]
    any_pub_mismatch = any(ident.pub_mismatch for ident in identities)
    first_valid = next((ident for ident in identities if ident.valid), None)

    for ident in identities:
        if ident.pubkey_blob and ident.pubkey_blob in agent_info.key_blobs:
            return {
                "authMode": "key",
                "status": "agent_matched",
                "agentAvailable": agent_info.available,
                "agentKeyCount": agent_info.key_count,
                "matchingIdentityLoaded": True,
                "matchedFingerprint": ident.fingerprint,
                "keyEncrypted": ident.encrypted,
                "identitiesOnly": identities_only,
                "passphraseOptional": True,
                "pubMismatch": any_pub_mismatch,
                "loadCommand": _build_load_command(ident.path),
            }

    if first_valid is None:
        return {
            "authMode": "key",
            "status": "key_missing",
            "agentAvailable": agent_info.available,
            "agentKeyCount": agent_info.key_count,
            "matchingIdentityLoaded": False,
            "matchedFingerprint": None,
            "keyEncrypted": None,
            "identitiesOnly": identities_only,
            "passphraseOptional": False,
            "pubMismatch": any_pub_mismatch,
            "loadCommand": _build_load_command(configured_paths[0]),
        }

    if first_valid.encrypted is False:
        return {
            "authMode": "key",
            "status": "key_unencrypted",
            "agentAvailable": agent_info.available,
            "agentKeyCount": agent_info.key_count,
            "matchingIdentityLoaded": False,
            "matchedFingerprint": first_valid.fingerprint,
            "keyEncrypted": False,
            "identitiesOnly": identities_only,
            "passphraseOptional": True,
            "pubMismatch": any_pub_mismatch,
            "loadCommand": _build_load_command(first_valid.path),
        }

    if not agent_info.available:
        status = "agent_unavailable"
    elif agent_info.key_count > 0 or identities_only:
        status = "agent_available_unmatched"
    else:
        status = "passphrase_required"

    return {
        "authMode": "key",
        "status": status,
        "agentAvailable": agent_info.available,
        "agentKeyCount": agent_info.key_count,
        "matchingIdentityLoaded": False,
        "matchedFingerprint": first_valid.fingerprint,
        "keyEncrypted": first_valid.encrypted,
        "identitiesOnly": identities_only,
        "passphraseOptional": False,
        "pubMismatch": any_pub_mismatch,
        "loadCommand": _build_load_command(first_valid.path),
    }


def _default_home_key_paths() -> list[str]:
    ssh_dir = Path.home() / ".ssh"
    paths: list[str] = []
    for name in ("id_ed25519", "id_ecdsa", "id_rsa"):
        candidate = ssh_dir / name
        if candidate.is_file():
            paths.append(str(candidate))
    return paths


class VergeAuthStrategy(AuthStrategy):
    """OpenSSH-compliant authentication strategy supporting IdentitiesOnly + SSH Agent matching."""

    def __init__(
        self,
        *,
        username: str,
        auth_mode: str,
        secret: str,
        configured_key_paths: list[str],
        identities_only: bool,
        agent_session: AgentSession,
        log_cb: Callable[[str], None] | None = None,
    ):
        super().__init__(ssh_config=paramiko.SSHConfig())
        self.username = username
        self.auth_mode = auth_mode
        self._secret = secret
        self.configured_key_paths = list(configured_key_paths)
        self.identities_only = bool(identities_only)
        self.agent_session = agent_session
        self._log_cb = log_cb

        self.used_method: str | None = None
        self.used_fingerprint: str | None = None
        self.failure_reasons: set[str] = set()
        self.attempted_fingerprints: list[str] = []

    def get_sources(self):
        return iter(())

    def _try_source(self, transport, source, overall_result: AuthResult) -> tuple[bool, Exception | None]:
        try:
            res = source.authenticate(transport)
            overall_result.append(SourceResult(source, res))
            return True, None
        except Exception as exc:
            overall_result.append(SourceResult(source, exc))
            return False, exc

    def _try_disk_key(
        self,
        transport,
        ident: KeyFileIdentity,
        tried_blobs: set[bytes],
        overall_result: AuthResult,
        source_kind: str = "ssh-config",
    ) -> bool:
        if not ident.valid:
            self.failure_reasons.add("key_missing")
            return False
        if ident.encrypted is True and not self._secret:
            self.failure_reasons.add("passphrase_required")
            if self.agent_session.available:
                self.failure_reasons.add("agent_no_matching_identity")
            else:
                self.failure_reasons.add("agent_unavailable")
            return False
        try:
            passphrase_bytes = self._secret.encode("utf-8") if self._secret else None
            pkey = paramiko.PKey.from_path(ident.path, passphrase=passphrase_bytes)
        except paramiko.PasswordRequiredException:
            self.failure_reasons.add("passphrase_required")
            if self.agent_session.available:
                self.failure_reasons.add("agent_no_matching_identity")
            else:
                self.failure_reasons.add("agent_unavailable")
            return False
        except (paramiko.SSHException, ValueError):
            if self._secret:
                self.failure_reasons.add("passphrase_incorrect")
            else:
                self.failure_reasons.add("passphrase_required")
            return False
        except OSError:
            self.failure_reasons.add("key_missing")
            return False

        blob = pkey.asbytes()
        if blob in tried_blobs:
            return False
        tried_blobs.add(blob)
        fp = sha256_fingerprint(blob)
        self.attempted_fingerprints.append(fp)

        source = OnDiskPrivateKey(
            username=self.username,
            source=source_kind,
            path=Path(ident.path),
            pkey=pkey,
        )
        ok, exc = self._try_source(transport, source, overall_result)
        if ok:
            self.used_method = "default_disk_key" if source_kind == "implicit-home" else "disk_key"
            self.used_fingerprint = fp
            return True
        if isinstance(exc, paramiko.AuthenticationException):
            self.failure_reasons.add("pubkey_rejected")
        return False

    def _raise_classified_error(self):
        if "passphrase_incorrect" in self.failure_reasons:
            raise SshAuthError(
                "passphrase_incorrect",
                "私钥口令不正确，请重新输入私钥口令。",
            )
        if "agent_rejected" in self.failure_reasons or "pubkey_rejected" in self.failure_reasons:
            raise SshAuthError(
                "pubkey_rejected",
                "服务器拒绝了公钥认证，请确认服务器 ~/.ssh/authorized_keys 包含对应公钥。",
            )
        if "passphrase_required" in self.failure_reasons:
            if "agent_no_matching_identity" in self.failure_reasons:
                raise SshAuthError(
                    "agent_no_matching_identity",
                    "私钥文件已加密，且 SSH Agent 中未找到匹配的密钥；请先运行 ssh-add 加载该私钥，或在界面输入私钥口令。",
                )
            raise SshAuthError(
                "agent_unavailable",
                "私钥文件已加密，且当前无法访问 SSH Agent；请确认 SSH Agent 已启动并加载该私钥，或在界面输入私钥口令。",
            )
        if "key_missing" in self.failure_reasons:
            if self.identities_only:
                raise SshAuthError(
                    "key_missing_identities_only",
                    "已启用 IdentitiesOnly，且配置的 SSH 私钥文件不存在或无效，已拒绝尝试其他未授权密钥。",
                )
            raise SshAuthError(
                "key_missing",
                "找不到配置的 SSH 私钥文件，且 SSH Agent 中没有可用身份。",
            )
        if "identities_only_no_identity" in self.failure_reasons:
            raise SshAuthError(
                "identities_only_no_identity",
                "已启用 IdentitiesOnly，但未配置有效的 SSH 私钥身份。",
            )
        raise SshAuthError(
            "auth_failed",
            "SSH 公钥 / Agent 认证失败，请检查密钥与服务器权限设置。",
        )

    def authenticate(self, transport):
        overall_result = AuthResult(strategy=self)

        # 1. Password authentication mode.
        if self.auth_mode == "密码登录":
            source = Password(username=self.username, password_getter=lambda: self._secret)
            ok, _exc = self._try_source(transport, source, overall_result)
            if ok:
                self.used_method = "password"
                return overall_result
            raise SshAuthError("password_auth_failed", "SSH 密码认证失败，请检查用户名或密码。")

        # 2. SSH Key / Agent authentication mode.
        agent_by_blob = {k.asbytes(): k for k in self.agent_session.keys}
        tried_blobs: set[bytes] = set()

        # Phase 1: Configured IdentityFile entries in exact order.
        for raw_path in self.configured_key_paths:
            ident = extract_key_identity(raw_path)
            if ident.pubkey_blob and ident.pubkey_blob in agent_by_blob:
                agent_key = agent_by_blob[ident.pubkey_blob]
                tried_blobs.add(ident.pubkey_blob)
                fp = ident.fingerprint or sha256_fingerprint(ident.pubkey_blob)
                self.attempted_fingerprints.append(fp)
                source = InMemoryPrivateKey(username=self.username, pkey=agent_key)
                ok, exc = self._try_source(transport, source, overall_result)
                if ok:
                    self.used_method = "agent_matched"
                    self.used_fingerprint = fp
                    return overall_result
                if isinstance(exc, paramiko.AuthenticationException):
                    # Server explicitly rejected this public key; do not waste attempts re-sending it from disk.
                    self.failure_reasons.add("agent_rejected")
                    continue
                # Non-auth failure (e.g., agent socket error during signing): allow disk fallback if possible.
                tried_blobs.discard(ident.pubkey_blob)
                if self._try_disk_key(transport, ident, tried_blobs, overall_result):
                    return overall_result
                continue

            # No matching key in Agent for this IdentityFile; try on-disk key if unencrypted or passphrase provided.
            if self._try_disk_key(transport, ident, tried_blobs, overall_result):
                return overall_result

        # Phase 2: Enforce IdentitiesOnly security boundary strictly.
        if self.identities_only:
            if not self.configured_key_paths:
                self.failure_reasons.add("identities_only_no_identity")
            self._raise_classified_error()

        # IdentitiesOnly=no: try remaining Agent keys (avoiding duplicate blobs).
        for agent_key in self.agent_session.keys:
            blob = agent_key.asbytes()
            if blob in tried_blobs:
                continue
            tried_blobs.add(blob)
            fp = sha256_fingerprint(blob)
            self.attempted_fingerprints.append(fp)
            source = InMemoryPrivateKey(username=self.username, pkey=agent_key)
            ok, exc = self._try_source(transport, source, overall_result)
            if ok:
                self.used_method = "agent_unmatched"
                self.used_fingerprint = fp
                return overall_result
            if isinstance(exc, paramiko.AuthenticationException):
                self.failure_reasons.add("agent_rejected")

        # If no explicit IdentityFile was configured and IdentitiesOnly=no, check default ~/.ssh/id_* files.
        if not self.configured_key_paths:
            for default_path in _default_home_key_paths():
                ident = extract_key_identity(default_path)
                if ident.pubkey_blob and ident.pubkey_blob in tried_blobs:
                    continue
                if self._try_disk_key(
                    transport,
                    ident,
                    tried_blobs,
                    overall_result,
                    source_kind="implicit-home",
                ):
                    return overall_result

        self._raise_classified_error()
