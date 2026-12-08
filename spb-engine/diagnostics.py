"""On-demand end-to-end diagnostics for Reverse Proxy, Shell, IDE, and target APIs."""
from __future__ import annotations

import os
import shlex
import socket
import time

from ssh_auth import inspect_profile_auth_status


def _item(check_id: str, status: str, summary: str, detail: str = "", remediation: str = "") -> dict:
    return {
        "id": check_id,
        "status": status,  # pass | warn | fail | skipped | unavailable
        "summary": summary,
        "detail": detail,
        "remediation": remediation,
    }


def _probe_local_tcp(host: str, port: int, timeout: float = 2.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, f"{host}:{port} reachable"
    except OSError as exc:
        return False, f"{host}:{port} unreachable ({exc})"


def _check_oauth_reachability(bridge, remote_port: int) -> dict:
    # Bounded, TLS-verified POST without any real auth code or secret.
    # Receiving Google's expected HTTP 400 OAuth parameter error proves network-layer
    # reachability through the reverse proxy (not account sign-in completion).
    script = (
        "command -v curl >/dev/null 2>&1 || { echo 'NO_CURL'; exit 0; }; "
        f"curl -sS --noproxy '' --proxy http://127.0.0.1:{int(remote_port)} "
        "--connect-timeout 5 --max-time 15 "
        "-w '\\nHTTP_CODE:%{http_code}\\nTIME:%{time_total}' "
        "-X POST https://oauth2.googleapis.com/token "
        "-d 'grant_type=authorization_code'"
    )
    try:
        out = bridge.command(script, timeout=20)
    except Exception as exc:
        return _item(
            "google_oauth_reachability",
            "fail",
            "Google OAuth endpoint could not be reached via reverse proxy.",
            str(exc),
            "Check your local Clash/Mihomo node connectivity to googleapis.com and ensure the reverse proxy is enabled.",
        )
    if out.strip() == "NO_CURL":
        return _item(
            "google_oauth_reachability",
            "unavailable",
            "Remote server does not have curl installed.",
            "",
            "Install curl or test from an application on the server.",
        )
    code = ""
    total_t = ""
    for line in out.splitlines():
        if line.startswith("HTTP_CODE:"):
            code = line.split(":", 1)[1].strip()
        elif line.startswith("TIME:"):
            total_t = line.split(":", 1)[1].strip()
    if code in ("400", "401", "200") and ("invalid_request" in out or "error" in out or code == "200"):
        return _item(
            "google_oauth_reachability",
            "pass",
            f"Google OAuth endpoint reachable over reverse proxy (HTTP {code}, {total_t}s).",
            "Network/TLS reachability to oauth2.googleapis.com succeeded (expected OAuth parameter response). This verifies network reachability, not Google account sign-in.",
        )
    if code and code != "000":
        return _item(
            "google_oauth_reachability",
            "warn",
            f"Google OAuth endpoint returned HTTP {code} ({total_t}s).",
            "Verify your proxy node is not blocked or rate-limited by Google.",
        )
    return _item(
        "google_oauth_reachability",
        "fail",
        "Google OAuth endpoint timed out or failed through reverse proxy.",
        out[:300],
        "Verify your local proxy node can reach oauth2.googleapis.com.",
    )


def run_diagnostics(engine, *, include_oauth_check: bool = False) -> dict:
    """Run on-demand diagnostics covering local proxy, engine, SSH, tunnel, relay, shell, IDE, and mirrors."""
    checks: list[dict] = []
    bridge = engine.bridge
    with engine.lock:
        status = dict(engine.status)
        profiles = list(engine.profiles)

    active_profile = bridge.profile
    if active_profile is None and profiles:
        active_profile = profiles[0]

    # 1. Local mixed port check
    if active_profile:
        ok, detail = _probe_local_tcp(active_profile.proxy_host, active_profile.proxy_port)
        checks.append(
            _item(
                "local_mixed_port",
                "pass" if ok else "fail",
                "Local proxy port is reachable." if ok else "Local proxy port is unreachable.",
                detail,
                "" if ok else "Ensure Mihomo core is running and mixed port matches your profile.",
            )
        )
    else:
        checks.append(
            _item(
                "local_mixed_port",
                "skipped",
                "No server profile configured yet.",
            )
        )

    # 1b. SSH Agent & identity matching check (never exposes secrets or key bodies)
    agent_info = engine.agent_cache.get(force=True)
    if active_profile and active_profile.auth == "SSH 密钥 / Agent":
        auth_status = inspect_profile_auth_status(active_profile, agent_info)
        if auth_status["matchingIdentityLoaded"]:
            checks.append(
                _item(
                    "ssh_agent",
                    "pass",
                    "SSH Agent is available with a matching identity loaded.",
                    f"source={agent_info.source}, loadedKeys={agent_info.key_count}, identitiesOnly={auth_status['identitiesOnly']}, fingerprint={auth_status.get('matchedFingerprint') or 'default'}",
                )
            )
        elif auth_status["status"] == "key_unencrypted":
            checks.append(
                _item(
                    "ssh_agent",
                    "pass",
                    "Configured private key is unencrypted (SSH Agent not required).",
                    f"agentAvailable={agent_info.available}, source={agent_info.source}",
                )
            )
        else:
            cmd = auth_status.get("loadCommand") or "ssh-add"
            checks.append(
                _item(
                    "ssh_agent",
                    "warn",
                    "SSH Agent does not have a matching identity loaded for this profile."
                    if agent_info.available
                    else "SSH Agent is unavailable.",
                    f"status={auth_status['status']}, source={agent_info.source}, loadedKeys={agent_info.key_count}, identitiesOnly={auth_status['identitiesOnly']}, error={agent_info.error or 'none'}",
                    f"Run `{cmd}` to load the key into SSH Agent, or enter the passphrase when connecting.",
                )
            )
    else:
        checks.append(
            _item(
                "ssh_agent",
                "pass" if agent_info.available else "skipped",
                f"SSH Agent available ({agent_info.key_count} key(s))."
                if agent_info.available
                else "SSH Agent not active (not required for current profile).",
                f"source={agent_info.source}",
            )
        )

    # 2. Engine process check
    checks.append(
        _item(
            "engine_health",
            "pass",
            f"Reverse Proxy Engine is running (v{engine.version}, PID {os.getpid()}).",
            f"state={status['state']}, uptime={int(time.monotonic() - engine.started_at)}s",
        )
    )

    # 3. SSH connection check
    connected = bridge.connected
    if not connected:
        checks.append(
            _item(
                "ssh_connection",
                "warn" if status["state"] == "disconnected" else "fail",
                "SSH is not connected." if status["state"] == "disconnected" else f"SSH connection state: {status['state']}.",
                status.get("error") or "",
                "Connect to a server profile to run remote tunnel, shell, and IDE diagnostics.",
            )
        )
        return {
            "checkedAt": int(time.time() * 1000),
            "engineVersion": engine.version,
            "connected": False,
            "enabled": False,
            "checks": checks,
            "ideStatus": None,
            "shellStatus": None,
        }

    checks.append(
        _item(
            "ssh_connection",
            "pass",
            f"SSH connected to {active_profile.username}@{active_profile.host}:{active_profile.port}." if active_profile else "SSH connected.",
        )
    )

    # 4. SSH tunnel check
    if bridge.enabled and bridge.forwarding:
        checks.append(
            _item(
                "ssh_tunnel",
                "pass",
                f"Reverse tunnel active on 127.0.0.1:{bridge.tunnel_port}.",
            )
        )
    elif bridge.enabled:
        checks.append(
            _item(
                "ssh_tunnel",
                "fail",
                "Proxy marked enabled but SSH tunnel forwarding is inactive.",
                "",
                "Disable and re-enable proxy or reconnect SSH.",
            )
        )
    else:
        checks.append(
            _item(
                "ssh_tunnel",
                "skipped",
                "Reverse proxy is currently disabled (standby).",
            )
        )

    # 5. Fixed relay & remote lease check
    if bridge.enabled and active_profile:
        if bridge.relay_active:
            try:
                relay_out = bridge.command(
                    'if [ -r "$HOME/.config/ssh-proxy-bridge/relay.pid" ]; then cat "$HOME/.config/ssh-proxy-bridge/relay.pid"; else echo MISSING; fi',
                    timeout=5,
                ).strip()
                checks.append(
                    _item(
                        "fixed_relay",
                        "pass" if relay_out != "MISSING" else "warn",
                        f"Fixed proxy entry active on 127.0.0.1:{active_profile.remote_port}.",
                        f"relay.pid: {relay_out}",
                    )
                )
            except Exception as exc:
                checks.append(
                    _item(
                        "fixed_relay",
                        "warn",
                        "Could not verify remote fixed relay record.",
                        str(exc),
                    )
                )
        else:
            checks.append(
                _item(
                    "fixed_relay",
                    "pass" if not active_profile.stable_relay else "warn",
                    "Direct tunnel mode active (fixed relay disabled or fallback)." if active_profile.stable_relay else "Direct tunnel mode configured.",
                )
            )
    else:
        checks.append(
            _item(
                "fixed_relay",
                "skipped",
                "Enable proxy to verify remote fixed entry and lease.",
            )
        )

    # 6 & 7. Shell init + IDE backends inspection
    ide_status = None
    shell_status = None
    try:
        ide_status = bridge.inspect_ide_status()
        shell_status = ide_status.get("shell")
        with engine.lock:
            engine.status["ideStatus"] = ide_status
            engine.status["shellStatus"] = shell_status
    except Exception as exc:
        checks.append(
            _item(
                "shell_init",
                "unavailable",
                "Could not inspect remote shell and IDE status.",
                str(exc),
            )
        )

    if shell_status:
        bashrc = shell_status.get("bashrc") or {}
        if bashrc.get("corrupted"):
            checks.append(
                _item(
                    "shell_init",
                    "fail",
                    "Managed markers in ~/.bashrc are corrupted or incomplete.",
                    bashrc.get("error") or "",
                    "Fix the SSH Proxy Bridge markers in ~/.bashrc and re-enable proxy.",
                )
            )
        elif shell_status.get("isBash") is False:
            checks.append(
                _item(
                    "shell_init",
                    "warn",
                    f"Remote login shell is {shell_status.get('loginShell')} (non-Bash).",
                    "Automatic injection only updates ~/.bashrc.",
                    "Source ~/.config/ssh-proxy-bridge/proxy.sh in your shell startup file if needed.",
                )
            )
        elif bashrc.get("needsMigration"):
            checks.append(
                _item(
                    "shell_init",
                    "warn",
                    "~/.bashrc hook needs migration before non-interactive return.",
                    "Re-enabling the reverse proxy will automatically migrate ~/.bashrc safely.",
                    "Disable and re-enable proxy to trigger automatic ~/.bashrc migration.",
                )
            )
        elif bridge.enabled and not shell_status.get("nonInteractiveOk"):
            checks.append(
                _item(
                    "shell_init",
                    "fail",
                    "Non-interactive Bash did not inherit the expected reverse proxy.",
                    f"expected={shell_status.get('expectedProxy')}, got http_proxy={shell_status.get('nonInteractiveHttpProxy')}",
                    "Re-enable proxy to repair ~/.bashrc and remote proxy.sh.",
                )
            )
        elif bridge.enabled and shell_status.get("nonInteractiveOk"):
            checks.append(
                _item(
                    "shell_init",
                    "pass",
                    "Non-interactive Bash inherits reverse proxy correctly.",
                    f"http_proxy={shell_status.get('nonInteractiveHttpProxy')}",
                )
            )
        else:
            checks.append(
                _item(
                    "shell_init",
                    "pass" if bashrc.get("positionOk") else "warn",
                    "~/.bashrc hook placement is valid." if bashrc.get("positionOk") else "~/.bashrc hook not yet installed (will install when proxy is enabled).",
                )
            )

        # 8. Domestic mirror no_proxy rules check
        if bridge.enabled and active_profile and active_profile.smart_routing:
            no_proxy_val = shell_status.get("nonInteractiveNoProxy") or ""
            has_loopback = "127.0.0.1" in no_proxy_val
            has_mirrors = any(d in no_proxy_val for d in ("tsinghua", "ustc", "aliyun", "hf-mirror", "modelscope")) or not active_profile.routing_domains
            checks.append(
                _item(
                    "mirror_rules",
                    "pass" if (has_loopback and has_mirrors) else "warn",
                    "Domestic mirror direct no_proxy rules are active." if (has_loopback and has_mirrors) else "Domestic mirror no_proxy rules were not detected in non-interactive shell.",
                    no_proxy_val[:200],
                )
            )
        else:
            checks.append(
                _item(
                    "mirror_rules",
                    "skipped",
                    "Enable proxy with domestic mirror direct routing to verify no_proxy rules.",
                )
            )

    if ide_status:
        items = ide_status.get("items", [])
        restart_needed = [i["label"] for i in items if i.get("restartRequired")]
        inherited = [i["label"] for i in items if i.get("processStatus") == "proxy_inherited"]
        unavailable = [i["label"] for i in items if i.get("processStatus") == "verification_unavailable"]
        if restart_needed:
            checks.append(
                _item(
                    "ide_backends",
                    "warn",
                    f"IDE backend restart required: {', '.join(restart_needed)}.",
                    "Running IDE backend processes started before proxy was available or point to a stale proxy port.",
                    "Use the safe restart control in IDE Integration Status, then reconnect your IDE.",
                )
            )
        elif unavailable:
            checks.append(
                _item(
                    "ide_backends",
                    "unavailable",
                    f"Process environment verification unavailable for: {', '.join(unavailable)}.",
                )
            )
        elif inherited:
            checks.append(
                _item(
                    "ide_backends",
                    "pass",
                    f"Running IDE backends inherit reverse proxy: {', '.join(inherited)}.",
                )
            )
        else:
            checks.append(
                _item(
                    "ide_backends",
                    "pass",
                    "No outdated IDE backend processes detected.",
                )
            )

    # 9. Target connectivity (GitHub + optional Google OAuth)
    if bridge.enabled and active_profile:
        try:
            gh_res = bridge.test_proxy()
            checks.append(
                _item(
                    "target_connectivity",
                    "pass",
                    f"Proxy connectivity to GitHub succeeded ({gh_res}).",
                )
            )
        except Exception as exc:
            checks.append(
                _item(
                    "target_connectivity",
                    "fail",
                    "Proxy connectivity test to GitHub failed.",
                    str(exc),
                    "Verify your local proxy node and remote tunnel.",
                )
            )
        if include_oauth_check:
            checks.append(_check_oauth_reachability(bridge, active_profile.remote_port))
    else:
        checks.append(
            _item(
                "target_connectivity",
                "skipped",
                "Enable proxy to test remote internet and API connectivity.",
            )
        )

    return {
        "checkedAt": int(time.time() * 1000),
        "engineVersion": engine.version,
        "connected": True,
        "enabled": bool(bridge.enabled),
        "checks": checks,
        "ideStatus": ide_status,
        "shellStatus": shell_status,
    }
