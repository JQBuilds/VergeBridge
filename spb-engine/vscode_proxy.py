"""Targeted, reversible edits to VS Code's remote JSON-with-comments settings."""
from __future__ import annotations

import json
import posixpath
import re

from routing import LOOPBACK_DOMAINS, normalize_domains

LEGACY_KEYS = ("http.proxy", "http.useLocalProxyConfiguration")
KEYS = (*LEGACY_KEYS, "http.noProxy")
LIMIT = 2_000_000
_TOKEN = re.compile(
    r'\ufeff|\s+|//[^\r\n]*|/\*[\s\S]*?\*/|"(?:[^"\\\x00-\x1f]|\\.)*"'
    r'|[{}\[\]:,]|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null'
)


def _document(text):
    tokens, offset = [], 0
    for match in _TOKEN.finditer(text):
        if match.start() != offset:
            raise ValueError("VS Code 远程设置格式无效，请在 VS Code 中检查 settings.json")
        offset = match.end()
        raw = match.group()
        if raw.isspace() or raw == "\ufeff" or raw.startswith(("//", "/*")):
            continue
        tokens.append((raw, match.start(), match.end()))
    if offset != len(text):
        raise ValueError("VS Code 远程设置存在未闭合的字符串或注释，未修改")
    cleaned = " ".join(t[0] for i, t in enumerate(tokens)
                      if not (t[0] == "," and i + 1 < len(tokens) and tokens[i + 1][0] in ("}", "]")))
    try:
        parsed = json.loads(cleaned)
    except (ValueError, RecursionError) as exc:
        raise ValueError("VS Code 远程设置格式无效，未修改") from exc
    if not isinstance(parsed, dict):
        raise ValueError("VS Code 远程设置必须是 JSON 对象，未修改")
    properties, i, previous_comma = {}, 1, None
    while i < len(tokens) - 1:
        if tokens[i][0] == ",":
            previous_comma, i = tokens[i], i + 1
            if i == len(tokens) - 1:
                break
        key_token = tokens[i]
        key = json.loads(key_token[0])
        if key in properties:
            raise ValueError(f"VS Code 远程设置包含重复键 {key}，请先消除歧义")
        first = i + 2
        last = first
        if tokens[first][0] in ("{", "["):
            depth = 1
            while depth:
                last += 1
                if tokens[last][0] in ("{", "["):
                    depth += 1
                elif tokens[last][0] in ("}", "]"):
                    depth -= 1
        following = tokens[last + 1] if tokens[last + 1][0] == "," else None
        properties[key] = (key_token, tokens[first], tokens[last], previous_comma, following)
        i = last + 1
    return parsed, properties, tokens[-1]


def patch_settings(text: str, updates: dict) -> str:
    """Map keys to (present, value); keep unrelated text, nested keys and comments."""
    for key, (present, value) in updates.items():
        parsed, properties, closing = _document(text)
        if key in properties:
            key_token, first, last, previous, following = properties[key]
            if present:
                # bool and int compare equal in Python but differ in JSON.
                encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
                if json.dumps(parsed[key], ensure_ascii=False) == encoded:
                    continue
                text = text[:first[1]] + encoded + text[last[2]:]
            else:
                prop_start, prop_end = key_token[1], last[2]
                extra_comma = None
                if following and "\n" not in text[prop_end:following[2]]:
                    prop_end = following[2]
                elif following:
                    extra_comma = (following[1], following[2])
                elif previous:
                    extra_comma = (previous[1], previous[2])

                line_start = text.rfind("\n", 0, prop_start) + 1
                nl_pos = text.find("\n", prop_end)
                line_end = nl_pos + 1 if nl_pos != -1 else len(text)
                before_on_line = text[line_start:prop_start]
                after_on_line = text[prop_end:nl_pos if nl_pos != -1 else len(text)]
                if (
                    before_on_line.strip(" \t") == ""
                    and after_on_line.strip(" \t\r") == ""
                    and nl_pos != -1
                ):
                    spans = [(line_start, line_end)]
                else:
                    spans = [(prop_start, prop_end)]
                if extra_comma:
                    spans.append(extra_comma)
                for start, end in sorted(spans, reverse=True):
                    text = text[:start] + text[end:]
        elif present:
            newline = "\r\n" if "\r\n" in text else "\n"
            indent = "  "
            if properties:
                first_key = next(iter(properties.values()))[0][1]
                leading = text[text.rfind("\n", 0, first_key) + 1:first_key]
                if leading and not leading.strip():
                    indent = leading
                tail = next(reversed(properties.values()))
                if tail[4] is None:
                    pos = tail[2][2]
                    text = text[:pos] + "," + text[pos:]
                    _, _, closing = _document(text)
            pos = closing[1]
            line_start = text.rfind("\n", 0, pos) + 1
            if not text[line_start:pos].strip():
                pos = line_start
            lead = "" if text[:pos].endswith(("\n", "\r")) else newline
            addition = indent + json.dumps(key) + ": " + json.dumps(value, ensure_ascii=False, allow_nan=False)
            text = text[:pos] + lead + addition + newline + text[pos:]
    _document(text)
    return text


class RemoteVSCodeProxy:
    """An ownership journal allows cleanup after reconnect without losing user edits."""

    def __init__(
        self,
        sftp,
        home: str,
        base: str,
        token: str,
        *,
        server_dir: str = ".vscode-server",
        journal_name: str = "vscode-proxy.json",
        require_server_dir: bool = False,
    ):
        self.sftp, self.token = sftp, token
        self.server_root = posixpath.join(home, server_dir)
        self.require_server_dir = require_server_dir
        self.settings = posixpath.join(self.server_root, "data", "Machine", "settings.json")
        self.journal = posixpath.join(base, journal_name)

    def _read(self, path):
        try:
            with self.sftp.file(path, "r") as stream:
                data = stream.read(LIMIT + 1)
        except FileNotFoundError:
            return None
        if len(data) > LIMIT:
            raise ValueError("VS Code 配置文件超过 2MB，未修改")
        return data

    def _write(self, path, data):
        temporary = path + "." + self.token + ".tmp"
        try:
            with self.sftp.file(temporary, "w") as stream:
                stream.write(data)
            self.sftp.chmod(temporary, 0o600)
            self.sftp.posix_rename(temporary, path)
        finally:
            try:
                self.sftp.remove(temporary)
            except FileNotFoundError:
                pass

    def _mkdir(self, path):
        try:
            self.sftp.stat(path)
        except FileNotFoundError:
            if not path or posixpath.dirname(path) == path:
                raise ValueError("无法创建 VS Code 配置目录")
            self._mkdir(posixpath.dirname(path))
            self.sftp.mkdir(path, mode=0o700)

    def apply(self, port: int, direct_domains: str = "") -> str:
        # The bridge has already acquired the remote lease before calling this.
        if self.require_server_dir:
            try:
                self.sftp.stat(self.server_root)
            except FileNotFoundError:
                return "skipped"
        self.restore(force=True)
        original = self._read(self.settings)
        text = original.decode("utf-8") if original is not None else "{}\n"
        values, _, _ = _document(text)
        expected = {"http.proxy": f"http://127.0.0.1:{port}", "http.useLocalProxyConfiguration": False}
        original_bypass = values.get("http.noProxy", [])
        if not isinstance(original_bypass, list) or not all(isinstance(x, str) for x in original_bypass):
            raise ValueError("VS Code 的 http.noProxy 应为域名数组，未覆盖原设置")
        domains = [*LOOPBACK_DOMAINS, *filter(None, normalize_domains(direct_domains).split(",")), *original_bypass]
        expected["http.noProxy"] = list(dict.fromkeys(domains))
        changed = patch_settings(text, {key: (True, value) for key, value in expected.items()})
        state = {"version": 1, "owner": self.token, "expected": expected,
                 "original": {key: {"present": key in values, "value": values.get(key)} for key in KEYS}}
        self._mkdir(posixpath.dirname(self.settings))
        backup = self.settings + ".ssh-proxy-bridge.backup"
        if original is not None and self._read(backup) is None:
            self._write(backup, original)
        # Save the rollback data BEFORE applying settings, including across crashes.
        self._write(self.journal, json.dumps(state, ensure_ascii=False).encode("utf-8"))
        if changed != text or original is None:
            if self._read(self.settings) != original:
                raise ValueError("VS Code 设置在操作期间发生变化，请重试；未覆盖最新改动")
            self._write(self.settings, changed.encode("utf-8"))
        return "configured"

    def restore(self, force=False):
        raw = self._read(self.journal)
        if raw is None:
            return False
        try:
            state = json.loads(raw)
            if (state["version"] != 1 or set(state["expected"]) not in (set(LEGACY_KEYS), set(KEYS))
                    or set(state["original"]) != set(state["expected"])):
                raise ValueError()
            if not isinstance(state["owner"], str):
                raise ValueError()
            for value in state["original"].values():
                if type(value["present"]) is not bool or "value" not in value:
                    raise ValueError()
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError("VS Code 代理恢复记录无效，已保留记录，请检查 vscode-proxy.json") from exc
        if not force and state["owner"] != self.token:
            return False
        original = self._read(self.settings)
        if original is not None:
            text = original.decode("utf-8")
            values, _, _ = _document(text)
            updates = {}
            for key in state["expected"]:
                # A user edit made while the bridge was running takes precedence.
                if key in values and type(values[key]) is type(state["expected"][key]) and values[key] == state["expected"][key]:
                    saved = state["original"][key]
                    updates[key] = (saved["present"], saved["value"])
            changed = patch_settings(text, updates)
            if changed != text:
                if self._read(self.settings) != original:
                    raise ValueError("VS Code 设置在恢复期间发生变化，请重试；已保留恢复记录")
                self._write(self.settings, changed.encode("utf-8"))
        self.sftp.remove(self.journal)
        return True
