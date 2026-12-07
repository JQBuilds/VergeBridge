import io
import posixpath
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import Bridge
from shell_rc import END, HOOK_LINE, START, inspect_bashrc, plan_bashrc_removal, plan_bashrc_update

UBUNTU_BASHRC = """# ~/.bashrc: executed by bash(1) for non-login shells.

# If not running interactively, don't do anything
case $- in
    *i*) ;;
      *) return;;
esac

export PATH="$HOME/.local/bin:$PATH"
eval "$(starship init bash)"
"""


def test_fresh_bashrc_install_at_top():
    plan = plan_bashrc_update("")
    assert plan.status == "installed"
    assert plan.changed is True
    assert plan.content.startswith(START + "\n")
    assert HOOK_LINE in plan.content
    assert plan.content.endswith(END + "\n")


def test_install_before_ubuntu_noninteractive_return():
    plan = plan_bashrc_update(UBUNTU_BASHRC)
    assert plan.status == "installed"
    assert plan.changed is True
    assert plan.content.index(START) < plan.content.index("case $- in")
    assert 'eval "$(starship init bash)"' in plan.content
    info = inspect_bashrc(plan.content)
    assert info["present"] is True
    assert info["positionOk"] is True
    assert info["needsMigration"] is False


def test_auto_migrate_legacy_bottom_block():
    legacy = UBUNTU_BASHRC + f"\n{START}\n{HOOK_LINE}\n{END}\n"
    info_before = inspect_bashrc(legacy)
    assert info_before["present"] is True
    assert info_before["positionOk"] is False
    assert info_before["needsMigration"] is True

    plan = plan_bashrc_update(legacy)
    assert plan.status == "migrated"
    assert plan.changed is True
    assert plan.content.count(START) == 1
    assert plan.content.count(END) == 1
    assert plan.content.index(START) < plan.content.index("case $- in")
    assert 'export PATH="$HOME/.local/bin:$PATH"' in plan.content
    assert inspect_bashrc(plan.content)["positionOk"] is True


def test_idempotent_when_already_fixed_manually():
    already_fixed = (
        f"# my comment\n{START}\n{HOOK_LINE}\n{END}\n\n" + UBUNTU_BASHRC
    )
    plan = plan_bashrc_update(already_fixed)
    assert plan.status == "unchanged"
    assert plan.changed is False
    assert plan.content == already_fixed


def test_duplicate_blocks_deduplicated_and_migrated():
    dup = (
        f"{START}\n{HOOK_LINE}\n{END}\n"
        + UBUNTU_BASHRC
        + f"\n{START}\n{HOOK_LINE}\n{END}\n"
    )
    assert inspect_bashrc(dup)["duplicateBlocks"] == 1
    plan = plan_bashrc_update(dup)
    assert plan.status == "migrated_duplicates"
    assert plan.changed is True
    assert plan.content.count(START) == 1
    assert plan.content.index(START) < plan.content.index("case $- in")


@pytest.mark.parametrize(
    "corrupted",
    [
        f"{START}\n{HOOK_LINE}\n",
        f"{HOOK_LINE}\n{END}\n",
        f"{END}\n{START}\n",
        f"{START}\n{START}\n{HOOK_LINE}\n{END}\n{END}\n",
    ],
)
def test_corrupted_markers_raise_explicit_error_without_modifying(corrupted):
    info = inspect_bashrc(corrupted)
    assert info["corrupted"] is True
    with pytest.raises(RuntimeError):
        plan_bashrc_update(corrupted)
    with pytest.raises(RuntimeError):
        plan_bashrc_removal(corrupted)


def test_crlf_and_shebang_preserved():
    crlf = "#!/bin/bash\r\ncase $- in\r\n  *i*) ;;\r\n  *) return;;\r\nesac\r\nexport FOO=1\r\n"
    plan = plan_bashrc_update(crlf)
    assert plan.status == "installed"
    assert "\r\n" in plan.content
    assert plan.content.startswith("#!/bin/bash\r\n")
    assert plan.content.index(START) < plan.content.index("case $- in")
    removed, did_remove = plan_bashrc_removal(plan.content)
    assert did_remove is True
    assert START not in removed
    assert "export FOO=1\r\n" in removed


def test_safe_removal_preserves_user_edits():
    installed = plan_bashrc_update(UBUNTU_BASHRC).content + "\nexport MY_CUSTOM_VAR=42\n"
    removed, did_remove = plan_bashrc_removal(installed)
    assert did_remove is True
    assert START not in removed
    assert END not in removed
    assert "export MY_CUSTOM_VAR=42" in removed
    assert 'eval "$(starship init bash)"' in removed


class _FakeSFTP:
    def __init__(self, files: dict[str, bytes], modes: dict[str, int] | None = None, on_read=None):
        self.files = dict(files)
        self.modes = dict(modes or {})
        self.on_read = on_read

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def stat(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return SimpleNamespace(st_mode=self.modes.get(path, 0o644))

    def file(self, path, mode="r"):
        if "r" in mode:
            if path not in self.files:
                raise FileNotFoundError(path)
            data = self.files[path]
            if self.on_read:
                self.on_read(path, self)
            return io.BytesIO(data)
        buf = io.BytesIO()
        sftp = self

        class _Writer(io.BytesIO):
            def close(self_w):
                sftp.files[path] = self_w.getvalue()
                super().close()

        return _Writer()

    def chmod(self, path, mode):
        self.modes[path] = mode

    def posix_rename(self, src, dst):
        self.files[dst] = self.files.pop(src)
        if src in self.modes:
            self.modes[dst] = self.modes.pop(src)

    def remove(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        del self.files[path]
        self.modes.pop(path, None)


def test_bridge_install_preserves_permissions_backups_and_detects_concurrent_edit(tmp_path):
    logs = []
    bridge = Bridge(lambda ev, msg: logs.append((ev, msg)), lambda *_: True, tmp_path)
    bridge.remote_base = "/home/alice/.config/ssh-proxy-bridge"
    bashrc_path = "/home/alice/.bashrc"
    legacy = (UBUNTU_BASHRC + f"\n{START}\n{HOOK_LINE}\n{END}\n").encode("utf-8")

    sftp = _FakeSFTP({bashrc_path: legacy}, {bashrc_path: 0o640})

    class _FakeClient:
        def open_sftp(self):
            return sftp

    bridge.client = _FakeClient()
    bridge.command = lambda script, timeout=15: "/bin/bash" if "SHELL" in script else ""

    bridge._install()

    assert sftp.modes[bashrc_path] == 0o640
    assert (bashrc_path + ".ssh-proxy-bridge.backup") in sftp.files
    assert sftp.modes[bashrc_path + ".ssh-proxy-bridge.backup"] == 0o600
    updated = sftp.files[bashrc_path].decode("utf-8")
    assert updated.index(START) < updated.index("case $- in")
    assert b"spb-hook-version: 2" in sftp.files["/home/alice/.config/ssh-proxy-bridge/proxy.sh"]
    assert b"spb-control-version: 2" in sftp.files["/home/alice/.config/ssh-proxy-bridge/control.sh"]
    assert b'RELAY_VERSION = "2"' in sftp.files["/home/alice/.config/ssh-proxy-bridge/relay.py"]

    # Simulate concurrent modification during atomic write -> must abort safely.
    reads = {"count": 0}

    def mutate_on_second_read(path, fs):
        if path == bashrc_path:
            reads["count"] += 1
            if reads["count"] == 1:
                fs.files[bashrc_path] = legacy + b"\n# concurrent edit\n"

    sftp2 = _FakeSFTP({bashrc_path: legacy}, {bashrc_path: 0o644}, on_read=mutate_on_second_read)
    bridge.client = SimpleNamespace(open_sftp=lambda: sftp2)
    with pytest.raises(RuntimeError, match="并发变更"):
        bridge._install()
    assert b"# concurrent edit" in sftp2.files[bashrc_path]
