"""Real packaged PyInstaller one-file executable tests for spb-engine.

Set SPB_ENGINE_BIN to the built spb-engine executable path to run these tests.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from spb_server import ENGINE_VERSION
from test_ssh_agent_auth import _LocalSshServer, _generate_ed25519

_RAW_ENGINE_BIN = os.environ.get("SPB_ENGINE_BIN", "")
ENGINE_BIN = str(Path(_RAW_ENGINE_BIN).resolve()) if _RAW_ENGINE_BIN else ""
pytestmark = pytest.mark.skipif(
    not ENGINE_BIN or not Path(ENGINE_BIN).is_file(),
    reason="Set SPB_ENGINE_BIN to a built spb-engine executable to run packaged tests",
)


def _http_json(port: int, path: str, token: str | None, body: dict | None = None):
    opener = build_opener(ProxyHandler({}))
    headers = {}
    if token is not None:
        headers["X-SPB-Token"] = token
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = Request(f"http://127.0.0.1:{port}{path}", headers=headers, data=data)
    try:
        resp = opener.open(req, timeout=5)
    except HTTPError as exc:
        resp = exc
    with resp:
        return resp.code, json.load(resp)


def _spawn_packaged(token: str, cwd: Path | None = None, env_override: dict | None = None):
    env = env_override if env_override is not None else dict(os.environ)
    env["SPB_TOKEN"] = token
    proc = subprocess.Popen(
        [ENGINE_BIN],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd) if cwd else None,
        env=env,
        text=True,
    )
    line = proc.stdout.readline()
    assert line, f"No handshake line; stderr={proc.stderr.read()}"
    hs = json.loads(line)
    assert hs["port"] > 0
    assert hs["version"] == ENGINE_VERSION
    return proc, hs


def test_packaged_handshake_auth_health_state_and_shutdown(tmp_path):
    token = "packaged-test-token-1234"
    proc, hs = _spawn_packaged(token, cwd=tmp_path)
    try:
        port = hs["port"]
        # Unauthorized requests rejected
        assert _http_json(port, "/health", None)[0] == 401
        assert _http_json(port, "/state", "wrong")[0] == 401

        code, health = _http_json(port, "/health", token)
        assert code == 200
        assert health["ok"] is True
        assert health["version"] == ENGINE_VERSION

        code, state = _http_json(port, "/state", token)
        assert code == 200
        assert state["state"] == "disconnected"
        assert state["engineVersion"] == ENGINE_VERSION

        code, diag = _http_json(port, "/diagnostics/run", token, {"includeOauthCheck": False})
        assert code == 200
        assert diag["engineVersion"] == ENGINE_VERSION
        assert any(c["id"] == "engine_health" and c["status"] == "pass" for c in diag["checks"])

        code, shut = _http_json(port, "/shutdown", token, {})
        assert code == 200
        assert shut == {"ok": True}
        assert proc.wait(timeout=8) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_packaged_stdin_eof_triggers_clean_exit(tmp_path):
    token = "packaged-eof-token"
    proc, hs = _spawn_packaged(token, cwd=tmp_path)
    try:
        assert _http_json(hs["port"], "/health", token)[0] == 200
        proc.stdin.close()
        assert proc.wait(timeout=8) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_packaged_20_consecutive_restarts(tmp_path):
    for idx in range(20):
        token = f"packaged-restart-{idx}"
        proc, hs = _spawn_packaged(token, cwd=tmp_path)
        try:
            code, health = _http_json(hs["port"], "/health", token)
            assert code == 200 and health["ok"] is True, f"cycle {idx} health failed"
            code, state = _http_json(hs["port"], "/state", token)
            assert code == 200 and state["state"] == "disconnected", f"cycle {idx} state failed"
            code, _ = _http_json(hs["port"], "/shutdown", token, {})
            assert code == 200
            assert proc.wait(timeout=10) == 0, f"cycle {idx} did not exit cleanly"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_packaged_launch_from_root_and_minimal_env():
    root_cwd = Path("/") if sys.platform != "win32" else Path(os.environ.get("SystemDrive", "C:") + "\\")
    keep = {"PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"}
    minimal_env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    token = "packaged-minimal-env"
    proc, hs = _spawn_packaged(token, cwd=root_cwd, env_override=minimal_env)
    try:
        code, health = _http_json(hs["port"], "/health", token)
        assert code == 200 and health["ok"] is True
        _http_json(hs["port"], "/shutdown", token, {})
        assert proc.wait(timeout=8) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


@pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("ssh-agent") or not shutil.which("ssh-add"),
    reason="Real ssh-agent packaged engine test runs on macOS and Linux runners",
)
def test_packaged_ssh_agent_identities_only_encrypted_ed25519(tmp_path):
    """Verify the ACTUAL packaged spb-engine binary authenticates using real ssh-agent + encrypted ED25519 + IdentitiesOnly=yes."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    good_path, _good_pkey, good_blob = _generate_ed25519(
        fake_home / ".ssh" / "id_ed25519",
        passphrase=b"packaged-secret-1",
    )
    bad_path, _bad_pkey, bad_blob = _generate_ed25519(
        fake_home / ".ssh" / "id_ed25519_unauth",
        passphrase=b"packaged-secret-2",
    )

    # macOS/BSD limits AF_UNIX sun_path to 104 bytes; place temporary socket in /tmp.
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

            for key_file, pwd in ((bad_path, "packaged-secret-2"), (good_path, "packaged-secret-1")):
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

            def _wait_connect(port: int, token: str):
                deadline = time.monotonic() + 12.0
                while time.monotonic() < deadline:
                    code, st = _http_json(port, "/state", token)
                    assert code == 200
                    if st.get("pendingHostKey"):
                        req_id = st["pendingHostKey"]["requestId"]
                        assert _http_json(port, "/hostkey/respond", token, {"requestId": req_id, "accept": True})[0] == 200
                    if st["activity"] is None and st["state"] in ("connected", "disconnected"):
                        return st
                    time.sleep(0.05)
                pytest.fail("Packaged engine did not finish connect in time")

            with _LocalSshServer(tmp_path, allowed_blobs={good_blob}) as srv:
                env = dict(os.environ)
                env["HOME"] = str(fake_home)
                env["XDG_CONFIG_HOME"] = str(fake_home / ".config")
                env["SSH_AUTH_SOCK"] = str(sock_path)

                # First run: save profile, connect with empty passphrase, disconnect, reconnect!
                token1 = "packaged-agent-token-1"
                proc1, hs1 = _spawn_packaged(token1, cwd=tmp_path, env_override=env)
                try:
                    port = hs1["port"]
                    code, saved = _http_json(
                        port,
                        "/profiles/save",
                        token1,
                        {
                            "profile": {
                                "name": "mac-agent-srv",
                                "host": "127.0.0.1",
                                "port": srv.port,
                                "username": "testuser",
                                "auth": "SSH 密钥 / Agent",
                                "key_path": str(good_path),
                                "identity_files": [str(good_path)],
                                "identities_only": True,
                                "config_source": "ssh_config",
                                "ssh_host_alias": "mac-agent-srv",
                            }
                        },
                    )
                    assert code == 200
                    profile_id = saved["profile"]["id"]

                    # Connect #1 (empty secret)
                    assert _http_json(port, "/connect", token1, {"profileId": profile_id, "secret": ""})[0] == 200
                    st = _wait_connect(port, token1)
                    assert st["state"] == "connected", f"Connect #1 failed: {st.get('error')}"
                    assert good_blob in srv.offered_blobs
                    assert bad_blob not in srv.offered_blobs

                    # Disconnect & Connect #2 (empty secret)
                    assert _http_json(port, "/disconnect", token1, {})[0] == 200
                    st_disc = _wait_connect(port, token1)
                    assert st_disc["state"] == "disconnected"

                    assert _http_json(port, "/connect", token1, {"profileId": profile_id, "secret": ""})[0] == 200
                    st2 = _wait_connect(port, token1)
                    assert st2["state"] == "connected", f"Connect #2 failed: {st2.get('error')}"
                    assert bad_blob not in srv.offered_blobs

                    assert _http_json(port, "/shutdown", token1, {})[0] == 200
                    assert proc1.wait(timeout=10) == 0
                finally:
                    if proc1.poll() is None:
                        proc1.kill()
                        proc1.wait(timeout=5)

                # Second run (Engine restart): reconnect with empty secret without re-confirming host key!
                token2 = "packaged-agent-token-2"
                proc2, hs2 = _spawn_packaged(token2, cwd=tmp_path, env_override=env)
                try:
                    port2 = hs2["port"]
                    code, st_init = _http_json(port2, "/state", token2)
                    assert code == 200
                    reloaded_id = st_init["profiles"][0]["id"]
                    assert st_init["profileSyncStatuses"][reloaded_id]["authStatus"]["status"] == "agent_matched"
                    assert _http_json(port2, "/connect", token2, {"profileId": reloaded_id, "secret": ""})[0] == 200
                    st3 = _wait_connect(port2, token2)
                    assert st3["state"] == "connected", f"Connect after restart failed: {st3.get('error')}"
                    assert bad_blob not in srv.offered_blobs
                    assert _http_json(port2, "/shutdown", token2, {})[0] == 200
                    assert proc2.wait(timeout=10) == 0
                finally:
                    if proc2.poll() is None:
                        proc2.kill()
                        proc2.wait(timeout=5)
        finally:
            agent_proc.terminate()
            try:
                agent_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                agent_proc.kill()
