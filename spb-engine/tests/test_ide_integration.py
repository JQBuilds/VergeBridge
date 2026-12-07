import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import Bridge, Profile
from ide_integration import (
    build_remote_ide_inspect_command,
    build_remote_ide_restart_command,
    merge_ide_config_status,
)
from vscode_proxy import RemoteVSCodeProxy


class _MemSFTP:
    def __init__(self, files=None, dirs=None):
        self.files = dict(files or {})
        self.dirs = set(dirs or ())

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def stat(self, path):
        if path in self.files or path in self.dirs:
            return SimpleNamespace(st_mode=0o700 if path in self.dirs else 0o600)
        raise FileNotFoundError(path)

    def mkdir(self, path, mode=0o700):
        self.dirs.add(path)

    def file(self, path, mode="r"):
        if "r" in mode:
            if path not in self.files:
                raise FileNotFoundError(path)
            return io.BytesIO(self.files[path])
        sftp = self

        class _W(io.BytesIO):
            def close(self_w):
                sftp.files[path] = self_w.getvalue()
                super().close()

        return _W()

    def chmod(self, *_):
        pass

    def posix_rename(self, src, dst):
        self.files[dst] = self.files.pop(src)

    def remove(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        del self.files[path]


def test_vscode_proxy_returns_skipped_when_legacy_antigravity_missing():
    sftp = _MemSFTP(dirs={"/home/alice", "/home/alice/.config/ssh-proxy-bridge"})
    legacy = RemoteVSCodeProxy(
        sftp,
        "/home/alice",
        "/home/alice/.config/ssh-proxy-bridge",
        "tok1",
        server_dir=".antigravity-server",
        journal_name="antigravity-proxy.json",
        require_server_dir=True,
    )
    assert legacy.apply(17890, ".tuna.tsinghua.edu.cn") == "skipped"
    assert "/home/alice/.antigravity-server/data/Machine/settings.json" not in sftp.files


def test_configure_vscode_records_truthful_status_and_never_creates_fake_hub_settings(tmp_path):
    logs = []
    bridge = Bridge(lambda ev, msg: logs.append((ev, msg)), lambda *_: True, tmp_path)
    bridge.profile = Profile(name="srv", host="h", username="alice", remote_port=17890, vscode_proxy=True)
    bridge.remote_base = "/home/alice/.config/ssh-proxy-bridge"
    sftp = _MemSFTP(dirs={"/home/alice", "/home/alice/.config/ssh-proxy-bridge", "/home/alice/.antigravity-hub-server"})
    bridge.client = SimpleNamespace(open_sftp=lambda: sftp)

    bridge._configure_vscode()

    assert bridge.ide_config_results["vscode"]["status"] == "configured"
    assert bridge.ide_config_results["antigravity_legacy"]["status"] == "skipped"
    # Antigravity Hub must NOT get a fake VS Code Machine/settings.json created.
    assert "/home/alice/.antigravity-hub-server/data/Machine/settings.json" not in sftp.files
    assert any("已跳过：antigravity_legacy" in msg for _, msg in logs)


def test_merge_ide_config_status_distinguishes_all_states():
    inspect_payload = {
        "loginShell": "/bin/bash",
        "expectedProxy": "http://127.0.0.1:17890",
        "items": [
            {
                "id": "antigravity_hub",
                "label": "Antigravity Hub",
                "installed": True,
                "configMode": "shell_env",
                "settingsFileExists": False,
                "settingsProxy": None,
                "processStatus": "restart_required",
                "restartRequired": True,
                "restartCommand": "kill -TERM 4242",
                "processes": [
                    {
                        "pid": 4242,
                        "name": "language_server",
                        "version": "2.38.0-x64",
                        "startTime": 12345,
                        "proxyMatch": False,
                        "detectedProxy": None,
                        "hasNoProxy": False,
                        "verificationStatus": "proxy_missing",
                    }
                ],
            },
            {
                "id": "antigravity_legacy",
                "label": "Antigravity (Legacy)",
                "installed": False,
                "configMode": "settings_json",
                "settingsFileExists": False,
                "settingsProxy": None,
                "processStatus": "not_running",
                "restartRequired": False,
                "restartCommand": None,
                "processes": [],
            },
            {
                "id": "vscode",
                "label": "VS Code Remote SSH",
                "installed": True,
                "configMode": "settings_json",
                "settingsFileExists": True,
                "settingsProxy": "http://127.0.0.1:17890",
                "processStatus": "proxy_inherited",
                "restartRequired": False,
                "restartCommand": None,
                "processes": [
                    {
                        "pid": 5100,
                        "name": "node",
                        "version": "1.99.0",
                        "startTime": 99999,
                        "proxyMatch": True,
                        "detectedProxy": "http://127.0.0.1:17890",
                        "hasNoProxy": True,
                        "verificationStatus": "proxy_inherited",
                    }
                ],
            },
            {
                "id": "codex",
                "label": "Codex",
                "installed": True,
                "configMode": "shell_env",
                "settingsFileExists": False,
                "settingsProxy": None,
                "processStatus": "verification_unavailable",
                "restartRequired": False,
                "restartCommand": None,
                "processes": [
                    {
                        "pid": 6200,
                        "name": "codex",
                        "version": None,
                        "startTime": 88888,
                        "proxyMatch": None,
                        "detectedProxy": None,
                        "hasNoProxy": None,
                        "verificationStatus": "verification_unavailable",
                    }
                ],
            },
        ],
    }
    merged = merge_ide_config_status(
        inspect_payload,
        {
            "vscode": {"status": "configured", "error": None},
            "antigravity_legacy": {"status": "skipped", "error": None},
        },
        editor_sync_enabled=True,
    )
    by_id = {item["id"]: item for item in merged["items"]}
    assert by_id["antigravity_hub"]["configStatus"] == "shell_env"
    assert by_id["antigravity_hub"]["processStatus"] == "restart_required"
    assert by_id["antigravity_hub"]["restartRequired"] is True
    assert by_id["antigravity_legacy"]["configStatus"] == "not_installed"
    assert by_id["vscode"]["configStatus"] == "configured"
    assert by_id["vscode"]["processStatus"] == "proxy_inherited"
    assert by_id["codex"]["configStatus"] == "shell_env"
    assert by_id["codex"]["processStatus"] == "verification_unavailable"


def test_build_remote_restart_command_rejects_unknown_target():
    with pytest.raises(ValueError):
        build_remote_ide_restart_command("arbitrary_process")
    cmd = build_remote_ide_restart_command("antigravity_hub", [1234])
    assert "antigravity_hub" in cmd
    assert "1234" in cmd
    inspect_cmd = build_remote_ide_inspect_command(17890)
    assert "17890" in inspect_cmd
