import json
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from spb_server import Engine, Server
from ssh_config_sync import parse_ssh_config


TOKEN = "test-token"
FAKE_OPENSSH_PRIVATE_KEY = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
    "-----END OPENSSH PRIVATE KEY-----\n"
)


def _make_key(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FAKE_OPENSSH_PRIVATE_KEY, encoding="utf-8")
    return path


@pytest.fixture
def api(tmp_path):
    engine = Engine(tmp_path)
    engine.default_ssh_config_path = tmp_path / "ssh" / "config"
    with Server(TOKEN, engine) as server:
        serve = threading.Thread(target=server.serve_forever, daemon=True)
        serve.start()
        opener = build_opener(ProxyHandler({}))

        def call(path, body=None, token=TOKEN):
            headers = {"X-SPB-Token": token} if token is not None else {}
            if body is not None:
                headers["Content-Type"] = "application/json"
            request = Request(
                f"http://127.0.0.1:{server.server_port}{path}",
                headers=headers,
                data=json.dumps(body).encode() if body is not None else None,
            )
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


def _wait_idle(call, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code, state = call("/state")
        assert code == 200
        if state["activity"] is None:
            return state
        time.sleep(0.02)
    pytest.fail("Engine did not become idle in time")


def test_parse_ssh_config_never_calls_blocking_getfqdn(tmp_path, monkeypatch):
    """Regression: Paramiko's default _tokenize evaluates str(LazyFqdn) -> socket.getfqdn(),
    which can stall 75s per host on macOS without reverse DNS."""
    import socket as stdlib_socket
    import paramiko.config as paramiko_config

    def forbidden_getfqdn(*_args, **_kwargs):
        raise AssertionError("parse_ssh_config must never call blocking socket.getfqdn()")

    monkeypatch.setattr(stdlib_socket, "getfqdn", forbidden_getfqdn)
    monkeypatch.setattr(paramiko_config.socket, "getfqdn", forbidden_getfqdn)

    ssh_dir = tmp_path / "ssh"
    key = _make_key(ssh_dir / "id_ed25519")
    cfg = ssh_dir / "config"
    cfg.write_text(
        f"Host mac-test\n"
        f"  HostName 10.50.0.1\n"
        f"  User dev\n"
        f"  Port 2222\n"
        f"  IdentityFile {key}\n"
        f"  IdentityFile ~/.ssh/id_%r_%h\n",
        encoding="utf-8",
    )

    parsed = parse_ssh_config(cfg)
    assert parsed.error is None
    entry = parsed.hosts["mac-test"]
    assert entry.effective_key_path == str(key)
    assert any("id_dev_10.50.0.1" in item for item in entry.identity_files)


def test_parse_ssh_config_include_wildcards_multi_identity_and_safety(tmp_path):
    ssh_dir = tmp_path / "ssh"
    conf_d = ssh_dir / "conf.d"
    conf_d.mkdir(parents=True)
    valid_key = _make_key(ssh_dir / "id_ed25519")
    missing_key = ssh_dir / "id_missing"
    marker = tmp_path / "must_not_exist"

    # Cyclic include should warn and not infinite-loop.
    (conf_d / "01-app.conf").write_text(
        f"Include ../config\n"
        f"Host web-prod\n"
        f"  HostName 10.20.30.40\n"
        f"  User deploy\n"
        f"  Port 2201\n"
        f"  IdentityFile {missing_key}\n"
        f"  IdentityFile {valid_key}\n"
        f"  IdentitiesOnly yes\n",
        encoding="utf-8",
    )
    cfg = ssh_dir / "config"
    cfg.write_text(
        f"Include conf.d/*.conf\n"
        f"Match exec \"touch {marker}\"\n"
        f"  User evil\n"
        f"Host jump-box\n"
        f"  HostName 10.20.30.50\n"
        f"  ProxyJump web-prod\n"
        f"Host *\n"
        f"  User defaultuser\n"
        f"  Port 2222\n",
        encoding="utf-8",
    )

    parsed = parse_ssh_config(cfg)
    assert parsed.error is None
    assert not marker.exists(), "Match exec must NEVER be executed"
    assert any("Match exec" in w for w in parsed.warnings)
    assert any("cyclic" in w.lower() for w in parsed.warnings)
    assert "jump-box" in parsed.skipped
    assert "web-prod" in parsed.hosts
    entry = parsed.hosts["web-prod"]
    assert entry.host == "10.20.30.40"
    assert entry.port == 2201
    assert entry.username == "deploy"
    assert entry.identities_only is True
    assert entry.effective_key_path == str(valid_key)
    assert list(entry.identity_files) == [str(missing_key), str(valid_key)]


def test_ssh_config_update_refresh_sync_and_reimport_no_duplicates(api, tmp_path):
    call, _ = api
    ssh_dir = tmp_path / "ssh"
    key_v1 = _make_key(ssh_dir / "id_v1")
    key_v2 = _make_key(ssh_dir / "id_v2")
    cfg = ssh_dir / "config"
    cfg.write_text(
        f"Host alpha\n  HostName 10.1.0.1\n  User alice\n  Port 8089\n  IdentityFile {key_v1}\n",
        encoding="utf-8",
    )

    code, imported = call("/profiles/import", {"path": str(cfg)})
    assert code == 200
    assert len(imported["added"]) == 1
    alpha = imported["added"][0]
    assert alpha["config_source"] == "ssh_config"
    assert alpha["ssh_host_alias"] == "alpha"

    # Customize non-SSH proxy settings to prove sync preserves them.
    _, saved = call(
        "/profiles/save",
        {"profile": {**alpha, "remote_port": 19999, "vscode_proxy": True}},
    )
    alpha_id = saved["profile"]["id"]

    # Update SSH config key + port.
    cfg.write_text(
        f"Host alpha\n  HostName 10.1.0.1\n  User alice\n  Port 8090\n  IdentityFile {key_v2}\n",
        encoding="utf-8",
    )

    code, refreshed = call("/ssh-config/refresh", {})
    assert code == 200
    status = refreshed["profileSyncStatuses"][alpha_id]
    assert status["syncState"] == "update_available"
    changed_fields = {c["field"] for c in status["changes"]}
    assert {"key_path", "port"}.issubset(changed_fields)

    # Re-importing must NOT create a duplicate; it returns updatable diffs.
    code, reimported = call("/profiles/import", {"path": str(cfg)})
    assert code == 200
    assert reimported["added"] == []
    assert len(reimported["updatable"]) == 1
    assert len(reimported["profiles"]) == 1

    # Sync profile and confirm proxy settings & ID preserved.
    code, synced = call("/ssh-config/sync", {"profileId": alpha_id})
    assert code == 200
    assert len(synced["updated"]) == 1
    updated_alpha = synced["profiles"][0]
    assert updated_alpha["id"] == alpha_id
    assert updated_alpha["key_path"] == str(key_v2)
    assert updated_alpha["port"] == 8090
    assert updated_alpha["remote_port"] == 19999
    assert updated_alpha["vscode_proxy"] is True


def test_preconnect_auto_sync_and_manual_override_protection(api, tmp_path, monkeypatch):
    call, engine = api
    ssh_dir = tmp_path / "ssh"
    key_v1 = _make_key(ssh_dir / "id_v1")
    key_v2 = _make_key(ssh_dir / "id_v2")
    key_manual = _make_key(ssh_dir / "id_manual")
    cfg = ssh_dir / "config"
    cfg.write_text(
        f"Host beta\n  HostName 10.2.0.1\n  User bob\n  Port 22\n  IdentityFile {key_v1}\n",
        encoding="utf-8",
    )

    _, imported = call("/profiles/import", {"path": str(cfg)})
    beta_id = imported["added"][0]["id"]

    # Update SSH config to key_v2 + port 2222; connect should auto-sync before connecting!
    cfg.write_text(
        f"Host beta\n  HostName 10.2.0.1\n  User bob\n  Port 2222\n  IdentityFile {key_v2}\n",
        encoding="utf-8",
    )

    seen = []

    def fake_connect(profile, _secret):
        seen.append((profile.port, profile.key_path))
        engine.bridge.emit("state", "disconnected")

    monkeypatch.setattr(engine.bridge, "connect", fake_connect)
    code, _ = call("/connect", {"profileId": beta_id})
    assert code == 200
    _wait_idle(call)
    assert seen == [(2222, str(key_v2))]
    assert Engine(tmp_path).profiles[0].key_path == str(key_v2)

    # Manually override key_path on linked profile -> protected from sync until clearOverrides=True.
    code, _ = call(
        "/profiles/patch",
        {
            "id": beta_id,
            "patch": {"key_path": str(key_manual)},
            "markManualOverride": True,
        },
    )
    assert code == 200

    code, sync_res = call("/ssh-config/sync", {"profileId": beta_id})
    assert code == 200
    assert len(sync_res["conflicts"]) == 1
    assert sync_res["profiles"][0]["key_path"] == str(key_manual)

    code, overwrite_res = call(
        "/ssh-config/sync",
        {"profileId": beta_id, "clearOverrides": True},
    )
    assert code == 200
    assert overwrite_res["profiles"][0]["key_path"] == str(key_v2)


def test_ssh_config_errors_keep_last_valid_profile_intact(api, tmp_path):
    call, _ = api
    ssh_dir = tmp_path / "ssh"
    key_v1 = _make_key(ssh_dir / "id_v1")
    cfg = ssh_dir / "config"
    cfg.write_text(
        f"Host gamma\n  HostName 10.3.0.1\n  User carol\n  Port 22\n  IdentityFile {key_v1}\n",
        encoding="utf-8",
    )

    _, imported = call("/profiles/import", {"path": str(cfg)})
    gamma_id = imported["added"][0]["id"]

    # 1. Host removed from config -> host_missing, profile intact.
    cfg.write_text("Host other\n  HostName 10.3.0.9\n", encoding="utf-8")
    _, res = call("/ssh-config/refresh", {})
    assert res["profileSyncStatuses"][gamma_id]["syncState"] == "host_missing"

    # 2. SSH Config deleted -> source_missing, profile intact.
    cfg.unlink()
    _, res = call("/ssh-config/refresh", {})
    assert res["profileSyncStatuses"][gamma_id]["syncState"] == "source_missing"
    assert Engine(tmp_path).profiles[0].key_path == str(key_v1)


def test_legacy_v112_three_server_migration_regression(tmp_path):
    """Reproduces the real 3-server v1.1.2 -> v1.2.0 legacy migration scenario."""
    ssh_dir = tmp_path / "ssh"
    new_key = _make_key(ssh_dir / "id_ed25519")
    missing_old_key = str(tmp_path / "old-keys" / "id_ed25519_legacy")
    cfg = ssh_dir / "config"
    cfg.write_text(
        f"Host server-a\n  HostName 10.99.0.10\n  User user-a\n  Port 8089\n  IdentityFile {new_key}\n\n"
        f"Host server-b\n  HostName 10.99.0.10\n  User user-b\n  Port 8086\n  IdentityFile {new_key}\n\n"
        f"Host server-c\n  HostName 10.99.0.10\n  User user-c\n  Port 8089\n  IdentityFile {new_key}\n",
        encoding="utf-8",
    )

    # Legacy v1.1.2 profiles.json (no config_source / ssh_host_alias fields):
    # server-a was manually fixed; server-b and server-c still point to missing old key.
    legacy_profiles = [
        {
            "id": "legacy-id-a",
            "name": "server-a",
            "host": "10.99.0.10",
            "port": 8089,
            "username": "user-a",
            "auth": "SSH 密钥 / Agent",
            "key_path": str(new_key),
            "proxy_host": "127.0.0.1",
            "proxy_port": 7897,
            "remote_port": 17890,
            "vscode_proxy": True,
            "smart_routing": True,
            "stable_relay": True,
            "direct_domains": "mirrors.tuna.tsinghua.edu.cn",
        },
        {
            "id": "legacy-id-b",
            "name": "server-b",
            "host": "10.99.0.10",
            "port": 8086,
            "username": "user-b",
            "auth": "SSH 密钥 / Agent",
            "key_path": missing_old_key,
            "proxy_host": "127.0.0.1",
            "proxy_port": 7897,
            "remote_port": 17891,
            "vscode_proxy": False,
            "smart_routing": True,
            "stable_relay": True,
            "direct_domains": "mirrors.tuna.tsinghua.edu.cn",
        },
        {
            "id": "legacy-id-c",
            "name": "server-c",
            "host": "10.99.0.10",
            "port": 8089,
            "username": "user-c",
            "auth": "SSH 密钥 / Agent",
            "key_path": missing_old_key,
            "proxy_host": "127.0.0.1",
            "proxy_port": 7897,
            "remote_port": 17892,
            "vscode_proxy": True,
            "smart_routing": True,
            "stable_relay": True,
            "direct_domains": "mirrors.tuna.tsinghua.edu.cn",
        },
    ]
    (tmp_path / "profiles.json").write_text(
        json.dumps(legacy_profiles, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    engine = Engine(tmp_path)
    engine.default_ssh_config_path = cfg
    snap = engine.snapshot()
    statuses = snap["profileSyncStatuses"]

    # server-b & server-c flagged as migration_available with missing key; server-a key is valid.
    assert statuses["legacy-id-a"]["keyStatus"]["status"] == "valid"
    assert statuses["legacy-id-b"]["syncState"] == "migration_available"
    assert statuses["legacy-id-b"]["keyStatus"]["status"] == "missing"
    assert statuses["legacy-id-c"]["syncState"] == "migration_available"
    assert statuses["legacy-id-c"]["keyStatus"]["status"] == "missing"

    # Batch sync upgrades all 3 profiles safely while preserving IDs and remote_port.
    result = engine.sync_ssh_config({"allLinked": True, "includeLegacy": True})
    assert len(result["failed"]) == 0
    assert len(result["updated"]) == 3

    # Verify across 3 consecutive restarts that all 3 retain new_key, ssh_config mode, and original IDs/ports.
    for _ in range(3):
        reloaded = Engine(tmp_path)
        reloaded.default_ssh_config_path = cfg
        by_id = {p.id: p for p in reloaded.profiles}
        assert set(by_id.keys()) == {"legacy-id-a", "legacy-id-b", "legacy-id-c"}
        assert by_id["legacy-id-a"].remote_port == 17890
        assert by_id["legacy-id-b"].remote_port == 17891
        assert by_id["legacy-id-c"].remote_port == 17892
        for pid, prof in by_id.items():
            assert prof.key_path == str(new_key)
            assert prof.config_source == "ssh_config"
            assert reloaded.snapshot()["profileSyncStatuses"][pid]["syncState"] == "in_sync"
            assert reloaded.snapshot()["profileSyncStatuses"][pid]["keyStatus"]["status"] == "valid"
