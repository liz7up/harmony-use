"""Window Manager Service output parsing."""

from __future__ import annotations

import re

from harmony_use.models import Rect, WindowInfo
from harmony_use.transport.base import shell_readonly

_ROW_RE = re.compile(
    r"^(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)"
    r"\s+(-?\d+)\s+(\d+)\s+\[\s*(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s*\]"
)


def parse_windows(text):
    """Parse visible/hidden windows and focus metadata from WMS output."""
    windows = []
    hidden_zone = False
    focus_ids = set()
    highlight_ids = set()
    in_all_focus = False

    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^-{3,}$", stripped):
            hidden_zone = True
            continue
        if stripped.startswith("Focus window:"):
            try:
                focus_ids.add(int(stripped.split(":", 1)[1].strip()))
            except ValueError:
                pass
            continue
        if stripped.startswith("All Focus window"):
            in_all_focus = True
            continue
        if in_all_focus and stripped.startswith("DisplayId:"):
            match = re.search(r"WindowId:\s*(\d+)", stripped)
            if match:
                focus_ids.add(int(match.group(1)))
            continue
        if in_all_focus and not stripped.startswith("DisplayId:"):
            in_all_focus = False
        if stripped.startswith("Highlighted windows:"):
            for number in re.findall(r"\d+", stripped.split(":", 1)[1]):
                highlight_ids.add(int(number))
            continue

        match = _ROW_RE.match(line)
        if not match:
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


def list_windows(transport, include_hidden=False):
    """List windows, omitting hidden/inactive rows by default."""
    result = shell_readonly(
        transport, ["hidumper", "-s", "WindowManagerService", "-a", "-a"], check=False
    )
    windows = parse_windows(result.stdout)
    if include_hidden:
        return windows
    return [window for window in windows if window.visible]
