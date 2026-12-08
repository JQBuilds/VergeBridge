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

from bridge import (
    APP_DIR,
    ASSET_DIR,
    Bridge,
    Profile,
    ProfileStore,
    classify_imports,
    import_ssh_config_detailed,
)
from diagnostics import run_diagnostics
from mirrors import RemoteMirrors
from ssh_auth import SshAgentCache, inspect_profile_auth_status
from ssh_config_sync import (
    SSH_MANAGED_FIELDS,
    SshConfigCache,
    apply_ssh_config_to_profile,
    compute_profile_sync_status,
    default_ssh_paths,
    diff_profile_vs_entry,
    inspect_key_path,
)

ENGINE_VERSION = "1.2.3"
PROTOCOL_VERSION = 2


class Conflict(ValueError):
    pass


def profile_from_json(data, *, allow_missing_key: bool = False):
    profile = Profile(**data)
    for key, value in asdict(profile).items():
        if isinstance(getattr(Profile, key, None), str) and not isinstance(value, str):
            raise ValueError(f"{key} must be a string")
    return profile.validate(allow_missing_key=allow_missing_key)


class Engine:
    def __init__(self, directory=APP_DIR):
        self.version = ENGINE_VERSION
        self.started_at = time.monotonic()
        self.lock = threading.Condition()
        self.stopping = threading.Event()
        self.finished = threading.Event()
        self.store = ProfileStore(directory)
        self.settings_path = directory / "reverse-proxy-settings.json"
        self.ssh_config_cache = SshConfigCache()
        self.agent_cache = SshAgentCache(ttl_sec=2.0)
        self.default_ssh_config_path = Path.home() / ".ssh" / "config"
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
            if "lastSelectedProfileId" in saved and saved["lastSelectedProfileId"] is not None and not isinstance(saved["lastSelectedProfileId"], str):
                raise ValueError("Invalid lastSelectedProfileId")
            if "lastKeyDirectory" in saved and saved["lastKeyDirectory"] is not None and not isinstance(saved["lastKeyDirectory"], str):
                raise ValueError("Invalid lastKeyDirectory")
            self.settings.update(saved)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            self.emit("log", f"Could not load settings: {exc}")

    def _write_settings(self, settings: dict):
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(settings, ensure_ascii=False, indent=2)
        temporary = self.settings_path.parent / f".settings.{uuid.uuid4().hex}.tmp"
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.settings_path)
        finally:
            try:
                if temporary.exists():
                    temporary.unlink()
            except OSError:
                pass
        self.settings = settings

    def _remember_key_directory(self, key_path: str):
        info = inspect_key_path(key_path)
        if info["status"] == "valid" and info["parentDir"]:
            if self.settings.get("lastKeyDirectory") != info["parentDir"]:
                try:
                    self._write_settings(self.settings | {"lastKeyDirectory": info["parentDir"]})
                except OSError:
                    pass

    def _profile_sync_statuses(self, agent_info=None) -> dict[str, dict]:
        info = agent_info if agent_info is not None else self.agent_cache.get()
        statuses: dict[str, dict] = {}
        for profile in self.profiles:
            entry = compute_profile_sync_status(
                profile, self.ssh_config_cache, self.default_ssh_config_path
            )
            entry["authStatus"] = inspect_profile_auth_status(profile, info)
            statuses[profile.id] = entry
        return statuses

    def snapshot(self):
        agent_info = self.agent_cache.get()
        with self.lock:
            ssh_paths = default_ssh_paths()
            return dict(
                self.status,
                profiles=[asdict(profile) for profile in self.profiles],
                profileSyncStatuses=self._profile_sync_statuses(agent_info),
                sshAgent=agent_info.to_public_dict(),
                defaultSshDir=ssh_paths["defaultSshDir"],
                defaultSshConfigPath=ssh_paths["defaultSshConfigPath"],
                globalSettings=self.settings,
                history30s=list(self.history),
                logs=list(self.logs),
            )

    def refresh_ssh_agent(self, _):
        self.agent_cache.invalidate()
        agent_info = self.agent_cache.get(force=True)
        with self.lock:
            return {
                "sshAgent": agent_info.to_public_dict(),
                "profileSyncStatuses": self._profile_sync_statuses(agent_info),
            }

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
        raw = dict(data.get("profile", data))
        with self.lock:
            existing = next((entry for entry in self.profiles if entry.id == raw.get("id")), None)
            if existing is not None:
                for meta_field in (
                    "config_source",
                    "ssh_config_path",
                    "ssh_host_alias",
                    "identity_files",
                    "identities_only",
                    "manual_overrides",
                    "last_synced_at",
                ):
                    if meta_field not in raw:
                        raw[meta_field] = getattr(existing, meta_field)
            profile = profile_from_json(raw)
            updated = [entry for entry in self.profiles if entry.id != profile.id]
            index = next((i for i, entry in enumerate(self.profiles) if entry.id == profile.id), len(updated))
            updated.insert(index, profile)
            self.save_profiles(updated)
            if profile.auth == "SSH 密钥 / Agent" and profile.key_path:
                self._remember_key_directory(profile.key_path)
            return {"profile": asdict(profile), "profiles": [asdict(entry) for entry in self.profiles]}

    def patch_profile(self, data):
        profile_id = data.get("id") or data.get("profileId")
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise ValueError("Profile id is required")
        patch = data.get("patch")
        if not isinstance(patch, dict) or not patch:
            raise ValueError("patch must be a non-empty object")
        allowed_patch_fields = {
            "key_path",
            "auth",
            "config_source",
            "ssh_config_path",
            "ssh_host_alias",
            "manual_overrides",
            "host",
            "port",
            "username",
            "identity_files",
            "identities_only",
        }
        unknown = [k for k in patch if k not in allowed_patch_fields]
        if unknown:
            raise ValueError(f"Unsupported patch fields: {', '.join(sorted(unknown))}")

        mark_override = bool(data.get("markManualOverride", False))
        clear_overrides = bool(data.get("clearOverrides", False))

        with self.lock:
            index = next((i for i, entry in enumerate(self.profiles) if entry.id == profile_id), None)
            if index is None:
                raise ValueError("Profile not found")
            existing = self.profiles[index]
            merged = asdict(existing)
            merged.update(patch)

            # Validate key_path strictly whenever key_path is explicitly patched.
            key_patched = "key_path" in patch
            effective_auth = merged.get("auth", existing.auth)
            if key_patched:
                if not isinstance(merged["key_path"], str):
                    raise ValueError("key_path must be a string")
                if effective_auth == "SSH 密钥 / Agent" and merged["key_path"].strip():
                    info = inspect_key_path(merged["key_path"])
                    if info["status"] != "valid":
                        raise ValueError(info["reason"] or "找不到选中的 SSH 私钥文件")

            overrides = set(merged.get("manual_overrides") or [])
            if clear_overrides:
                overrides.clear()
            elif mark_override and merged.get("config_source") == "ssh_config":
                for field_name in patch:
                    if field_name in SSH_MANAGED_FIELDS:
                        overrides.add(field_name)
            merged["manual_overrides"] = sorted(overrides)

            # Only require the key file to exist on disk if key_path is being patched.
            # This lets users switch config_source or edit other metadata on a profile
            # whose legacy key_path is currently missing.
            candidate = profile_from_json(merged, allow_missing_key=not key_patched)

            updated = list(self.profiles)
            updated[index] = candidate
            self.save_profiles(updated)
            if key_patched and candidate.auth == "SSH 密钥 / Agent" and candidate.key_path:
                self._remember_key_directory(candidate.key_path)
            return {
                "profile": asdict(candidate),
                "profiles": [asdict(entry) for entry in self.profiles],
                "profileSyncStatuses": self._profile_sync_statuses(),
                "savedAt": int(time.time() * 1000),
            }

    def validate_key(self, data):
        path = data.get("path", "")
        if not isinstance(path, str):
            raise ValueError("path must be a string")
        return inspect_key_path(path)

    def refresh_ssh_config(self, data):
        raw_path = data.get("path")
        if raw_path is not None and not isinstance(raw_path, str):
            raise ValueError("path must be a string")
        with self.lock:
            self.ssh_config_cache.invalidate(Path(raw_path) if raw_path else None)
            statuses = self._profile_sync_statuses()
            warnings: list[str] = []
            for st in statuses.values():
                for w in st.get("warnings") or []:
                    if w not in warnings:
                        warnings.append(w)
            return {"profileSyncStatuses": statuses, "warnings": warnings}

    def sync_ssh_config(self, data):
        profile_id = data.get("profileId")
        profile_ids = data.get("profileIds")
        all_linked = bool(data.get("allLinked", False))
        include_legacy = bool(data.get("includeLegacy", False))
        link_legacy = bool(data.get("linkLegacy", False))
        clear_overrides = bool(data.get("clearOverrides", False))
        respect_overrides = bool(data.get("respectOverrides", True))
        explicit_alias = data.get("alias")
        explicit_cfg_path = data.get("sshConfigPath")

        if explicit_alias is not None and not isinstance(explicit_alias, str):
            raise ValueError("alias must be a string")
        if explicit_cfg_path is not None and not isinstance(explicit_cfg_path, str):
            raise ValueError("sshConfigPath must be a string")

        with self.lock:
            self.ssh_config_cache.invalidate()
            targets: list[Profile] = []
            if isinstance(profile_id, str) and profile_id:
                found = next((p for p in self.profiles if p.id == profile_id), None)
                if found is None:
                    raise ValueError("Profile not found")
                targets = [found]
            elif isinstance(profile_ids, list):
                id_set = set(profile_ids)
                targets = [p for p in self.profiles if p.id in id_set]
            elif all_linked:
                targets = [
                    p
                    for p in self.profiles
                    if (p.config_source == "ssh_config" and p.ssh_host_alias)
                    or (include_legacy and p.config_source == "manual")
                ]
            else:
                raise ValueError("profileId, profileIds, or allLinked is required")

            updated_records: list[dict] = []
            skipped_records: list[dict] = []
            conflict_records: list[dict] = []
            failed_records: list[dict] = []

            new_profiles = list(self.profiles)
            changed_any = False

            for profile in targets:
                idx = next((i for i, p in enumerate(new_profiles) if p.id == profile.id), None)
                if idx is None:
                    continue
                is_legacy_target = profile.config_source != "ssh_config"
                if is_legacy_target and not (link_legacy or include_legacy):
                    skipped_records.append({
                        "profileId": profile.id,
                        "name": profile.name,
                        "reason": "manual_profile",
                    })
                    continue

                cfg_path = (
                    Path(explicit_cfg_path).expanduser()
                    if explicit_cfg_path
                    else (
                        Path(profile.ssh_config_path).expanduser()
                        if profile.ssh_config_path
                        else self.default_ssh_config_path
                    )
                )
                alias = (
                    explicit_alias.strip()
                    if explicit_alias and len(targets) == 1
                    else (profile.ssh_host_alias or profile.name)
                )
                parsed = self.ssh_config_cache.get(cfg_path)
                if parsed.error:
                    failed_records.append({
                        "profileId": profile.id,
                        "name": profile.name,
                        "alias": alias,
                        "reason": parsed.error,
                    })
                    continue
                if alias in parsed.skipped:
                    failed_records.append({
                        "profileId": profile.id,
                        "name": profile.name,
                        "alias": alias,
                        "reason": parsed.skipped[alias],
                    })
                    continue
                entry = parsed.hosts.get(alias)
                if entry is None:
                    if is_legacy_target and include_legacy and not profile_id:
                        skipped_records.append({
                            "profileId": profile.id,
                            "name": profile.name,
                            "reason": "no_matching_host",
                        })
                    else:
                        failed_records.append({
                            "profileId": profile.id,
                            "name": profile.name,
                            "alias": alias,
                            "reason": f"Host alias '{alias}' not found in {cfg_path}",
                        })
                    continue

                changes = diff_profile_vs_entry(profile, entry)
                overridden_changes = (
                    [c for c in changes if c["overridden"]]
                    if (respect_overrides and not clear_overrides)
                    else []
                )
                applied_changes = (
                    [c for c in changes if not c["overridden"]]
                    if (respect_overrides and not clear_overrides)
                    else changes
                )
                if overridden_changes:
                    conflict_records.append({
                        "profileId": profile.id,
                        "name": profile.name,
                        "alias": alias,
                        "changes": overridden_changes,
                    })

                should_link = link_legacy or (include_legacy and is_legacy_target)
                if not applied_changes and not (should_link and profile.config_source != "ssh_config"):
                    skipped_records.append({
                        "profileId": profile.id,
                        "name": profile.name,
                        "alias": alias,
                        "reason": "already_in_sync",
                    })
                    continue

                synced = apply_ssh_config_to_profile(
                    profile,
                    entry,
                    ssh_config_path=parsed.path,
                    respect_overrides=respect_overrides,
                    clear_overrides=clear_overrides,
                    link_source=should_link,
                ).validate(allow_missing_key=True)
                new_profiles[idx] = synced
                changed_any = True
                updated_records.append({
                    "profileId": synced.id,
                    "name": synced.name,
                    "alias": alias,
                    "changes": applied_changes,
                })
                if synced.auth == "SSH 密钥 / Agent" and synced.key_path:
                    self._remember_key_directory(synced.key_path)

            if changed_any:
                self.save_profiles(new_profiles)
                names = ", ".join(item["name"] for item in updated_records)
                self.emit("log", f"已从 SSH Config 同步 {len(updated_records)} 个服务器配置：{names}")

            return {
                "updated": updated_records,
                "skipped": skipped_records,
                "conflicts": conflict_records,
                "failed": failed_records,
                "profiles": [asdict(entry) for entry in self.profiles],
                "profileSyncStatuses": self._profile_sync_statuses(),
            }

    def delete_profile(self, data):
        with self.lock:
            if self.status["state"] != "disconnected" or self.status["activity"]:
                raise Conflict("Disconnect before deleting a profile")
            remaining = [profile for profile in self.profiles if profile.id != data["id"]]
            self.save_profiles(remaining)
            if self.settings.get("lastSelectedProfileId") == data["id"]:
                next_id = remaining[0].id if remaining else None
                try:
                    self._write_settings(self.settings | {"lastSelectedProfileId": next_id})
                except OSError:
                    pass
            return {"profiles": [asdict(profile) for profile in self.profiles]}

    def import_profiles(self, data):
        cfg_path = Path(data["path"]).expanduser()
        incoming, skipped, warnings, host_entries = import_ssh_config_detailed(cfg_path)
        with self.lock:
            self.ssh_config_cache.invalidate(cfg_path)
            added, duplicates, updatable = classify_imports(self.profiles, incoming, host_entries)
            if added:
                self.save_profiles(self.profiles + added)
            return dict(
                added=[asdict(profile) for profile in added],
                duplicates=[asdict(profile) for profile in duplicates],
                updatable=updatable,
                skipped=skipped,
                warnings=warnings,
                profiles=[asdict(profile) for profile in self.profiles],
                profileSyncStatuses=self._profile_sync_statuses(),
            )

    def update_settings(self, data):
        if "autoSyncMixedPort" in data and type(data["autoSyncMixedPort"]) is not bool:
            raise ValueError("autoSyncMixedPort must be a boolean")
        if "lastSelectedProfileId" in data and data["lastSelectedProfileId"] is not None and not isinstance(data["lastSelectedProfileId"], str):
            raise ValueError("lastSelectedProfileId must be a string or null")
        if "lastKeyDirectory" in data and data["lastKeyDirectory"] is not None and not isinstance(data["lastKeyDirectory"], str):
            raise ValueError("lastKeyDirectory must be a string or null")
        with self.lock:
            settings = self.settings | data
            self._write_settings(settings)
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
        persist_key = bool(data.get("persistKey", True))
        with self.lock:
            stored_index = None
            stored = None
            if "profile" in data:
                raw_profile = dict(data["profile"])
                if raw_profile.get("id"):
                    stored_index = next(
                        (i for i, p in enumerate(self.profiles) if p.id == raw_profile["id"]),
                        None,
                    )
                    if stored_index is not None:
                        stored = self.profiles[stored_index]
                        for meta_field in (
                            "config_source",
                            "ssh_config_path",
                            "ssh_host_alias",
                            "identity_files",
                            "identities_only",
                            "manual_overrides",
                            "last_synced_at",
                        ):
                            if meta_field not in raw_profile:
                                raw_profile[meta_field] = getattr(stored, meta_field)
                profile = profile_from_json(raw_profile)
            else:
                stored_index = next(
                    (i for i, p in enumerate(self.profiles) if p.id == data["profileId"]),
                    None,
                )
                if stored_index is None:
                    raise ValueError("Profile not found")
                stored = self.profiles[stored_index]
                profile = replace(stored)

            # 1. Persist updated key_path/auth on Connect for saved profiles so restarting
            #    VergeBridge never reverts to a stale key path.
            if stored is not None and stored_index is not None and persist_key:
                key_changed = profile.key_path != stored.key_path
                auth_changed = profile.auth != stored.auth
                if key_changed or auth_changed:
                    overrides = set(stored.manual_overrides or [])
                    if key_changed and stored.config_source == "ssh_config":
                        overrides.add("key_path")
                    persisted_stored = replace(
                        stored,
                        key_path=profile.key_path,
                        auth=profile.auth,
                        manual_overrides=sorted(overrides),
                    )
                    updated_list = list(self.profiles)
                    updated_list[stored_index] = persisted_stored
                    self.save_profiles(updated_list)
                    stored = persisted_stored
                    profile = replace(profile, manual_overrides=persisted_stored.manual_overrides)
                    if profile.auth == "SSH 密钥 / Agent" and profile.key_path:
                        self._remember_key_directory(profile.key_path)

            # 2. Pre-connect auto-sync for profiles linked to SSH Config.
            if profile.config_source == "ssh_config" and profile.ssh_host_alias:
                cfg_path = (
                    Path(profile.ssh_config_path).expanduser()
                    if profile.ssh_config_path
                    else self.default_ssh_config_path
                )
                parsed = self.ssh_config_cache.get(cfg_path)
                if parsed.error:
                    self.emit(
                        "log",
                        f"SSH Config 预连接检查跳过（{parsed.error}），继续使用最近一次有效配置。",
                    )
                elif profile.ssh_host_alias in parsed.skipped:
                    self.emit(
                        "log",
                        f"SSH Config 中 {profile.ssh_host_alias} 使用了不受支持的指令（{parsed.skipped[profile.ssh_host_alias]}），继续使用已保存配置。",
                    )
                else:
                    entry = parsed.hosts.get(profile.ssh_host_alias)
                    if entry is None:
                        self.emit(
                            "log",
                            f"SSH Config 中未找到 Host '{profile.ssh_host_alias}'，继续使用最近一次有效配置。",
                        )
                    else:
                        changes = diff_profile_vs_entry(profile, entry)
                        non_overridden = [c for c in changes if not c["overridden"]]
                        if non_overridden:
                            synced = apply_ssh_config_to_profile(
                                profile,
                                entry,
                                ssh_config_path=parsed.path,
                                respect_overrides=True,
                            )
                            # Keep existing valid key if the new SSH Config key is missing on disk.
                            if (
                                synced.auth == "SSH 密钥 / Agent"
                                and synced.key_path
                                and inspect_key_path(synced.key_path)["status"] != "valid"
                                and inspect_key_path(profile.key_path)["status"] == "valid"
                            ):
                                self.emit(
                                    "log",
                                    f"SSH Config 中 {profile.ssh_host_alias} 的新私钥路径无效，已保留当前有效密钥。",
                                )
                            else:
                                profile = synced
                                if stored_index is not None:
                                    updated_list = list(self.profiles)
                                    updated_list[stored_index] = apply_ssh_config_to_profile(
                                        self.profiles[stored_index],
                                        entry,
                                        ssh_config_path=parsed.path,
                                        respect_overrides=True,
                                    )
                                    self.save_profiles(updated_list)
                                if profile.auth == "SSH 密钥 / Agent" and profile.key_path:
                                    self._remember_key_directory(profile.key_path)
                                fields_changed = ", ".join(c["field"] for c in non_overridden)
                                self.emit(
                                    "log",
                                    f"连接前已自动从 SSH Config 同步 {profile.ssh_host_alias}（{fields_changed}）。",
                                )

            self.agent_cache.invalidate()
            profile = profile.validate()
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
            "/profiles/patch": engine.patch_profile,
            "/profiles/validate-key": engine.validate_key,
            "/profiles/delete": engine.delete_profile,
            "/profiles/import": engine.import_profiles,
            "/ssh-config/refresh": engine.refresh_ssh_config,
            "/ssh-config/sync": engine.sync_ssh_config,
            "/ssh-agent/refresh": engine.refresh_ssh_agent,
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
