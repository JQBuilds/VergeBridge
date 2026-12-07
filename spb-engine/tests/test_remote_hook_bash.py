"""Real Linux Bash execution tests for remote_hook.sh, remote_control.sh, and remote_relay.py.

Runs natively on Linux/macOS and via WSL (Ubuntu-22.04) on Windows when available.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ENGINE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_DIR))
from shell_rc import END, HOOK_LINE, START, plan_bashrc_update


def _bash_runner():
    if sys.platform != "win32":
        bash = shutil.which("bash")
        if bash:
            return ("native", bash)
        return None
    wsl = shutil.which("wsl")
    if not wsl:
        return None
    probe = subprocess.run(
        [wsl, "-d", "Ubuntu-22.04", "--", "bash", "-c", "echo OK"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if probe.returncode == 0 and probe.stdout.strip() == "OK":
        return ("wsl", wsl)
    return None


RUNNER = _bash_runner()
pytestmark = pytest.mark.skipif(RUNNER is None, reason="Linux Bash / WSL Ubuntu-22.04 unavailable")


def _to_linux_path(p: Path) -> str:
    if RUNNER[0] == "native":
        return str(p)
    s = str(p.resolve())
    drive = s[0].lower()
    rest = s[2:].replace("\\", "/")
    return f"/mnt/{drive}{rest}"


def _run_bash_stdin(home: str, script: str, *, interactive: bool = False, timeout: int = 15):
    bash_flags = ["--norc", "-is"] if interactive else ["--norc", "-s"]
    data = script.replace("\r\n", "\n").encode("utf-8")
    if RUNNER[0] == "native":
        env = {"HOME": home, "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"}
        proc = subprocess.run(
            [RUNNER[1], *bash_flags],
            input=data,
            capture_output=True,
            env=env,
            timeout=timeout,
        )
    else:
        proc = subprocess.run(
            [
                RUNNER[1],
                "-d",
                "Ubuntu-22.04",
                "--",
                "env",
                "-i",
                f"HOME={home}",
                "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                "bash",
                *bash_flags,
            ],
            input=data,
            capture_output=True,
            timeout=timeout,
        )
    return subprocess.CompletedProcess(
        proc.args,
        proc.returncode,
        proc.stdout.decode("utf-8", "replace"),
        proc.stderr.decode("utf-8", "replace"),
    )


def _setup_fake_home(tmp_path: Path, bashrc_content: str):
    cfg = tmp_path / ".config" / "ssh-proxy-bridge"
    cfg.mkdir(parents=True, exist_ok=True)
    for src, dst in (
        ("remote_hook.sh", "proxy.sh"),
        ("remote_control.sh", "control.sh"),
        ("remote_relay.py", "relay.py"),
    ):
        text = (ENGINE_DIR / src).read_text(encoding="utf-8").replace("\r\n", "\n")
        (cfg / dst).write_text(text, encoding="utf-8", newline="\n")
    (tmp_path / ".bashrc").write_text(bashrc_content, encoding="utf-8", newline="\n")
    return _to_linux_path(tmp_path)


def test_noninteractive_bash_inherits_all_proxy_vars_and_zero_stdout(tmp_path):
    ubuntu_bashrc = (
        "case $- in\n"
        "    *i*) ;;\n"
        "      *) return;;\n"
        "esac\n"
        "export USER_MARKER=kept\n"
    )
    migrated = plan_bashrc_update(ubuntu_bashrc + f"\n{START}\n{HOOK_LINE}\n{END}\n").content
    home = _setup_fake_home(tmp_path, migrated)

    # Activate lease via control.sh
    res_on = _run_bash_stdin(
        home,
        'sh "$HOME/.config/ssh-proxy-bridge/control.sh" on owner123 17890 ".tuna.tsinghua.edu.cn,.hf-mirror.com"\n',
    )
    assert res_on.returncode == 0, res_on.stderr

    # Verify sourcing .bashrc produces ZERO stdout in non-interactive Bash
    res_silent = _run_bash_stdin(home, '. "$HOME/.bashrc"\n')
    assert res_silent.returncode == 0, res_silent.stderr
    assert res_silent.stdout == "", f"Expected silent sourcing, got: {res_silent.stdout!r}"

    # Verify all 8 proxy vars are inherited before Ubuntu's non-interactive return
    res_env = _run_bash_stdin(
        home,
        '. "$HOME/.bashrc"\n'
        'printf "%s|%s|%s|%s|%s|%s|%s|%s|%s" '
        '"$http_proxy" "$https_proxy" "$HTTP_PROXY" "$HTTPS_PROXY" '
        '"$all_proxy" "$ALL_PROXY" "$no_proxy" "$NO_PROXY" "${PROMPT_COMMAND-}"\n',
    )
    assert res_env.returncode == 0, res_env.stderr
    parts = res_env.stdout.split("|")
    assert parts[:6] == ["http://127.0.0.1:17890"] * 6
    assert ".tuna.tsinghua.edu.cn" in parts[6]
    assert ".hf-mirror.com" in parts[6]
    assert "127.0.0.1" in parts[6]
    assert parts[6] == parts[7]
    # Non-interactive shell must NOT install PROMPT_COMMAND
    assert "_spb_prompt" not in parts[8]


def test_expired_state_restores_original_env_and_dynamic_port_updates(tmp_path):
    installed = plan_bashrc_update("export http_proxy=http://127.0.0.1:9999\n").content
    home = _setup_fake_home(tmp_path, installed)

    res = _run_bash_stdin(
        home,
        'sh "$HOME/.config/ssh-proxy-bridge/control.sh" on owner1 17890 ".tuna.tsinghua.edu.cn"\n'
        'export http_proxy=http://127.0.0.1:9999\n'
        '. "$HOME/.config/ssh-proxy-bridge/proxy.sh"\n'
        'printf "p1=%s\\n" "$http_proxy"\n'
        'sh "$HOME/.config/ssh-proxy-bridge/control.sh" refresh owner1 17891 ".tuna.tsinghua.edu.cn"\n'
        '_spb_sync\n'
        'printf "p2=%s\\n" "$http_proxy"\n'
        'printf "owner1 17891 1 .tuna.tsinghua.edu.cn\\n" > "$HOME/.config/ssh-proxy-bridge/state"\n'
        '_spb_sync\n'
        'printf "p3=%s\\n" "$http_proxy"\n',
    )
    assert res.returncode == 0, res.stderr
    lines = dict(line.split("=", 1) for line in res.stdout.strip().splitlines())
    assert lines["p1"] == "http://127.0.0.1:17890"
    assert lines["p2"] == "http://127.0.0.1:17891"
    assert lines["p3"] == "http://127.0.0.1:9999"


def test_interactive_bash_installs_prompt_command_once(tmp_path):
    installed = plan_bashrc_update("export PROMPT_COMMAND='true'\n").content
    home = _setup_fake_home(tmp_path, installed)
    res = _run_bash_stdin(
        home,
        '. "$HOME/.config/ssh-proxy-bridge/proxy.sh"\n'
        '. "$HOME/.config/ssh-proxy-bridge/proxy.sh"\n'
        'printf "PC=%s\\n" "$PROMPT_COMMAND"\n',
        interactive=True,
    )
    assert res.returncode == 0, res.stderr
    pc_lines = [line for line in res.stdout.splitlines() if line.startswith("PC=")]
    assert pc_lines and pc_lines[-1].count("_spb_prompt") == 1


def test_remote_relay_fixed_entry_ensure_and_stop(tmp_path):
    home = _setup_fake_home(tmp_path, "")
    py_script = (
        "import os, socket, subprocess, sys\n"
        "home = os.environ['HOME']\n"
        "s = socket.socket(); s.bind(('127.0.0.1', 0)); port = s.getsockname()[1]; s.close()\n"
        "relay = os.path.join(home, '.config', 'ssh-proxy-bridge', 'relay.py')\n"
        "out1 = subprocess.check_output([sys.executable, relay, 'ensure', str(port)], text=True).strip()\n"
        "pid_rec = open(os.path.join(home, '.config', 'ssh-proxy-bridge', 'relay.pid')).read().strip()\n"
        "out2 = subprocess.check_output([sys.executable, relay, 'stop'], text=True).strip()\n"
        "print(out1 + '|' + pid_rec + '|' + out2)\n"
    )
    res = _run_bash_stdin(home, f"python3 - <<'PY'\n{py_script}PY\n")
    assert res.returncode == 0, res.stderr
    out1, pid_rec, out2 = res.stdout.strip().split("|")
    assert out1.startswith("OK ")
    assert pid_rec.endswith(" 2")
    assert out2 == "STOPPED"
