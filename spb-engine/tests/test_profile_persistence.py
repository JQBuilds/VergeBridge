import json
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import Bridge, Profile
from spb_server import Engine, Server


TOKEN = "test-token"
FAKE_OPENSSH_PRIVATE_KEY = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
    "-----END OPENSSH PRIVATE KEY-----\n"
)


def _make_key(path: Path, content: str = FAKE_OPENSSH_PRIVATE_KEY) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def api(tmp_path):
    engine = Engine(tmp_path)
    engine.default_ssh_config_path = tmp_path / "nonexistent-ssh-config"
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


def test_patch_key_path_persists_across_restarts_and_preserves_fields(api, tmp_path):
    call, _ = api
    old_key = _make_key(tmp_path / "keys-a" / "id_ed25519_old")
    new_key = _make_key(tmp_path / "keys-b" / "id_ed25519_new")

    code, saved = call(
        "/profiles/save",
        {
            "profile": {
                "name": "app-node",
                "host": "10.0.0.10",
                "port": 2222,
                "username": "dev",
                "auth": "SSH 密钥 / Agent",
                "key_path": str(old_key),
                "remote_port": 18890,
                "vscode_proxy": True,
                "smart_routing": False,
                "stable_relay": True,
                "direct_domains": "mirrors.example.org",
            }
        },
    )
    assert code == 200
    profile_id = saved["profile"]["id"]

    code, patched = call(
        "/profiles/patch",
        {"id": profile_id, "patch": {"key_path": str(new_key)}},
    )
    assert code == 200
    assert patched["profile"]["id"] == profile_id
    assert patched["profile"]["key_path"] == str(new_key)
    assert patched["profile"]["remote_port"] == 18890
    assert patched["profile"]["vscode_proxy"] is True
    assert patched["profile"]["smart_routing"] is False
    assert patched["profile"]["direct_domains"] == saved["profile"]["direct_domains"]
    assert patched["savedAt"] > 0

    reloaded = Engine(tmp_path)
    assert len(reloaded.profiles) == 1
    assert reloaded.profiles[0].id == profile_id
    assert reloaded.profiles[0].key_path == str(new_key)
    assert reloaded.profiles[0].remote_port == 18890
    assert reloaded.settings.get("lastKeyDirectory") == str(new_key.parent)


def test_connect_persists_updated_key_for_saved_profile_but_not_unsaved(
    api, tmp_path, monkeypatch
):
    call, engine = api
    old_key = _make_key(tmp_path / "old" / "id_ed25519")
    new_key = _make_key(tmp_path / "new" / "id_ed25519")

    connected_keys = []

    def fake_connect(profile, _secret):
        connected_keys.append(profile.key_path)
        engine.bridge.emit("state", "disconnected")

    monkeypatch.setattr(engine.bridge, "connect", fake_connect)

    # 1. Saved profile: updating key_path and calling /connect without Save persists it.
    _, saved = call(
        "/profiles/save",
        {
            "profile": {
                "name": "saved-server",
                "host": "10.0.0.11",
                "username": "alice",
                "auth": "SSH 密钥 / Agent",
                "key_path": str(old_key),
            }
        },
    )
    prof = saved["profile"]
    code, _ = call("/connect", {"profile": {**prof, "key_path": str(new_key)}})
    assert code == 200
    _wait_idle(call)
    assert connected_keys == [str(new_key)]

    reloaded = Engine(tmp_path)
    assert len(reloaded.profiles) == 1
    assert reloaded.profiles[0].key_path == str(new_key)

    # 2. Unsaved new profile: calling /connect does NOT auto-save into profiles.json.
    code, _ = call(
        "/connect",
        {
            "profile": {
                "id": "temp-unsaved-id",
                "name": "temp-server",
                "host": "10.0.0.99",
                "username": "bob",
                "auth": "SSH 密钥 / Agent",
                "key_path": str(new_key),
            }
        },
    )
    assert code == 200
    _wait_idle(call)
    assert len(Engine(tmp_path).profiles) == 1


def test_invalid_keys_rejected_without_clobbering_valid_key(api, tmp_path):
    call, _ = api
    valid_key = _make_key(tmp_path / "ssh" / "id_ed25519")
    pub_ext = _make_key(tmp_path / "ssh" / "id_ed25519.pub", "ssh-ed25519 AAAAC3Nza user@host\n")
    pub_body = _make_key(tmp_path / "ssh" / "disguised_pub", "ssh-ed25519 AAAAC3Nza user@host\n")
    random_txt = _make_key(tmp_path / "ssh" / "notes.txt", "hello world not a key\n")
    folder = tmp_path / "ssh"

    _, saved = call(
        "/profiles/save",
        {
            "profile": {
                "name": "guarded",
                "host": "10.0.0.12",
                "username": "alice",
                "auth": "SSH 密钥 / Agent",
                "key_path": str(valid_key),
            }
        },
    )
    profile_id = saved["profile"]["id"]

    for bad_path in (
        str(pub_ext),
        str(pub_body),
        str(random_txt),
        str(folder),
        str(tmp_path / "ssh" / "does_not_exist"),
    ):
        code, body = call(
            "/profiles/patch",
            {"id": profile_id, "patch": {"key_path": bad_path}},
        )
        assert code == 400, f"Expected 400 for {bad_path}, got {code}: {body}"

    reloaded = Engine(tmp_path)
    assert reloaded.profiles[0].key_path == str(valid_key)


def test_empty_key_path_enables_ssh_agent_mode(api, tmp_path, monkeypatch):
    call, _ = api
    valid_key = _make_key(tmp_path / "ssh" / "id_ed25519")
    _, saved = call(
        "/profiles/save",
        {
            "profile": {
                "name": "agent-host",
                "host": "10.0.0.13",
                "username": "alice",
                "auth": "SSH 密钥 / Agent",
                "key_path": str(valid_key),
            }
        },
    )
    profile_id = saved["profile"]["id"]
    code, patched = call(
        "/profiles/patch",
        {"id": profile_id, "patch": {"key_path": ""}},
    )
    assert code == 200
    assert patched["profile"]["key_path"] == ""

    captured = {}

    class FakeClient:
        def load_system_host_keys(self, *_):
            pass

        def load_host_keys(self, *_):
            pass

        def set_missing_host_key_policy(self, *_):
            pass

        def connect(self, **kwargs):
            captured.update(kwargs)
            raise RuntimeError("stop-after-capture")

        def close(self):
            pass

    monkeypatch.setattr("bridge.paramiko.SSHClient", FakeClient)
    bridge = Bridge(lambda *_: None, lambda *_: True, tmp_path)
    bridge.profile = Profile(**patched["profile"])
    with pytest.raises(RuntimeError, match="stop-after-capture"):
        bridge._open_connection()

    strategy = captured["auth_strategy"]
    assert strategy.identities_only is False
    assert strategy.configured_key_paths == []
    assert strategy.auth_mode == "SSH 密钥 / Agent"


def test_last_selected_profile_persists_and_cleans_up_on_delete(api, tmp_path):
    call, _ = api
    _, p1 = call("/profiles/save", {"profile": {"name": "s1", "host": "10.0.0.1", "username": "u1"}})
    _, p2 = call("/profiles/save", {"profile": {"name": "s2", "host": "10.0.0.2", "username": "u2"}})
    id1, id2 = p1["profile"]["id"], p2["profile"]["id"]

    code, res = call("/settings", {"lastSelectedProfileId": id2})
    assert code == 200
    assert res["globalSettings"]["lastSelectedProfileId"] == id2
    assert Engine(tmp_path).snapshot()["globalSettings"]["lastSelectedProfileId"] == id2

    code, _ = call("/profiles/delete", {"id": id2})
    assert code == 200
    assert Engine(tmp_path).snapshot()["globalSettings"]["lastSelectedProfileId"] == id1


def test_rapid_sequential_patches_leave_clean_atomic_json(api, tmp_path):
    call, _ = api
    keys = [_make_key(tmp_path / "keys" / f"id_ed25519_{i}") for i in range(6)]
    _, saved = call(
        "/profiles/save",
        {
            "profile": {
                "name": "rapid",
                "host": "10.0.0.20",
                "username": "alice",
                "auth": "SSH 密钥 / Agent",
                "key_path": str(keys[0]),
            }
        },
    )
    profile_id = saved["profile"]["id"]
    for key in keys[1:]:
        code, _ = call("/profiles/patch", {"id": profile_id, "patch": {"key_path": str(key)}})
        assert code == 200

    assert Engine(tmp_path).profiles[0].key_path == str(keys[-1])
    assert list(tmp_path.glob("*.tmp")) == []
