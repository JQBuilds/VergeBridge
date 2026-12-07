"""Remote Linux IDE detection, /proc proxy inheritance inspection, and safe restart."""
from __future__ import annotations

import json
import shlex

ALLOWED_IDE_TARGETS = ("antigravity_hub", "antigravity_legacy", "vscode", "codex")

PROXY_ENV_KEYS = (
    "http_proxy",
    "https_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "all_proxy",
    "ALL_PROXY",
    "no_proxy",
    "NO_PROXY",
)

# Remote Python snippet executed ONLY on the connected Linux server over SSH.
# Reads only the current SSH user's processes and ONLY the 8 proxy env vars.
_REMOTE_INSPECT_PY = r"""
import json, os, re, shutil, sys

expected_port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] else 0
expected_proxy = f"http://127.0.0.1:{expected_port}" if expected_port else ""
home = os.path.realpath(os.path.expanduser("~"))
my_uid = os.getuid()
my_pid = os.getpid()
parent_pid = os.getppid()

PROXY_KEYS = {
    "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
    "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY",
}

TARGETS = [
    {
        "id": "antigravity_hub",
        "label": "Antigravity Hub",
        "dir": os.path.join(home, ".antigravity-hub-server"),
        "configMode": "shell_env",
        "pathPrefixes": [os.path.join(home, ".antigravity-hub-server") + os.sep],
    },
    {
        "id": "antigravity_legacy",
        "label": "Antigravity (Legacy)",
        "dir": os.path.join(home, ".antigravity-server"),
        "configMode": "settings_json",
        "pathPrefixes": [os.path.join(home, ".antigravity-server") + os.sep],
    },
    {
        "id": "vscode",
        "label": "VS Code Remote SSH",
        "dir": os.path.join(home, ".vscode-server"),
        "configMode": "settings_json",
        "pathPrefixes": [os.path.join(home, ".vscode-server") + os.sep],
    },
    {
        "id": "codex",
        "label": "Codex",
        "dir": os.path.join(home, ".codex"),
        "configMode": "shell_env",
        "pathPrefixes": [
            os.path.join(home, ".codex") + os.sep,
            os.path.join(home, ".local", "share", "codex") + os.sep,
        ],
    },
]

def extract_version(path_text):
    m = re.search(r"/bin/([^/\s]+)/", path_text)
    return m.group(1) if m else None

def read_start_time(pid):
    try:
        raw = open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace").read()
        rparen = raw.rfind(")")
        if rparen == -1:
            return None
        fields = raw[rparen + 2 :].split()
        # Field 22 in /proc/pid/stat is index 19 after comm
        return int(fields[19]) if len(fields) > 19 else None
    except OSError:
        return None

def read_proxy_env(pid):
    try:
        raw = open(f"/proc/{pid}/environ", "rb").read()
    except OSError:
        return None
    result = {}
    for entry in raw.split(b"\x00"):
        if b"=" not in entry:
            continue
        k, v = entry.split(b"=", 1)
        ks = k.decode("utf-8", "replace")
        if ks in PROXY_KEYS:
            result[ks] = v.decode("utf-8", "replace")
    return result

def match_target(exe_path, cmdline):
    candidates = [exe_path] + cmdline
    for target in TARGETS:
        for prefix in target["pathPrefixes"]:
            for item in candidates:
                if item and (item.startswith(prefix) or prefix in item):
                    return target["id"], item
    # Narrow Codex process match: owned by user and explicitly invoking codex runtime.
    joined = " ".join(cmdline[:4])
    if cmdline and any(
        tok in joined for tok in ("codex-app-server", "@openai/codex", "/codex ")
    ):
        return "codex", exe_path or cmdline[0]
    return None, None

procs_by_target = {t["id"]: [] for t in TARGETS}

if os.path.isdir("/proc"):
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid in (my_pid, parent_pid):
            continue
        pdir = f"/proc/{pid}"
        try:
            st = os.stat(pdir)
            if st.st_uid != my_uid:
                continue
        except OSError:
            continue
        try:
            exe_path = os.path.realpath(os.readlink(f"{pdir}/exe"))
        except OSError:
            exe_path = ""
        try:
            raw_cmd = open(f"{pdir}/cmdline", "rb").read()
            cmdline = [part.decode("utf-8", "replace") for part in raw_cmd.split(b"\x00") if part]
        except OSError:
            cmdline = []
        if not exe_path and not cmdline:
            continue
        target_id, matched_path = match_target(exe_path, cmdline)
        if not target_id:
            continue
        env = read_proxy_env(pid)
        start_time = read_start_time(pid)
        proc_name = os.path.basename(exe_path or (cmdline[0] if cmdline else "")) or "process"
        version = extract_version(matched_path or exe_path or " ".join(cmdline))
        if env is None:
            ver_status = "verification_unavailable"
            proxy_match = None
            detected_proxy = None
            has_no_proxy = None
        else:
            http_p = env.get("http_proxy") or env.get("HTTP_PROXY") or ""
            https_p = env.get("https_proxy") or env.get("HTTPS_PROXY") or ""
            detected_proxy = https_p or http_p or None
            has_no_proxy = bool(env.get("no_proxy") or env.get("NO_PROXY"))
            if not expected_proxy:
                ver_status = "proxy_inactive"
                proxy_match = None
            elif http_p == expected_proxy and https_p == expected_proxy:
                ver_status = "proxy_inherited"
                proxy_match = True
            elif not http_p and not https_p:
                ver_status = "proxy_missing"
                proxy_match = False
            else:
                ver_status = "proxy_mismatch"
                proxy_match = False
        procs_by_target[target_id].append({
            "pid": pid,
            "name": proc_name,
            "version": version,
            "startTime": start_time,
            "proxyMatch": proxy_match,
            "detectedProxy": detected_proxy,
            "hasNoProxy": has_no_proxy,
            "verificationStatus": ver_status,
        })

items = []
for target in TARGETS:
    tid = target["id"]
    dir_exists = os.path.isdir(target["dir"])
    procs = procs_by_target[tid]
    installed = dir_exists or bool(procs) or (tid == "codex" and bool(shutil.which("codex")))
    settings_path = os.path.join(target["dir"], "data", "Machine", "settings.json")
    settings_exists = os.path.isfile(settings_path)
    settings_proxy = None
    if settings_exists and target["configMode"] == "settings_json":
        try:
            raw_s = open(settings_path, "r", encoding="utf-8", errors="replace").read()
            m = re.search(r'"http\.proxy"\s*:\s*"([^"]*)"', raw_s)
            if m:
                settings_proxy = m.group(1)
        except OSError:
            pass
    if not procs:
        proc_status = "not_running"
        restart_required = False
    elif any(p["proxyMatch"] is False for p in procs):
        proc_status = "restart_required"
        restart_required = True
    elif any(p["verificationStatus"] == "verification_unavailable" for p in procs):
        proc_status = "verification_unavailable"
        restart_required = False
    elif expected_proxy and all(p["proxyMatch"] is True for p in procs):
        proc_status = "proxy_inherited"
        restart_required = False
    else:
        proc_status = "running"
        restart_required = False

    stale_pids = [p["pid"] for p in procs if p["proxyMatch"] is False]
    restart_cmd = (
        "kill -TERM " + " ".join(str(p) for p in stale_pids)
        if stale_pids
        else None
    )
    items.append({
        "id": tid,
        "label": target["label"],
        "installed": installed,
        "configMode": target["configMode"],
        "settingsFileExists": settings_exists,
        "settingsProxy": settings_proxy,
        "processStatus": proc_status,
        "restartRequired": restart_required,
        "restartCommand": restart_cmd,
        "processes": procs,
    })

print(json.dumps({
    "loginShell": os.environ.get("SHELL", ""),
    "expectedProxy": expected_proxy or None,
    "items": items,
}, ensure_ascii=False))
"""

_REMOTE_RESTART_PY = r"""
import json, os, signal, sys, time

target_id = sys.argv[1]
requested_pids = {int(x) for x in sys.argv[2:] if x.isdigit()}
home = os.path.realpath(os.path.expanduser("~"))
my_uid = os.getuid()
my_pid = os.getpid()
parent_pid = os.getppid()

PREFIX_MAP = {
    "antigravity_hub": [os.path.join(home, ".antigravity-hub-server") + os.sep],
    "antigravity_legacy": [os.path.join(home, ".antigravity-server") + os.sep],
    "vscode": [os.path.join(home, ".vscode-server") + os.sep],
    "codex": [
        os.path.join(home, ".codex") + os.sep,
        os.path.join(home, ".local", "share", "codex") + os.sep,
    ],
}

if target_id not in PREFIX_MAP:
    print(json.dumps({"error": f"Unsupported IDE target: {target_id}"}))
    sys.exit(2)

def read_start_time(pid):
    try:
        raw = open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace").read()
        rparen = raw.rfind(")")
        if rparen == -1:
            return None
        fields = raw[rparen + 2 :].split()
        return int(fields[19]) if len(fields) > 19 else None
    except OSError:
        return None

def matches_target(exe_path, cmdline):
    candidates = [exe_path] + cmdline
    for prefix in PREFIX_MAP[target_id]:
        for item in candidates:
            if item and (item.startswith(prefix) or prefix in item):
                return True
    if target_id == "codex" and cmdline:
        joined = " ".join(cmdline[:4])
        if any(tok in joined for tok in ("codex-app-server", "@openai/codex", "/codex ")):
            return True
    return False

matched = []
skipped = []
for name in os.listdir("/proc") if os.path.isdir("/proc") else []:
    if not name.isdigit():
        continue
    pid = int(name)
    if pid in (my_pid, parent_pid):
        continue
    if requested_pids and pid not in requested_pids:
        continue
    pdir = f"/proc/{pid}"
    try:
        if os.stat(pdir).st_uid != my_uid:
            continue
    except OSError:
        continue
    try:
        exe_path = os.path.realpath(os.readlink(f"{pdir}/exe"))
    except OSError:
        exe_path = ""
    try:
        raw_cmd = open(f"{pdir}/cmdline", "rb").read()
        cmdline = [part.decode("utf-8", "replace") for part in raw_cmd.split(b"\x00") if part]
    except OSError:
        cmdline = []
    if not matches_target(exe_path, cmdline):
        if requested_pids and pid in requested_pids:
            skipped.append({"pid": pid, "reason": "path_mismatch"})
        continue
    start_time = read_start_time(pid)
    matched.append((pid, start_time))

signaled = []
for pid, start_time in matched:
    try:
        if read_start_time(pid) != start_time:
            skipped.append({"pid": pid, "reason": "pid_reused"})
            continue
        os.kill(pid, signal.SIGTERM)
        signaled.append((pid, start_time))
    except ProcessLookupError:
        pass
    except OSError as exc:
        skipped.append({"pid": pid, "reason": str(exc)})

deadline = time.monotonic() + 4.0
pending = dict(signaled)
stopped = []
while pending and time.monotonic() < deadline:
    for pid, start_time in list(pending.items()):
        cur_start = read_start_time(pid)
        if cur_start is None or cur_start != start_time:
            stopped.append(pid)
            pending.pop(pid, None)
    if pending:
        time.sleep(0.1)

still_running = sorted(pending.keys())
print(json.dumps({
    "target": target_id,
    "stopped": sorted(stopped),
    "stillRunning": still_running,
    "skipped": skipped,
}, ensure_ascii=False))
"""


def build_remote_ide_inspect_command(expected_port: int | None) -> str:
    port_arg = str(int(expected_port)) if expected_port else ""
    return (
        "command -v python3 >/dev/null 2>&1 || { echo 'python3 unavailable' >&2; exit 1; }; "
        f"python3 -c {shlex.quote(_REMOTE_INSPECT_PY)} {shlex.quote(port_arg)}"
    )


def build_remote_ide_restart_command(target: str, pids: list[int] | None = None) -> str:
    if target not in ALLOWED_IDE_TARGETS:
        raise ValueError(f"Unsupported IDE target: {target}")
    pid_args = [str(int(pid)) for pid in (pids or []) if isinstance(pid, int) and pid > 1]
    parts = [
        "command -v python3 >/dev/null 2>&1 || { echo 'python3 unavailable' >&2; exit 1; };",
        "python3 -c",
        shlex.quote(_REMOTE_RESTART_PY),
        shlex.quote(target),
        *(shlex.quote(p) for p in pid_args),
    ]
    return " ".join(parts)


def merge_ide_config_status(
    inspect_payload: dict,
    config_results: dict[str, dict],
    editor_sync_enabled: bool,
) -> dict:
    """Attach truthful configStatus to each inspected IDE item."""
    items = []
    for item in inspect_payload.get("items", []):
        tid = item["id"]
        installed = bool(item.get("installed"))
        config_mode = item.get("configMode")
        rec = config_results.get(tid)
        if not installed:
            config_status = "not_installed"
            config_error = None
        elif config_mode == "shell_env":
            config_status = "shell_env"
            config_error = None
        elif rec:
            config_status = rec.get("status", "skipped")
            config_error = rec.get("error")
        elif not editor_sync_enabled:
            config_status = "skipped"
            config_error = None
        else:
            config_status = "configured" if item.get("settingsProxy") else "skipped"
            config_error = None

        items.append({
            **item,
            "configStatus": config_status,
            "configError": config_error,
        })
    return {
        "loginShell": inspect_payload.get("loginShell", ""),
        "expectedProxy": inspect_payload.get("expectedProxy"),
        "items": items,
    }


def parse_json_output(raw: str) -> dict:
    text = raw.strip()
    if not text:
        raise RuntimeError("Empty IDE inspection response from remote server")
    return json.loads(text)
