"""Comprehensive SSH Agent, IdentitiesOnly, encrypted key, and real SSH server tests."""
from __future__ import annotations

import os
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import paramiko
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ssh_auth
from bridge import Bridge, Profile
from spb_server import Engine
from ssh_auth import (
    AgentSession,
    SshAuthError,
    extract_key_identity,
    inspect_profile_auth_status,
    open_ssh_agent,
)


def _generate_ed25519(
    path: Path,
    *,
    passphrase: bytes | None = None,
    write_pub: bool = True,
) -> tuple[Path, paramiko.Ed25519Key, bytes]:
    path.parent.mkdir(parents=True, exist_ok=True)
    priv = ed25519.Ed25519PrivateKey.generate()
    enc = (
        serialization.BestAvailableEncryption(passphrase)
        if passphrase is not None
        else serialization.NoEncryption()
    )
    pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        enc,
    )
    path.write_bytes(pem)
    if os.name != "nt":
        os.chmod(path, 0o600)
    pub_line = priv.public_key().public_bytes(
        serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH,
    )
    if write_pub:
        Path(str(path) + ".pub").write_bytes(pub_line + b" test@vergebridge\n")
    pkey = paramiko.Ed25519Key.from_private_key_file(
        str(path),
        password=passphrase.decode("utf-8") if passphrase else None,
    )
    return path, pkey, pkey.asbytes()


def _generate_rsa(
    path: Path,
    *,
    passphrase: bytes | None = None,
    legacy_pem: bool = False,
    write_pub: bool = True,
) -> tuple[Path, paramiko.RSAKey, bytes]:
    path.parent.mkdir(parents=True, exist_ok=True)
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    enc = (
        serialization.BestAvailableEncryption(passphrase)
        if passphrase is not None
        else serialization.NoEncryption()
    )
    fmt = (
        serialization.PrivateFormat.TraditionalOpenSSL
        if legacy_pem
        else serialization.PrivateFormat.OpenSSH
    )
    pem = priv.private_bytes(serialization.Encoding.PEM, fmt, enc)
    path.write_bytes(pem)
    if os.name != "nt":
        os.chmod(path, 0o600)
    pub_line = priv.public_key().public_bytes(
        serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH,
    )
    if write_pub:
        Path(str(path) + ".pub").write_bytes(pub_line + b" test@vergebridge\n")
    pkey = paramiko.RSAKey.from_private_key_file(
        str(path),
        password=passphrase.decode("utf-8") if passphrase else None,
    )
    return path, pkey, pkey.asbytes()


class _FakeAgentKey(paramiko.PKey):
    """In-memory AgentKey-compatible signer backed by a real Paramiko PKey."""

    def __init__(self, pkey: paramiko.PKey, comment: str = "agent-key"):
        super().__init__()
        self._pkey = pkey
        self.blob = pkey.asbytes()
        self.comment = comment
        self.name = pkey.get_name()
        self.public_blob = None

    def get_name(self) -> str:
        return self._pkey.get_name()

    def asbytes(self) -> bytes:
        return self._pkey.asbytes()

    def get_fingerprint(self) -> bytes:
        return self._pkey.get_fingerprint()

    def sign_ssh_data(self, data, algorithm=None):
        return self._pkey.sign_ssh_data(data, algorithm=algorithm)

    @property
    def algorithm_name(self):
        return getattr(self._pkey, "algorithm_name", self.get_name())


class _StubSFTPServer(paramiko.SFTPServerInterface):
    def __init__(self, server, root: Path):
        super().__init__(server)
        self._root = str(root)

    def canonicalize(self, path):
        if path in (".", "", "/"):
            return "/home/testuser"
        return path


class _TestSshServerInterface(paramiko.ServerInterface):
    def __init__(
        self,
        *,
        allowed_blobs: set[bytes],
        allowed_password: str | None = None,
        offered_blobs: list[bytes],
        active_transports: list[paramiko.Transport],
    ):
        self.allowed_blobs = allowed_blobs
        self.allowed_password = allowed_password
        self.offered_blobs = offered_blobs
        self.active_transports = active_transports

    def get_allowed_auths(self, username):
        methods = ["publickey"]
        if self.allowed_password is not None:
            methods.append("password")
        return ",".join(methods)

    def check_auth_publickey(self, username, key):
        blob = key.asbytes()
        self.offered_blobs.append(blob)
        if blob in self.allowed_blobs:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_auth_password(self, username, password):
        if self.allowed_password is not None and password == self.allowed_password:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        def _finish():
            time.sleep(0.01)
            try:
                channel.send_exit_status(0)
                channel.close()
            except Exception:
                pass

        threading.Thread(target=_finish, daemon=True).start()
        return True


class _LocalSshServer:
    """Real TCP + Paramiko SSH server recording every offered public key blob."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        allowed_blobs: set[bytes] | None = None,
        allowed_password: str | None = None,
    ):
        self.tmp_path = tmp_path
        self.allowed_blobs = set(allowed_blobs or set())
        self.allowed_password = allowed_password
        self.offered_blobs: list[bytes] = []
        self.host_key = paramiko.RSAKey.generate(2048)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self._stop = threading.Event()
        self.transports: list[paramiko.Transport] = []
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                client_sock, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle_client, args=(client_sock,), daemon=True
            ).start()

    def _handle_client(self, client_sock: socket.socket):
        transport = paramiko.Transport(client_sock)
        transport.add_server_key(self.host_key)
        transport.set_subsystem_handler(
            "sftp", paramiko.SFTPServer, _StubSFTPServer, self.tmp_path
        )
        iface = _TestSshServerInterface(
            allowed_blobs=self.allowed_blobs,
            allowed_password=self.allowed_password,
            offered_blobs=self.offered_blobs,
            active_transports=self.transports,
        )
        self.transports.append(transport)
        try:
            transport.start_server(server=iface)
            while transport.is_active() and not self._stop.is_set():
                chan = transport.accept(0.2)
                if chan is None:
                    continue
        except Exception:
            pass
        finally:
            try:
                transport.close()
            except Exception:
                pass

    def drop_all_clients(self):
        for t in list(self.transports):
            try:
                t.close()
            except Exception:
                pass

    def close(self):
        self._stop.set()
        self.drop_all_clients()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _make_profile(
    port: int,
    *,
    name: str = "test-server",
    auth: str = "SSH 密钥 / Agent",
    key_path: str = "",
    identity_files: list[str] | None = None,
    identities_only: bool = True,
) -> Profile:
    return Profile(
        id=f"prof-{name}",
        name=name,
        host="127.0.0.1",
        port=port,
        username="testuser",
        auth=auth,
        key_path=key_path,
        identity_files=identity_files if identity_files is not None else ([key_path] if key_path else []),
        identities_only=identities_only,
        config_source="ssh_config",
        ssh_host_alias=name,
    )


def _patch_agent(monkeypatch, keys: list[_FakeAgentKey], *, available: bool = True, source: str = "test_agent"):
    def _open(timeout: float = 2.0):
        return AgentSession(
            available=available,
            source=source if available else "unavailable",
            keys=list(keys) if available else [],
            error=None if available else "Agent unavailable",
        )

    monkeypatch.setattr(ssh_auth, "open_ssh_agent", _open)
    monkeypatch.setattr("bridge.open_ssh_agent", _open)


def test_identities_only_yes_matches_encrypted_ed25519_and_never_offers_unauthorized(tmp_path, monkeypatch):
    good_path, good_pkey, good_blob = _generate_ed25519(tmp_path / "id_good", passphrase=b"top-secret")
    _bad_path, bad_pkey, bad_blob = _generate_ed25519(tmp_path / "id_bad", passphrase=b"other-secret")

    # Put unauthorized key FIRST in Agent to prove we match by exact pubkey blob, not order.
    _patch_agent(monkeypatch, [_FakeAgentKey(bad_pkey), _FakeAgentKey(good_pkey)])

    with _LocalSshServer(tmp_path, allowed_blobs={good_blob}) as srv:
        logs: list[str] = []
        bridge = Bridge(lambda ev, val: logs.append(str(val)) if ev == "log" else None, lambda *_: True, tmp_path)
        profile = _make_profile(srv.port, key_path=str(good_path), identities_only=True)

        # Empty passphrase! Must succeed via Agent matching identity.
        bridge.connect(profile, "")
        assert bridge.connected
        assert good_blob in srv.offered_blobs
        assert bad_blob not in srv.offered_blobs
        assert not any("top-secret" in line for line in logs)

        # Disconnect and reconnect with empty passphrase.
        bridge.disconnect()
        assert not bridge.connected
        bridge.connect(profile, "")
        assert bridge.connected
        assert bad_blob not in srv.offered_blobs
        bridge.disconnect()


def test_identities_only_yes_with_no_matching_agent_key_never_offers_unauthorized(tmp_path, monkeypatch):
    good_path, _good_pkey, good_blob = _generate_ed25519(tmp_path / "id_good", passphrase=b"pass1")
    _bad_path, bad_pkey, bad_blob = _generate_ed25519(tmp_path / "id_bad", passphrase=b"pass2")

    _patch_agent(monkeypatch, [_FakeAgentKey(bad_pkey)])

    with _LocalSshServer(tmp_path, allowed_blobs={good_blob, bad_blob}) as srv:
        bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)
        profile = _make_profile(srv.port, key_path=str(good_path), identities_only=True)

        with pytest.raises(SshAuthError) as exc_info:
            bridge.connect(profile, "")
        assert exc_info.value.code == "agent_no_matching_identity"
        assert bad_blob not in srv.offered_blobs

        # Correct passphrase fallback succeeds!
        bridge.connect(profile, "pass1")
        assert bridge.connected
        assert bad_blob not in srv.offered_blobs
        bridge.disconnect()

        # Wrong passphrase fails with passphrase_incorrect.
        with pytest.raises(SshAuthError) as wrong_exc:
            bridge.connect(profile, "wrong-pass")
        assert wrong_exc.value.code == "passphrase_incorrect"


def test_identities_only_yes_missing_key_never_relaxes_to_agent(tmp_path, monkeypatch):
    _bad_path, bad_pkey, bad_blob = _generate_ed25519(tmp_path / "id_bad", passphrase=b"pass")
    _patch_agent(monkeypatch, [_FakeAgentKey(bad_pkey)])

    with _LocalSshServer(tmp_path, allowed_blobs={bad_blob}) as srv:
        bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)
        # Empty key_path with IdentitiesOnly=yes must NOT offer arbitrary Agent keys!
        profile = _make_profile(srv.port, key_path="", identity_files=[], identities_only=True)
        with pytest.raises(SshAuthError) as exc_info:
            bridge.connect(profile, "")
        assert exc_info.value.code == "identities_only_no_identity"
        assert bad_blob not in srv.offered_blobs


def test_identities_only_no_allows_agent_fallback_and_avoids_duplicates(tmp_path, monkeypatch):
    first_path, _first_pkey, _first_blob = _generate_ed25519(tmp_path / "id_first", passphrase=b"p1")
    _second_path, second_pkey, second_blob = _generate_ed25519(tmp_path / "id_second", passphrase=b"p2")

    _patch_agent(monkeypatch, [_FakeAgentKey(second_pkey)])

    with _LocalSshServer(tmp_path, allowed_blobs={second_blob}) as srv:
        bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)
        profile = _make_profile(srv.port, key_path=str(first_path), identities_only=False)
        bridge.connect(profile, "")
        assert bridge.connected
        assert srv.offered_blobs.count(second_blob) == 1
        bridge.disconnect()


def test_encrypted_rsa_openssh_and_legacy_pem_and_missing_or_mismatched_pub(tmp_path, monkeypatch):
    # 1. OpenSSH encrypted ED25519 with MISSING .pub -> still matches via embedded pubkey!
    ed_nopub, ed_pkey, ed_blob = _generate_ed25519(tmp_path / "id_ed_nopub", passphrase=b"edpass", write_pub=False)
    assert extract_key_identity(str(ed_nopub)).pubkey_blob == ed_blob

    # 2. OpenSSH encrypted ED25519 with MISMATCHED .pub -> still matches true private key and sets pub_mismatch=True!
    ed_badpub, ed2_pkey, ed2_blob = _generate_ed25519(tmp_path / "id_ed_badpub", passphrase=b"edpass2", write_pub=True)
    Path(str(ed_badpub) + ".pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAInvalidCorruptData user@x\n", encoding="utf-8")
    ident_badpub = extract_key_identity(str(ed_badpub))
    assert ident_badpub.pubkey_blob == ed2_blob
    assert ident_badpub.pub_mismatch is True

    # 3. Encrypted RSA (OpenSSH format) without .pub -> matches via embedded pubkey!
    rsa_ossh, rsa_ossh_pkey, rsa_ossh_blob = _generate_rsa(tmp_path / "id_rsa_ossh", passphrase=b"rsapass", legacy_pem=False, write_pub=False)
    assert extract_key_identity(str(rsa_ossh)).pubkey_blob == rsa_ossh_blob

    # 4. Encrypted legacy PEM RSA with valid .pub -> matches via .pub!
    rsa_pem, rsa_pem_pkey, rsa_pem_blob = _generate_rsa(tmp_path / "id_rsa_pem", passphrase=b"pempass", legacy_pem=True, write_pub=True)
    assert extract_key_identity(str(rsa_pem)).pubkey_blob == rsa_pem_blob

    # 5. Encrypted legacy PEM RSA with MISSING .pub -> pubkey_blob is None; IdentitiesOnly=yes must NOT guess!
    rsa_pem_nopub, _p, rsa_pem_nopub_blob = _generate_rsa(tmp_path / "id_rsa_pem_nopub", passphrase=b"pempass2", legacy_pem=True, write_pub=False)
    assert extract_key_identity(str(rsa_pem_nopub)).pubkey_blob is None

    _patch_agent(
        monkeypatch,
        [
            _FakeAgentKey(ed_pkey),
            _FakeAgentKey(ed2_pkey),
            _FakeAgentKey(rsa_ossh_pkey),
            _FakeAgentKey(rsa_pem_pkey),
        ],
    )

    with _LocalSshServer(
        tmp_path,
        allowed_blobs={ed_blob, ed2_blob, rsa_ossh_blob, rsa_pem_blob, rsa_pem_nopub_blob},
    ) as srv:
        bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)
        for key_path in (ed_nopub, ed_badpub, rsa_ossh, rsa_pem):
            bridge.connect(_make_profile(srv.port, key_path=str(key_path), identities_only=True), "")
            assert bridge.connected
            bridge.disconnect()

        # Legacy encrypted PEM without .pub cannot be matched -> fails safely under IdentitiesOnly=yes!
        with pytest.raises(SshAuthError) as exc_info:
            bridge.connect(_make_profile(srv.port, key_path=str(rsa_pem_nopub), identities_only=True), "")
        assert exc_info.value.code == "agent_no_matching_identity"


def test_multiple_identity_files_unencrypted_key_password_and_server_rejection(tmp_path, monkeypatch):
    missing_path = str(tmp_path / "does_not_exist")
    enc_path, enc_pkey, enc_blob = _generate_ed25519(tmp_path / "id_second", passphrase=b"sec2")
    unenc_path, _unenc_pkey, unenc_blob = _generate_ed25519(tmp_path / "id_unenc", passphrase=None)

    _patch_agent(monkeypatch, [_FakeAgentKey(enc_pkey)])

    with _LocalSshServer(tmp_path, allowed_blobs={enc_blob, unenc_blob}, allowed_password="pw-ok") as srv:
        bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)

        # Multiple IdentityFiles: first missing, second matched in Agent!
        multi_prof = _make_profile(
            srv.port,
            key_path=str(enc_path),
            identity_files=[missing_path, str(enc_path)],
            identities_only=True,
        )
        bridge.connect(multi_prof, "")
        assert bridge.connected
        bridge.disconnect()

        # Unencrypted key without Agent succeeds with empty passphrase.
        _patch_agent(monkeypatch, [], available=False)
        bridge.connect(_make_profile(srv.port, key_path=str(unenc_path), identities_only=True), "")
        assert bridge.connected
        bridge.disconnect()

        # Password auth still works.
        bridge.connect(_make_profile(srv.port, auth="密码登录", key_path="", identities_only=False), "pw-ok")
        assert bridge.connected
        bridge.disconnect()

    # Server rejects matching Agent key -> pubkey_rejected (NOT "Private key file is encrypted"!).
    _patch_agent(monkeypatch, [_FakeAgentKey(enc_pkey)])
    with _LocalSshServer(tmp_path, allowed_blobs=set()) as srv:
        bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)
        with pytest.raises(SshAuthError) as exc_info:
            bridge.connect(_make_profile(srv.port, key_path=str(enc_path), identities_only=True), "")
        assert exc_info.value.code == "pubkey_rejected"
        assert "encrypted" not in str(exc_info.value).lower()


def test_multi_profile_isolation_network_reconnect_engine_restart_and_host_key(tmp_path, monkeypatch):
    key_a, pkey_a, blob_a = _generate_ed25519(tmp_path / "id_a", passphrase=b"pass-a")
    key_b, pkey_b, blob_b = _generate_ed25519(tmp_path / "id_b", passphrase=b"pass-b")
    _patch_agent(monkeypatch, [_FakeAgentKey(pkey_a), _FakeAgentKey(pkey_b)])

    with _LocalSshServer(tmp_path, allowed_blobs={blob_a}) as srv_a, _LocalSshServer(
        tmp_path, allowed_blobs={blob_b}
    ) as srv_b:
        # Profile A only offers key_a; Profile B only offers key_b!
        engine1 = Engine(tmp_path)
        prof_a = _make_profile(srv_a.port, name="srv-a", key_path=str(key_a), identities_only=True)
        prof_b = _make_profile(srv_b.port, name="srv-b", key_path=str(key_b), identities_only=True)
        engine1.save_profile({"profile": prof_a.__dict__})
        engine1.save_profile({"profile": prof_b.__dict__})

        bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)
        bridge.connect(prof_a, "")
        assert bridge.connected
        assert blob_a in srv_a.offered_blobs and blob_b not in srv_a.offered_blobs

        # Simulate network drop -> automatic reconnect via _recover with empty passphrase!
        bridge.reconnecting = True
        bridge._drop_connection()
        monkeypatch.setattr("bridge.RECONNECT_DELAYS", (0.05,))
        stop_ev = threading.Event()
        bridge.stop = stop_ev
        assert bridge._recover(stop_ev, restore_proxy=False) is True
        assert bridge.connected
        bridge.disconnect()

        # Profile B connects cleanly with only blob_b offered.
        bridge.connect(prof_b, "")
        assert bridge.connected
        assert blob_b in srv_b.offered_blobs and blob_a not in srv_b.offered_blobs
        bridge.disconnect()

        # Engine restart / full app restart simulation: reload profiles.json and connect with secret="".
        engine2 = Engine(tmp_path)
        reloaded_a = next(p for p in engine2.profiles if p.name == "srv-a")
        snap = engine2.snapshot()
        assert snap["profileSyncStatuses"][reloaded_a.id]["authStatus"]["status"] == "agent_matched"
        assert snap["profileSyncStatuses"][reloaded_a.id]["authStatus"]["passphraseOptional"] is True
        bridge2 = Bridge(lambda *_: None, lambda *_: True, tmp_path)
        bridge2.connect(reloaded_a, "")
        assert bridge2.connected
        bridge2.disconnect()

        # Host Key mismatch must raise BadHostKeyException (never misclassified as passphrase error).
        srv_a.host_key = paramiko.RSAKey.generate(2048)
        with pytest.raises(paramiko.BadHostKeyException):
            bridge2.connect(reloaded_a, "")


def test_agent_socket_missing_non_socket_and_macos_launchctl_ownership(tmp_path, monkeypatch):
    if sys.platform == "win32":
        # Test validation helper directly on Windows with mocked stat/uid.
        fake_file = tmp_path / "not_a_socket"
        fake_file.write_text("plain file", encoding="utf-8")
        ok, reason = ssh_auth._validate_unix_socket(str(fake_file))
        assert not ok and "socket" in (reason or "").lower()

        ok2, reason2 = ssh_auth._validate_unix_socket(str(tmp_path / "missing.sock"))
        assert not ok2 and reason2
        return

    # POSIX: missing socket
    monkeypatch.setenv("SSH_AUTH_SOCK", str(tmp_path / "missing.sock"))
    monkeypatch.setattr(ssh_auth, "_query_macos_launchctl_sock", lambda timeout=2.0: None)
    with open_ssh_agent() as sess:
        assert not sess.available

    # POSIX: regular file instead of socket
    regular = tmp_path / "regular_file"
    regular.write_text("not a socket", encoding="utf-8")
    monkeypatch.setenv("SSH_AUTH_SOCK", str(regular))
    with open_ssh_agent() as sess:
        assert not sess.available
        assert "socket" in (sess.error or "").lower()

    # Ownership check rejects socket owned by another UID.
    fake_stat = os.stat_result((stat.S_IFSOCK | 0o600, 0, 0, 1, os.getuid() + 999, 0, 0, 0, 0, 0))
    monkeypatch.setattr(os, "stat", lambda _p: fake_stat)
    ok, reason = ssh_auth._validate_unix_socket("/tmp/other-user.sock")
    assert not ok
    assert "another user" in (reason or "").lower()


@pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("ssh-agent") or not shutil.which("ssh-add"),
    reason="Real ssh-agent integration test runs on macOS and Linux runners",
)
def test_real_ssh_agent_encrypted_ed25519_identities_only(tmp_path, monkeypatch):
    """End-to-end integration test with REAL ssh-agent + REAL ssh-add + encrypted ED25519."""
    good_path, _good_pkey, good_blob = _generate_ed25519(tmp_path / "id_ed25519_real", passphrase=b"real-pass-42")
    bad_path, _bad_pkey, bad_blob = _generate_ed25519(tmp_path / "id_ed25519_unauth", passphrase=b"other-pass-42")

    # macOS/BSD limits AF_UNIX sun_path to 104 bytes; pytest's tmp_path under
    # /private/var/folders/... exceeds that limit, so place the socket in /tmp.
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="spb-ag-") as sock_dir:
        sock_path = Path(sock_dir) / "a.sock"
        agent_proc = subprocess.Popen(
            ["ssh-agent", "-D", "-a", str(sock_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            for _ in range(50):
                if sock_path.exists():
                    break
                if agent_proc.poll() is not None:
                    break
                time.sleep(0.05)
            assert sock_path.exists(), f"Temporary ssh-agent did not create socket (rc={agent_proc.poll()}, stderr={agent_proc.stderr.read() if agent_proc.poll() is not None else ''})"

            askpass = tmp_path / "askpass.sh"
            askpass.write_text("#!/bin/sh\nprintf '%s\\n' \"$TEST_KEY_PASS\"\n", encoding="utf-8")
            os.chmod(askpass, 0o700)

            for key_file, pwd in ((bad_path, "other-pass-42"), (good_path, "real-pass-42")):
                env = os.environ | {
                    "SSH_AUTH_SOCK": str(sock_path),
                    "SSH_ASKPASS": str(askpass),
                    "SSH_ASKPASS_REQUIRE": "force",
                    "DISPLAY": ":0",
                    "TEST_KEY_PASS": pwd,
                }
                res = subprocess.run(
                    ["ssh-add", str(key_file)],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert res.returncode == 0, f"ssh-add failed: {res.stderr}"

            monkeypatch.setenv("SSH_AUTH_SOCK", str(sock_path))

            with _LocalSshServer(tmp_path, allowed_blobs={good_blob}) as srv:
                bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)
                profile = _make_profile(srv.port, key_path=str(good_path), identities_only=True)
                bridge.connect(profile, "")
                assert bridge.connected
                assert good_blob in srv.offered_blobs
                assert bad_blob not in srv.offered_blobs
                bridge.disconnect()
        finally:
            agent_proc.terminate()
            try:
                agent_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                agent_proc.kill()
