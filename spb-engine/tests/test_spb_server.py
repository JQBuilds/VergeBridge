import json
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from spb_server import ENGINE_VERSION, Engine, Server


TOKEN = "test-token"
PROFILE = {"name": "Example", "host": "example.test", "username": "alice"}


@pytest.fixture
def api(tmp_path):
    engine = Engine(tmp_path)
    with Server(TOKEN, engine) as server:
        serve = threading.Thread(target=server.serve_forever, daemon=True)
        ticker = threading.Thread(target=engine.ticker, daemon=True)
        serve.start()
        ticker.start()
        opener = build_opener(ProxyHandler({}))

        def call(path, body=None, token=TOKEN):
            headers = {"X-SPB-Token": token} if token is not None else {}
            if body is not None:
                headers["Content-Type"] = "application/json"
            request = Request(f"http://127.0.0.1:{server.server_port}{path}", headers=headers,
                              data=json.dumps(body).encode() if body is not None else None)
            try:
                response = opener.open(request, timeout=3)
            except HTTPError as exc:
                response = exc
            with response:
                return response.code, json.load(response)

        yield call, engine
        server.stop()
        assert engine.finished.wait(3)
        serve.join(3)
        ticker.join(3)


def wait_for_state(call, predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, state = call("/state")
        assert status == 200
        if predicate(state):
            return state
        time.sleep(0.03)
    pytest.fail(f"Expected state was not observed: {state}")


def test_health_and_state_require_token(api):
    call, _ = api
    for path in ("/health", "/state"):
        assert call(path, token=None)[0] == 401
        assert call(path, token="bad")[0] == 401
    assert call("/settings", {"autoSyncMixedPort": False}, token="bad")[0] == 401
    code, health = call("/health")
    assert code == 200
    assert health["ok"] is True
    assert health["version"] == ENGINE_VERSION
    assert health["protocol"] == 2
    assert health["stopping"] is False
    code, state = call("/state")
    assert code == 200
    assert state["state"] == "disconnected"
    assert state["profiles"] == []
    assert state["pendingHostKey"] is None
    assert state["globalSettings"] == {"autoSyncMixedPort": True}


def test_profile_save_update_delete(api, tmp_path):
    call, _ = api
    assert call("/profiles/save", {"host": ""})[0] == 400
    code, result = call("/profiles/save", {"profile": PROFILE})
    assert code == 200
    profile = result["profile"]
    assert profile["id"]
    updated = {**profile, "name": "Updated"}
    assert call("/profiles/save", updated) == (200, {"profile": updated, "profiles": [updated]})
    assert Engine(tmp_path).snapshot()["profiles"] == [updated]
    assert call("/profiles/delete", {"id": profile["id"]}) == (200, {"profiles": []})
    assert Engine(tmp_path).snapshot()["profiles"] == []


def test_import_skips_duplicates_and_jump_hosts(api, tmp_path):
    call, _ = api
    assert call("/profiles/save", PROFILE)[0] == 200
    config = tmp_path / "ssh-config"
    config.write_text(
        "Host duplicate\n  HostName example.test\n  User alice\n"
        "Host new\n  HostName new.test\n  User bob\n  Port 2222\n"
        "Host jump\n  ProxyJump duplicate\n",
        encoding="utf-8",
    )
    code, imported = call("/profiles/import", {"path": str(config)})
    assert code == 200
    assert [profile["name"] for profile in imported["added"]] == ["new"]
    assert [profile["name"] for profile in imported["duplicates"]] == ["duplicate"]
    assert imported["skipped"] == ["jump"]
    assert len(imported["profiles"]) == 2
    assert Engine(tmp_path).snapshot()["profiles"] == imported["profiles"]


def test_settings_persist(api, tmp_path):
    call, _ = api
    assert call("/settings", {"autoSyncMixedPort": "false"})[0] == 400
    settings = {"autoSyncMixedPort": False}
    assert call("/settings", settings) == (200, {"globalSettings": settings})
    assert json.loads((tmp_path / "reverse-proxy-settings.json").read_text()) == settings
    assert Engine(tmp_path).snapshot()["globalSettings"] == settings


def test_local_probe(api):
    call, _ = api
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        target = dict(zip(("host", "port"), listener.getsockname()))
        assert call("/probe-local", target) == (200, {"reachable": True, "localState": "reachable"})
        assert call("/state")[1]["localState"] == "reachable"
    assert call("/probe-local", target) == (200, {"reachable": False, "localState": "unreachable"})
    assert call("/state")[1]["localState"] == "unreachable"


@pytest.mark.parametrize("accept", [True, False])
def test_host_key_handshake(api, monkeypatch, accept):
    call, engine = api

    def connect(profile, secret):
        assert profile.host == "example.test"
        assert secret == "session secret"
        if not engine.bridge.confirm_host(profile.host, "ssh-ed25519", "SHA256:example"):
            raise RuntimeError("Host key rejected")
        engine.bridge.emit("state", "connected")

    monkeypatch.setattr(engine.bridge, "connect", connect)
    _, saved = call("/profiles/save", PROFILE)
    profile_id = saved["profile"]["id"]
    assert call("/connect", {"profileId": profile_id, "secret": "session secret"}) == (200, {"ok": True})
    state = wait_for_state(call, lambda state: state["pendingHostKey"] is not None)
    pending = state["pendingHostKey"]
    request_id = pending.pop("requestId")
    assert pending == {"hostname": "example.test", "algorithm": "ssh-ed25519", "fingerprint": "SHA256:example"}
    assert state["activity"] == "connect"
    assert call("/profiles/delete", {"id": profile_id})[0] == 409
    assert call("/hostkey/respond", {"requestId": "stale", "accept": True})[0] == 409
    assert call("/hostkey/respond", {"requestId": request_id, "accept": accept}) == (200, {"ok": True})
    state = wait_for_state(call, lambda state: state["activity"] is None)
    assert state["state"] == ("connected" if accept else "disconnected")
    assert state["error"] == (None if accept else "Host key rejected")
    assert state["pendingHostKey"] is None


def test_shutdown_releases_pending_host_key(api, monkeypatch):
    call, engine = api
    accepted = []
    disconnected = threading.Event()

    def connect(_profile, _secret):
        accepted.append(engine.bridge.confirm_host("example.test", "ssh-ed25519", "SHA256:example"))

    monkeypatch.setattr(engine.bridge, "connect", connect)
    monkeypatch.setattr(engine.bridge, "disconnect", disconnected.set)
    assert call("/connect", {"profile": PROFILE})[0] == 200
    wait_for_state(call, lambda state: state["pendingHostKey"] is not None)
    assert call("/shutdown", {}) == (200, {"ok": True})
    assert engine.finished.wait(3)
    assert disconnected.is_set()
    assert accepted == [False]


def test_ticker_reports_speed_relays_and_history(api):
    call, engine = api
    engine.bridge.emit("state", "enabled")
    engine.bridge.bytes_up = 6000
    engine.bridge.bytes_down = 3000
    engine.bridge.active_relays = 2
    state = wait_for_state(call, lambda state: state["upBps"] > 0)
    assert (state["bytesUp"], state["bytesDown"], state["activeRelays"]) == (6000, 3000, 2)
    assert state["upBps"] > state["downBps"] > 0
    assert state["upBps"] == pytest.approx(state["downBps"] * 2, rel=0.1)
    assert state["history30s"][-1] == {"up": state["upBps"], "down": state["downBps"]}
    assert wait_for_state(call, lambda state: state["upBps"] == 0)["uptimeSec"] >= 1


def test_shutdown_is_bounded_when_activity_hangs(tmp_path):
    engine = Engine(tmp_path)
    started = threading.Event()
    release = threading.Event()

    def hanging_connect(_profile, _secret):
        started.set()
        release.wait(10)

    engine.bridge.connect = hanging_connect
    engine.action("connect", lambda: engine.bridge.connect(None, ""), background=True, profile=type("P", (), {"id": "p1", "remote_port": 17890, "proxy_host": "127.0.0.1", "proxy_port": 7890})())
    assert started.wait(2)

    t0 = time.monotonic()
    engine.shutdown(lambda: None, activity_timeout=0.3, disconnect_timeout=0.3)
    elapsed = time.monotonic() - t0
    assert engine.finished.is_set()
    assert elapsed < 2.0, f"Shutdown must be bounded, took {elapsed:.2f}s"
    # Duplicate shutdown must be idempotent and immediate
    engine.shutdown(lambda: None, activity_timeout=0.3, disconnect_timeout=0.3)
    release.set()


def test_ide_restart_requires_explicit_confirmation(api):
    call, _ = api
    assert call("/ide/restart", {"target": "antigravity_hub"})[0] == 400
    assert call("/ide/restart", {"target": "antigravity_hub", "confirm": False})[0] == 400


def test_diagnostics_endpoint_when_disconnected(api):
    call, _ = api
    code, report = call("/diagnostics/run", {"includeOauthCheck": False})
    assert code == 200
    assert report["connected"] is False
    assert report["engineVersion"] == ENGINE_VERSION
    ids = {item["id"] for item in report["checks"]}
    assert {"local_mixed_port", "engine_health", "ssh_connection"} <= ids
