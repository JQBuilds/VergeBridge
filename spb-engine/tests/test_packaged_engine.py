"""Real packaged PyInstaller one-file executable tests for spb-engine.

Set SPB_ENGINE_BIN to the built spb-engine executable path to run these tests.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from spb_server import ENGINE_VERSION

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
