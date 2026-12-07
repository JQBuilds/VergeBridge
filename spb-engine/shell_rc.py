"""Safe .bashrc proxy hook management, non-interactive placement, and migration."""
from __future__ import annotations

import re
from dataclasses import dataclass

START = "# >>> SSH Proxy Bridge >>>"
END = "# <<< SSH Proxy Bridge <<<"
HOOK_LINE = (
    '[ ! -r "$HOME/.config/ssh-proxy-bridge/proxy.sh" ] || '
    '. "$HOME/.config/ssh-proxy-bridge/proxy.sh"'
)
MANAGED_LINES = (START, HOOK_LINE, END)

_NONINTERACTIVE_GUARD_RE = re.compile(
    r"""
    \bcase\s+["']?\$-["']?\s+in\b
    | \[\s*-z\s+["']?\$PS1["']?\s*\]
    | \[\[\s*["']?\$-["']?\s*!=\s*\*i\*\s*\]\]
    | (?:^|[;&|]\s*)return(?:\s+\d+)?(?:\s*(?:[;&|]|$))
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class BashrcPlan:
    status: str  # "installed" | "migrated" | "migrated_duplicates" | "unchanged"
    content: str
    changed: bool


def detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _split_bom(text: str) -> tuple[str, str]:
    if text.startswith("\ufeff"):
        return "\ufeff", text[1:]
    return "", text


def _parse_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """Return inclusive (start_idx, end_idx) spans for all managed blocks.

    Raises RuntimeError if markers are missing, unmatched, reversed, or nested.
    """
    blocks: list[tuple[int, int]] = []
    open_idx: int | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped == START:
            if open_idx is not None:
                raise RuntimeError(
                    ".bashrc 中的 SSH Proxy Bridge 托管标记存在嵌套或损坏，未自动修改，请手动检查后重试。"
                )
            open_idx = idx
        elif stripped == END:
            if open_idx is None:
                raise RuntimeError(
                    ".bashrc 中的 SSH Proxy Bridge 托管标记不完整（缺少起始标记），未自动修改，请手动检查后重试。"
                )
            blocks.append((open_idx, idx))
            open_idx = None
    if open_idx is not None:
        raise RuntimeError(
            ".bashrc 中的 SSH Proxy Bridge 托管标记不完整（缺少结束标记），未自动修改，请手动检查后重试。"
        )
    return blocks


def has_noninteractive_guard(lines: list[str]) -> bool:
    """Return True if any non-comment line appears to guard or return early."""
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        code = stripped.split("#", 1)[0].strip()
        if not code:
            continue
        if _NONINTERACTIVE_GUARD_RE.search(code):
            return True
    return False


def _find_insertion_index(lines: list[str]) -> int:
    if lines and lines[0].startswith("#!"):
        return 1
    return 0


def _remove_spans(lines: list[str], blocks: list[tuple[int, int]]) -> list[str]:
    result = list(lines)
    for start, end in reversed(blocks):
        remove_start = start
        remove_end = end + 1
        # Trim one blank separator line adjacent to the removed block without eating user spacing.
        if remove_end < len(result) and result[remove_end].strip() == "":
            remove_end += 1
        elif remove_start > 0 and result[remove_start - 1].strip() == "":
            remove_start -= 1
        del result[remove_start:remove_end]
    return result


def _block_has_valid_hook(lines: list[str], start: int, end: int) -> bool:
    body = [line.strip() for line in lines[start + 1 : end] if line.strip()]
    return any("$HOME/.config/ssh-proxy-bridge/proxy.sh" in line for line in body)


def _insert_managed_block(lines: list[str]) -> list[str]:
    insert_at = _find_insertion_index(lines)
    before = lines[:insert_at]
    after = lines[insert_at:]
    out: list[str] = []
    if before:
        out.extend(before)
        if out[-1].strip() != "":
            out.append("")
    out.extend(MANAGED_LINES)
    if after:
        if after[0].strip() != "":
            out.append("")
        out.extend(after)
    return out


def _render(bom: str, lines: list[str], newline: str, trailing_newline: bool) -> str:
    if not lines:
        return bom
    body = newline.join(lines)
    if trailing_newline:
        body += newline
    return bom + body


def plan_bashrc_update(text: str) -> BashrcPlan:
    """Plan an idempotent, non-interactive-safe .bashrc update or migration."""
    bom, body = _split_bom(text)
    newline = detect_newline(body)
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    blocks = _parse_blocks(lines)

    if not blocks:
        updated_lines = _insert_managed_block(lines)
        return BashrcPlan(
            status="installed",
            content=_render(bom, updated_lines, newline, trailing_newline=True),
            changed=True,
        )

    if len(blocks) == 1:
        start, end = blocks[0]
        guard_before = has_noninteractive_guard(lines[:start])
        hook_ok = _block_has_valid_hook(lines, start, end)
        if not guard_before and hook_ok:
            return BashrcPlan(status="unchanged", content=text, changed=False)
        cleaned = _remove_spans(lines, blocks)
        updated_lines = _insert_managed_block(cleaned)
        return BashrcPlan(
            status="migrated",
            content=_render(bom, updated_lines, newline, trailing_newline=True),
            changed=True,
        )

    cleaned = _remove_spans(lines, blocks)
    updated_lines = _insert_managed_block(cleaned)
    return BashrcPlan(
        status="migrated_duplicates",
        content=_render(bom, updated_lines, newline, trailing_newline=True),
        changed=True,
    )


def plan_bashrc_removal(text: str) -> tuple[str, bool]:
    """Remove only SSH Proxy Bridge managed blocks while preserving all user config."""
    bom, body = _split_bom(text)
    newline = detect_newline(body)
    trailing_newline = body.endswith("\n") or body.endswith("\r\n")
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    blocks = _parse_blocks(lines)
    if not blocks:
        return text, False

    cleaned = _remove_spans(lines, blocks)
    return _render(bom, cleaned, newline, trailing_newline=trailing_newline), True


def inspect_bashrc(text: str) -> dict:
    """Read-only inspection of .bashrc managed hook state."""
    _, body = _split_bom(text)
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    has_guard = has_noninteractive_guard(lines)
    try:
        blocks = _parse_blocks(lines)
    except RuntimeError as exc:
        return {
            "present": True,
            "positionOk": False,
            "needsMigration": False,
            "duplicateBlocks": 0,
            "corrupted": True,
            "hasNonInteractiveGuard": has_guard,
            "error": str(exc),
        }

    if not blocks:
        return {
            "present": False,
            "positionOk": False,
            "needsMigration": False,
            "duplicateBlocks": 0,
            "corrupted": False,
            "hasNonInteractiveGuard": has_guard,
            "error": None,
        }

    start, end = blocks[0]
    guard_before = has_noninteractive_guard(lines[:start])
    hook_ok = _block_has_valid_hook(lines, start, end)
    duplicates = len(blocks) - 1
    position_ok = duplicates == 0 and not guard_before and hook_ok
    return {
        "present": True,
        "positionOk": position_ok,
        "needsMigration": not position_ok,
        "duplicateBlocks": duplicates,
        "corrupted": False,
        "hasNonInteractiveGuard": has_guard,
        "error": None,
    }
