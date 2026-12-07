"""Loopback HTTP service for the SSH Proxy Bridge."""
import hmac
import json
import os
import signal
import socket
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bridge import APP_DIR, ASSET_DIR, Bridge, Profile, ProfileStore, import_ssh_config, unique_imports
from diagnostics import run_diagnostics
from mirrors import RemoteMirrors

ENGINE_VERSION = "1.1.2"
PROTOCOL_VERSION = 2


class Conflict(ValueError):
    pass


def profile_from_json(data):
    profile = Profile(**data)
    for key, value in asdict(profile).items():
        if isinstance(getattr(Profile, key), str) and not isinstance(value, str):
            raise ValueError(f"{key} must be a string")
    return profile.validate()


class Engine:
    def __init__(self, directory=APP_DIR):
        self.version = ENGINE_VERSION
        self.started_at = time.monotonic()
        self.lock = threading.Condition()
        self.stopping = threading.Event()
        self.finished = threading.Event()
        self.store = ProfileStore(directory)
        self.settings_path = directory / "reverse-proxy-settings.json"
        self.logs = deque(maxlen=350)
        self.history = deque(maxlen=30)
        self.host_key_response = None
        self.sample = (time.monotonic(), 0, 0)
        self.proxy_started = 0
        self.bridge = Bridge(self.emit, self.confirm_host_key, directory)
        self.mirrors = RemoteMirrors(self.bridge, ASSET_DIR)
        self.status = dict(
            state="disconnected", activity=None, error=None, localState="unknown",
            activeProfileId=None, relayActive=False, tunnelPort=0, remotePort=None,
            proxyHost=None, proxyPort=None, bytesUp=0, bytesDown=0, upBps=0,
            downBps=0, activeRelays=0, startedAt=None, uptimeSec=0, pendingHostKey=None,
            engineVersion=self.version, ideStatus=None, shellStatus=None,
        )
        self.profiles = []
        try:
            self.profiles = self.store.load()
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            self.emit("log", f"Could not load profiles: {exc}")
            self.profile_load_failed = True
        else:
            self.profile_load_failed = False
        self.settings = {"autoSyncMixedPort": True}
        try:
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if not isinstance(saved, dict) or type(saved.get("autoSyncMixedPort", True)) is not bool:
                raise ValueError("Invalid reverse proxy settings")
            self.settings.update(saved)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            self.emit("log", f"Could not load settings: {exc}")

    def snapshot(self):
        with self.lock:
            return dict(self.status, profiles=[asdict(profile) for profile in self.profiles],
                        globalSettings=self.settings, history30s=list(self.history), logs=list(self.logs))

    def emit(self, event, value):
        # Bridge can call back while holding its lock. Never acquire it from here.
        with self.lock:
            if event == "log":
                self.logs.append({"timestamp": int(time.time() * 1000), "message": value})
            elif event == "remote_port":
                profile_id, port = value
                updated = [replace(profile, remote_port=port) if profile.id == profile_id else profile
                           for profile in self.profiles]
                self.status["remotePort"] = port
                if updated != self.profiles:
                    try:
                        self.save_profiles(updated)
                    except (OSError, Conflict) as exc:
                        self.emit("log", f"Could not save the assigned remote port: {exc}")
            elif event == "state":
                self.status.update(state=value, relayActive=self.bridge.relay_active if value == "enabled" else False,
                                   tunnelPort=self.bridge.tunnel_port if value == "enabled" else 0)
                if value == "disconnected":
                    self.status.update(
                        activeProfileId=None, remotePort=None, proxyHost=None, proxyPort=None,
                        ideStatus=None, shellStatus=None,
                    )
                if value == "enabled":
                    now = time.monotonic()
                    self.proxy_started = now
                    self.sample = (now, 0, 0)
                    self.history.clear()
                    self.status.update(startedAt=int(time.time() * 1000), uptimeSec=0, bytesUp=0,
                                       bytesDown=0, upBps=0, downBps=0)
                else:
                    self.status.update(startedAt=None, uptimeSec=0, activeRelays=0, upBps=0, downBps=0)

    def ticker(self):
        while not self.stopping.wait(1):
            with self.lock:
                now = time.monotonic()
                previous, last_up, last_down = self.sample
                up, down = self.bridge.bytes_up, self.bridge.bytes_down
                self.sample = (now, up, down)
                enabled = self.status["state"] == "enabled"
                up_bps = round(max(0, up - last_up) / (now - previous)) if enabled else 0
                down_bps = round(max(0, down - last_down) / (now - previous)) if enabled else 0
                self.history.append({"up": up_bps, "down": down_bps})
                self.status.update(bytesUp=up, bytesDown=down, upBps=up_bps, downBps=down_bps,
                                   activeRelays=self.bridge.active_relays if enabled else 0,
                                   uptimeSec=int(now - self.proxy_started) if enabled else 0)

    def save_profiles(self, profiles):
        if self.profile_load_failed:
            raise Conflict("Profiles could not be loaded. Repair profiles.json and restart the service.")
        self.store.save(profiles)
        self.profiles = profiles

    def save_profile(self, data):
        profile = profile_from_json(data.get("profile", data))
        with self.lock:
            updated = [entry for entry in self.profiles if entry.id != profile.id]
            index = next((i for i, entry in enumerate(self.profiles) if entry.id == profile.id), len(updated))
            updated.insert(index, profile)
            self.save_profiles(updated)
            return {"profile": asdict(profile), "profiles": [asdict(entry) for entry in self.profiles]}

    def delete_profile(self, data):
        with self.lock:
            if self.status["state"] != "disconnected" or self.status["activity"]:
                raise Conflict("Disconnect before deleting a profile")
            self.save_profiles([profile for profile in self.profiles if profile.id != data["id"]])
            return {"profiles": [asdict(profile) for profile in self.profiles]}

    def import_profiles(self, data):
        incoming, skipped = import_ssh_config(Path(data["path"]).expanduser())
        with self.lock:
            added, duplicates = unique_imports(self.profiles, incoming)
            if added:
                self.save_profiles(self.profiles + added)
            return dict(added=[asdict(profile) for profile in added],
                        duplicates=[asdict(profile) for profile in duplicates], skipped=skipped,
                        profiles=[asdict(profile) for profile in self.profiles])

    def update_settings(self, data):
        if type(data.get("autoSyncMixedPort", True)) is not bool:
            raise ValueError("autoSyncMixedPort must be a boolean")
        with self.lock:
            settings = self.settings | data
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.settings_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.settings_path)
            self.settings = settings
            return {"globalSettings": settings}

    def confirm_host_key(self, hostname, algorithm, fingerprint):
        response = threading.Event()
        with self.lock:
            if self.stopping.is_set():
                return False
            self.host_key_response = (response, False)
            self.status["pendingHostKey"] = dict(requestId=uuid.uuid4().hex, hostname=hostname,
                                                 algorithm=algorithm, fingerprint=fingerprint)
        response.wait()
        with self.lock:
            accepted = self.host_key_response[1]
            self.host_key_response = None
            self.status["pendingHostKey"] = None
            return accepted and not self.stopping.is_set()

    def respond_host_key(self, data):
        if type(data["accept"]) is not bool:
            raise ValueError("accept must be a boolean")
        with self.lock:
            pending = self.status["pendingHostKey"]
            if not pending or pending["requestId"] != data["requestId"]:
                raise Conflict("Host key confirmation is no longer pending")
            response, _ = self.host_key_response
            if response.is_set():
                raise Conflict("Host key confirmation was already answered")
            self.host_key_response = (response, data["accept"])
            response.set()
        return {"ok": True}

    def run_action(self, name, action):
        try:
            return action()
        except Exception as exc:
            with self.lock:
                self.status["error"] = str(exc)
                if name == "connect":
                    self.emit("state", "disconnected")
                self.emit("log", str(exc))
            raise
        finally:
            with self.lock:
                self.status["activity"] = None
                self.lock.notify_all()

    def action(self, name, action, background=True, profile=None):
        with self.lock:
            if self.stopping.is_set() or self.status["activity"]:
                raise Conflict("The bridge is busy")
            if name == "connect":
                if self.status["state"] != "disconnected":
                    raise Conflict("Disconnect before starting another connection")
                self.status.update(state="connecting", activeProfileId=profile.id, remotePort=profile.remote_port,
                                   proxyHost=profile.proxy_host, proxyPort=profile.proxy_port)
            self.status.update(activity=name, error=None)
        if background:
            def worker():
                try:
                    self.run_action(name, action)
                except Exception:
                    # The error is already available in the state and log.
                    pass

            threading.Thread(target=worker, daemon=True).start()
            return {"ok": True}
        return {"ok": True, "result": self.run_action(name, action)}

    def connect(self, data):
        secret = data.get("secret", "")
        if not isinstance(secret, str):
            raise ValueError("secret must be a string")
        with self.lock:
            if "profile" in data:
                profile = profile_from_json(data["profile"])
            else:
                stored = next((profile for profile in self.profiles if profile.id == data["profileId"]), None)
                if stored is None:
                    raise ValueError("Profile not found")
                profile = replace(stored).validate()
            return self.action("connect", lambda: self.bridge.connect(profile, secret), profile=profile)

    def probe_local(self, data):
        host, port = data["host"], data["port"]
        if not isinstance(host, str) or not host.strip() or type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("A host and a port between 1 and 65535 are required")
        try:
            with socket.create_connection((host, port), timeout=2):
                reachable = True
        except OSError:
            reachable = False
        state = "reachable" if reachable else "unreachable"
        with self.lock:
            self.status["localState"] = state
        return {"reachable": reachable, "localState": state}

    def call_mirrors(self, data):
        operation, args = data["operation"], data.get("args") or {}
        if not isinstance(operation, str) or not isinstance(args, dict) or "operation" in args:
            raise ValueError("A mirror operation and an args object are required")
        return self.action("mirrors", lambda: self.mirrors.call(operation, **args), background=False)

    def clear_logs(self, _):
        with self.lock:
            self.logs.clear()
        return {"ok": True}

    def inspect_ide(self, _):
        result = self.bridge.inspect_ide_status()
        with self.lock:
            self.status["ideStatus"] = result
            self.status["shellStatus"] = result.get("shell")
        return result

    def restart_ide(self, data):
        if data.get("confirm") is not True:
            raise ValueError("Explicit user confirmation is required before restarting an IDE backend")
        target = data.get("target")
        if not isinstance(target, str) or not target:
            raise ValueError("A valid IDE target is required")
        pids = data.get("pids")
        if pids is not None and (not isinstance(pids, list) or not all(type(p) is int for p in pids)):
            raise ValueError("pids must be a list of integers")
        result = self.bridge.restart_ide_backend(target, pids)
        try:
            refreshed = self.bridge.inspect_ide_status()
            with self.lock:
                self.status["ideStatus"] = refreshed
                self.status["shellStatus"] = refreshed.get("shell")
            result["ideStatus"] = refreshed
        except Exception:
            pass
        return result

    def run_diagnostics(self, data):
        include_oauth = bool(data.get("includeOauthCheck", False))
        return run_diagnostics(self, include_oauth_check=include_oauth)

    def health(self):
        return {
            "ok": not self.stopping.is_set(),
            "pid": os.getpid(),
            "version": self.version,
            "protocol": PROTOCOL_VERSION,
            "uptimeSec": int(max(0.0, time.monotonic() - self.started_at)),
            "stopping": self.stopping.is_set(),
        }

    def shutdown(self, stop_server, *, activity_timeout: float = 3.0, disconnect_timeout: float = 2.5):
        with self.lock:
            if self.stopping.is_set():
                return
            self.stopping.set()
            if self.host_key_response:
                self.host_key_response[0].set()
            self.lock.notify_all()
        try:
            self.bridge.request_stop()
            stop_server()
            with self.lock:
                self.lock.wait_for(lambda: not self.status["activity"], timeout=activity_timeout)
            disconnect_done = threading.Event()
            disconnect_err: list[Exception] = []

            def run_disconnect():
                try:
                    try:
                        self.bridge.disconnect(timeout=disconnect_timeout)
                    except TypeError:
                        self.bridge.disconnect()
                except Exception as exc:
                    disconnect_err.append(exc)
                finally:
                    disconnect_done.set()

            threading.Thread(target=run_disconnect, daemon=True).start()
            disconnect_done.wait(timeout=disconnect_timeout + 0.5)
            if disconnect_err:
                raise disconnect_err[0]
        except Exception as exc:
            self.emit("log", f"Bridge shutdown failed: {exc}")
        finally:
            self.finished.set()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, token, engine):
        if not token:
            raise ValueError("SPB_TOKEN is required")
        self.token = token.encode()
        self.engine = engine
        self._serving = threading.Event()
        self.actions = {
            "/profiles/save": engine.save_profile,
            "/profiles/delete": engine.delete_profile,
            "/profiles/import": engine.import_profiles,
            "/settings": engine.update_settings,
            "/connect": engine.connect,
            "/probe-local": engine.probe_local,
            "/hostkey/respond": engine.respond_host_key,
            "/logs/clear": engine.clear_logs,
            "/mirrors/call": engine.call_mirrors,
            "/ide/inspect": engine.inspect_ide,
            "/ide/restart": engine.restart_ide,
            "/diagnostics/run": engine.run_diagnostics,
        }
        super().__init__(("127.0.0.1", 0), Handler)

    def serve_forever(self, poll_interval=0.25):
        self._serving.set()
        super().serve_forever(poll_interval=poll_interval)

    def _safe_shutdown_http(self):
        if self._serving.is_set():
            self.shutdown()

    def stop(self):
        self.engine.shutdown(self._safe_shutdown_http)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_json(self, status, result):
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def authenticated(self):
        token = self.headers.get("X-SPB-Token", "").encode()
        if hmac.compare_digest(token, self.server.token):
            return True
        self.send_json(401, {"error": "Invalid sidecar token"})
        return False

    def do_GET(self):
        if not self.authenticated():
            return
        if self.path == "/health":
            self.send_json(200, self.server.engine.health())
        elif self.path == "/state":
            self.send_json(200, self.server.engine.snapshot())
        else:
            self.send_json(404, {"error": "Unknown endpoint"})

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 <= length <= 1024 * 1024:
            raise ValueError("Request body exceeds 1 MiB")
        self.connection.settimeout(5)
        data = json.loads(self.rfile.read(length)) if length else {}
        if not isinstance(data, dict):
            raise ValueError("Request body must be a JSON object")
        # Reject NaN and Infinity before they can enter persisted settings.
        json.dumps(data, allow_nan=False)
        return data

    def do_POST(self):
        if not self.authenticated():
            return
        if self.path == "/shutdown":
            try:
                self.send_json(200, {"ok": True})
            finally:
                # Run shutdown off the handler thread so the HTTP response flushes cleanly.
                threading.Thread(target=self.server.stop, daemon=True).start()
            return
        engine = self.server.engine
        name = self.path.removeprefix("/")
        try:
            data = self.read_json()
            if self.path in self.server.actions:
                result = self.server.actions[self.path](data)
            elif name in {"enable", "disable", "disconnect", "test-proxy", "uninstall"}:
                action = getattr(engine.bridge, name.replace("-", "_"))
                result = engine.action(name, action, background=name != "test-proxy")
            else:
                self.send_json(404, {"error": "Unknown endpoint"})
                return
        except Conflict as exc:
            self.send_json(409, {"error": str(exc)})
        except (ValueError, TypeError, KeyError) as exc:
            self.send_json(400, {"error": str(exc)})
        except Exception as exc:
            self.send_json(500, {"error": str(exc)})
        else:
            self.send_json(200, result)


def main():
    token = os.environ.get("SPB_TOKEN")
    if not token:
        sys.exit("SPB_TOKEN is required")
    # Reserve stdout exclusively for the single-line JSON handshake so third-party
    # warnings or prints can never corrupt the sidecar protocol.
    handshake_out = sys.stdout
    sys.stdout = sys.stderr

    engine = Engine()
    with Server(token, engine) as server:
        def watch_parent():
            try:
                # Drain any input without interpreting it as commands.
                while os.read(sys.stdin.fileno(), 4096):
                    pass
            except OSError:
                pass
            finally:
                server.stop()

        def handle_signal(_signum, _frame):
            threading.Thread(target=server.stop, daemon=True).start()

        for sig_name in ("SIGTERM", "SIGINT"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, handle_signal)
                except (OSError, ValueError):
                    pass

        serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
        serve_thread.start()
        server._serving.wait(timeout=2.0)

        threading.Thread(target=engine.ticker, daemon=True).start()
        threading.Thread(target=watch_parent, daemon=True).start()

        handshake = {
            "port": server.server_port,
            "pid": os.getpid(),
            "version": ENGINE_VERSION,
            "protocol": PROTOCOL_VERSION,
        }
        handshake_out.write(json.dumps(handshake) + "\n")
        handshake_out.flush()

        engine.finished.wait()
        serve_thread.join(timeout=2.0)


if __name__ == "__main__":
    main()
