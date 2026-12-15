"""Window Manager Service output parsing."""

from __future__ import annotations

import re

from harmony_use.errors import CommandExecutionError
from harmony_use.models import Rect, WindowInfo
from harmony_use.transport.base import shell_readonly

_ROW_RE = re.compile(
    r"^(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)"
    r"\s+(-?\d+)\s+(\d+)\s+\[\s*(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s*\]"
)


def _parse_windows_with_stats(text):
    """Parse WMS output and track header/malformed-row diagnostics."""
    windows = []
    hidden_zone = False
    focus_ids = set()
    highlight_ids = set()
    in_all_focus = False
    in_table = False
    has_header = False
    malformed_rows = 0
    total_window_num = None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("WindowName") and (
            "DisplayId" in stripped or "WinId" in stripped or "Pid" in stripped
        ):
            has_header = True
            in_table = True
            continue
        if re.match(r"^-{3,}$", stripped):
            hidden_zone = True
            continue
        if stripped.startswith("Focus window:"):
            in_table = False
            try:
                focus_ids.add(int(stripped.split(":", 1)[1].strip()))
            except ValueError:
                pass
            continue
        if stripped.startswith("All Focus window"):
            in_table = False
            in_all_focus = True
            continue
        if in_all_focus and stripped.startswith("DisplayId:"):
            match = re.search(r"WindowId:\s*(\d+)", stripped)
            if match:
                focus_ids.add(int(match.group(1)))
            continue
        if in_all_focus and not stripped.startswith("DisplayId:"):
            in_all_focus = False
        if stripped.startswith("Total window num:"):
            in_table = False
            try:
                total_window_num = int(stripped.split(":", 1)[1].strip())
            except ValueError:
                pass
            continue
        if stripped.startswith("SingleHand:"):
            in_table = False
            continue
        if stripped.startswith("Highlighted windows:"):
            in_table = False
            for number in re.findall(r"\d+", stripped.split(":", 1)[1]):
                highlight_ids.add(int(number))
            continue

        match = _ROW_RE.match(line)
        if not match:
            if in_table and not stripped.startswith("-"):
                malformed_rows += 1
            continue
        values = [int(match.group(index)) for index in range(2, 14)]
        (
            display_id,
            pid,
            window_id,
            window_type,
            mode,
            _flag,
            z_order,
            _orientation,
            x,
            y,
            width,
            height,
        ) = values
        visible = not hidden_zone and z_order >= 0
        windows.append(
            WindowInfo(
                name=match.group(1),
                display_id=display_id,
                pid=pid,
                window_id=window_id,
                window_type=window_type,
                mode=mode,
                z_order=z_order,
                rect=Rect(x, y, width, height),
                visible=visible,
            )
        )

    for window in windows:
        window.focused = window.window_id in focus_ids
        window.highlighted = window.window_id in highlight_ids
    return windows, has_header, malformed_rows, focus_ids, total_window_num


def parse_windows(text):
    """Parse visible/hidden windows and focus metadata from WMS output."""
    windows, _has_header, _malformed_rows, _focus_ids, _total = _parse_windows_with_stats(text)
    return windows


def occluding_window(windows, target, x, y):
    """Find a known obstruction at a physical point on the target display."""
    # Full-screen system layers (e.g. the cursor) can also have high Z orders.
    # Only app windows and the focused window are known blockers.
    for other in windows:
        if (
            other.visible
            and other.display_id == target.display_id
            and other.z_order > target.z_order
            and (other.window_type == 1 or other.focused)
            and other.rect.x <= x < other.rect.x2
            and other.rect.y <= y < other.rect.y2
        ):
            return other
    return None


def list_windows(transport, include_hidden=False, timeout=30.0):
    """List windows, omitting hidden/inactive rows by default."""
    result = shell_readonly(
        transport,
        ["hidumper", "-s", "WindowManagerService", "-a", "-a"],
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        raise CommandExecutionError(
            f"WindowManagerService query failed ({result.returncode})",
            "hidumper -s WindowManagerService -a -a",
            result.returncode,
            result.stdout,
            result.stderr,
        )
    text = result.stdout or ""
    windows, has_header, malformed_rows, focus_ids, total_window_num = _parse_windows_with_stats(text)
    explicit_empty = (
        has_header
        and total_window_num == 0
        and not any(fid > 0 for fid in focus_ids)
    )
    invalid_empty = not windows and not explicit_empty
    if malformed_rows > 0 or invalid_empty:
        err = CommandExecutionError(
            "WindowManagerService output was empty or unparseable",
            "hidumper -s WindowManagerService -a -a",
            0,
            text,
            result.stderr,
        )
        err.invalid_wms = True
        raise err
    if include_hidden:
        return windows
    return [window for window in windows if window.visible]


_BUNDLE_RE = re.compile(r"^[A-Za-z0-9._]+$")


def resolve_window_bundle(transport, pid: int, timeout: float = 5.0):
    """Best-effort read-only bundle name lookup for a window PID via /proc/<pid>/cmdline."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        res = shell_readonly(
            transport,
            ["sh", "-c", f"tr '\\0' ' ' < /proc/{pid}/cmdline 2>/dev/null || true"],
            timeout=timeout,
            check=False,
        )
    except Exception:
        return None
    if res.returncode != 0:
        return None
    tokens = (res.stdout or "").strip().split()
    if not tokens:
        return None
    candidate = tokens[0].split(":", 1)[0].strip()
    if (
        not candidate
        or candidate.startswith(("/", "-"))
        or "." not in candidate
        or not _BUNDLE_RE.match(candidate)
    ):
        return None
    return candidate
