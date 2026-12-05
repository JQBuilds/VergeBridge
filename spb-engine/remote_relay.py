#!/usr/bin/env python3
"""Per-user loopback TCP relay for SSH Proxy Bridge.

Listens on a fixed loopback port (127.0.0.1:<stable_port>) and forwards each
connection dynamically to the active SSH reverse-tunnel port recorded in
~/.config/ssh-proxy-bridge/tunnel. This keeps long-running processes
(Antigravity language_server, VS Code / Codex extensions, background daemons)
working seamlessly across SSH reconnects and ephemeral tunnel port rotations
without needing restarts or config edits.
"""
from __future__ import annotations

import errno
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

RELAY_VERSION = "1"
CHUNK_SIZE = 256 * 1024
MAX_CONCURRENT = 512


def _base_dir() -> Path:
    return Path.home() / ".config" / "ssh-proxy-bridge"


def _pid_file() -> Path:
    return _base_dir() / "relay.pid"


def _tunnel_file() -> Path:
    return _base_dir() / "tunnel"


def _read_pid_record() -> tuple[int, int, str] | None:
    try:
        parts = _pid_file().read_text(encoding="utf-8").strip().split()
        if len(parts) >= 2:
            pid = int(parts[0])
            port = int(parts[1])
            ver = parts[2] if len(parts) >= 3 else ""
            return pid, port, ver
    except Exception:
        pass
    return None


def _is_our_process(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    cmdline_path = Path(f"/proc/{pid}/cmdline")
    if cmdline_path.is_file():
        try:
            cmdline = cmdline_path.read_bytes().decode("utf-8", "replace")
            return "relay.py" in cmdline or "remote_relay.py" in cmdline
        except OSError:
            return False
    return True


def _is_loopback_listening(port: int) -> bool:
    port_hex = f"{port:04X}"
    tcp_file = Path("/proc/net/tcp")
    if tcp_file.is_file():
        try:
            for line in tcp_file.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                cols = line.split()
                if len(cols) >= 4 and cols[3].upper() == "0A":
                    addr, hex_p = cols[1].rsplit(":", 1)
                    if hex_p.upper() == port_hex and addr.upper() == "0100007F":
                        return True
            return False
        except OSError:
            pass
    # Fallback when /proc/net/tcp is unavailable (e.g. non-Linux unit tests).
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        try:
            probe.connect(("127.0.0.1", port))
            return True
        except OSError:
            return False


def read_active_tunnel_port(listen_port: int, tunnel_path: Path | None = None) -> int | None:
    path = tunnel_path or _tunnel_file()
    try:
        parts = path.read_text(encoding="utf-8").strip().split()
        if len(parts) < 3:
            return None
        target_port = int(parts[1])
        expiry = int(parts[2])
    except Exception:
        return None
    if not (1024 <= target_port <= 65535):
        return None
    if target_port == listen_port:
        return None
    if expiry <= int(time.time()):
        return None
    return target_port


def _stop_pid(pid: int, timeout: float = 2.0) -> None:
    if not _is_our_process(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _is_our_process(pid):
            return
        time.sleep(0.05)


class RelayServer:
    def __init__(self, listen_port: int, base_dir: Path | None = None):
        self.listen_port = listen_port
        self.base_dir = base_dir or _base_dir()
        self.tunnel_path = self.base_dir / "tunnel"
        self.pid_path = self.base_dir / "relay.pid"
        self.stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active_count = 0
        self.server_sock: socket.socket | None = None

    def bind(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", self.listen_port))
        sock.listen(128)
        sock.settimeout(0.5)
        self.listen_port = sock.getsockname()[1]
        self.server_sock = sock
        return self.listen_port

    def _write_pid(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.pid_path.with_suffix(".tmp")
        tmp.write_text(f"{os.getpid()} {self.listen_port} {RELAY_VERSION}\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.pid_path)

    def _cleanup_pid(self) -> None:
        try:
            rec = _read_pid_record()
            if rec and rec[0] == os.getpid():
                self.pid_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _handle_client(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            target_port = read_active_tunnel_port(self.listen_port, self.tunnel_path)
            if target_port is None:
                return
            client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            upstream = socket.create_connection(("127.0.0.1", target_port), timeout=5)
            upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            client.settimeout(None)
            upstream.settimeout(None)

            def pump(src: socket.socket, dst: socket.socket) -> None:
                try:
                    while not self.stop_event.is_set():
                        data = src.recv(CHUNK_SIZE)
                        if not data:
                            break
                        dst.sendall(data)
                except OSError:
                    pass
                finally:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass

            t = threading.Thread(target=pump, args=(client, upstream), daemon=True)
            t.start()
            pump(upstream, client)
            t.join(timeout=5)
        except OSError:
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass
            with self._lock:
                self._active_count -= 1

    def serve_forever(self, write_pid: bool = True) -> None:
        if self.server_sock is None:
            self.bind()
        if write_pid:
            self._write_pid()
        try:
            while not self.stop_event.is_set():
                try:
                    conn, _addr = self.server_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with self._lock:
                    if self._active_count >= MAX_CONCURRENT:
                        conn.close()
                        continue
                    self._active_count += 1
                threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()
        finally:
            if self.server_sock is not None:
                try:
                    self.server_sock.close()
                except OSError:
                    pass
            if write_pid:
                self._cleanup_pid()

    def stop(self) -> None:
        self.stop_event.set()
        if self.server_sock is not None:
            try:
                self.server_sock.close()
            except OSError:
                pass


def cmd_serve(port: int) -> int:
    server = RelayServer(port)
    try:
        server.bind()
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            return 10
        return 11

    def _on_signal(_signum, _frame):
        server.stop()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    server.serve_forever(write_pid=True)
    return 0


def cmd_ensure(port: int) -> int:
    if not (1024 <= port <= 65535):
        print("FALLBACK:invalid_port")
        return 0
    rec = _read_pid_record()
    if rec:
        old_pid, old_port, old_ver = rec
        if _is_our_process(old_pid):
            if old_port == port and old_ver == RELAY_VERSION and _is_loopback_listening(port):
                print(f"OK {old_pid}")
                return 0
            _stop_pid(old_pid)
        else:
            _pid_file().unlink(missing_ok=True)

    # Probe bind before spawning to detect unrelated port owners immediately.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind(("127.0.0.1", port))
    except OSError:
        print("FALLBACK:port_in_use")
        return 0
    finally:
        probe.close()

    script_path = str(Path(__file__).resolve())
    proc = subprocess.Popen(
        [sys.executable, script_path, "serve", str(port)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            print("FALLBACK:port_in_use" if rc == 10 else f"FALLBACK:spawn_exit_{rc}")
            return 0
        rec = _read_pid_record()
        if rec and rec[0] == proc.pid and rec[1] == port and _is_loopback_listening(port):
            print(f"OK {proc.pid}")
            return 0
        time.sleep(0.05)
    _stop_pid(proc.pid)
    print("FALLBACK:startup_timeout")
    return 0


def cmd_stop() -> int:
    rec = _read_pid_record()
    if rec:
        _stop_pid(rec[0])
    _pid_file().unlink(missing_ok=True)
    _tunnel_file().unlink(missing_ok=True)
    print("STOPPED")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 2
    action = argv[1]
    if action == "ensure" and len(argv) == 3:
        return cmd_ensure(int(argv[2]))
    if action == "serve" and len(argv) == 3:
        return cmd_serve(int(argv[2]))
    if action == "stop":
        return cmd_stop()
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
