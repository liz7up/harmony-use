"""Mouse, touch, keyboard, and text input command construction."""

from __future__ import annotations

from harmony_use.errors import CommandExecutionError, ValidationError

from .keycodes import parse_key_combo


def _require_int(value, name, minimum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{name} must be >= {minimum}")
    return value


def _coords(x, y, display_id):
    return (
        _require_int(x, "x", 0),
        _require_int(y, "y", 0),
        _require_int(display_id, "display_id", 0),
    )


def _mouse_move(transport, display_id, x, y, extra=()):
    x, y, display_id = _coords(x, y, display_id)
    return transport.shell(
        ["uinput", "-D", str(display_id), "-M", "-m", str(x), str(y)]
        + [str(part) for part in extra]
    )


def hover(transport, x, y, display_id=0):
    return _mouse_move(transport, display_id, x, y)


# Hardware-verified click timing (OpenHarmony PC, API 26): the single-command
# `-M -c <btn>` click is a no-op on real devices, so clicks are built as a
# move + down/up sequence paired inside one invocation. See docs/device-quirks.md.
_CLICK_SETTLE_MS = "150"
_CLICK_HOLD_MS = "120"
_CLICK_CYCLE_GAP_MS = "80"


def _click_segments(button, clicks):
    segments = []
    for index in range(clicks):
        segments += ["-i", _CLICK_SETTLE_MS if index == 0 else _CLICK_CYCLE_GAP_MS]
        segments += ["-d", str(button), "-i", _CLICK_HOLD_MS, "-u", str(button)]
    return segments


def click(transport, x, y, button=0, display_id=0):
    button = _require_int(button, "button", 0)
    return _mouse_move(transport, display_id, x, y, _click_segments(button, 1))


def double_click(transport, x, y, button=0, display_id=0):
    button = _require_int(button, "button", 0)
    return _mouse_move(transport, display_id, x, y, _click_segments(button, 2))


def triple_click(transport, x, y, button=0, display_id=0):
    button = _require_int(button, "button", 0)
    return _mouse_move(transport, display_id, x, y, _click_segments(button, 3))


def mouse_down(transport, x, y, button=0, display_id=0):
    # WARNING: each call is a separate uinput process. OpenHarmony tracks
    # keyboard key state per process (verified), and mouse button state is
    # suspected to behave the same way — a mouse_up in a different process may
    # be rejected, leaving the button logically stuck. Prefer drag()/click()
    # which pair down/up inside a single invocation. See docs/device-quirks.md.
    return _mouse_move(
        transport, display_id, x, y, ["-d", _require_int(button, "button", 0)]
    )


def mouse_up(transport, x, y, button=0, display_id=0):
    return _mouse_move(
        transport, display_id, x, y, ["-u", _require_int(button, "button", 0)]
    )


def drag(transport, x1, y1, x2, y2, duration_ms=500, display_id=0):
    x1 = _require_int(x1, "x1", 0)
    y1 = _require_int(y1, "y1", 0)
    x2 = _require_int(x2, "x2", 0)
    y2 = _require_int(y2, "y2", 0)
    duration_ms = _require_int(duration_ms, "duration_ms", 0)
    display_id = _require_int(display_id, "display_id", 0)
    return transport.shell(
        [
            "uinput",
            "-D",
            str(display_id),
            "-M",
            "-g",
            str(x1),
            str(y1),
            str(x2),
            str(y2),
            str(duration_ms),
        ]
    )


def touch_drag(transport, x1, y1, x2, y2, velocity=600, display_id=0):
    x1 = _require_int(x1, "x1", 0)
    y1 = _require_int(y1, "y1", 0)
    x2 = _require_int(x2, "x2", 0)
    y2 = _require_int(y2, "y2", 0)
    velocity = _require_int(velocity, "velocity", 1)
    display_id = _require_int(display_id, "display_id", 0)
    return transport.shell(
        [
            "uitest",
            "uiInput",
            "drag",
            str(x1),
            str(y1),
            str(x2),
            str(y2),
            str(velocity),
            str(display_id),
        ]
    )


def scroll(transport, x, y, direction="down", amount=3, display_id=0):
    amount = _require_int(amount, "amount", 1)
    if direction not in {"up", "down", "left", "right"}:
        raise ValidationError("direction must be up, down, left, or right")
    if direction in {"up", "down"}:
        delta = amount if direction == "down" else -amount
        return _mouse_move(transport, display_id, x, y, ["-s", delta])
    # Horizontal scrolling cannot use Shift+wheel on OpenHarmony: uinput
    # accepts a single option group (-K or -M) per invocation and tracks key
    # state per process, so a cross-process Shift down/up pair never releases
    # and wedges the modifier key system-wide. A horizontal swipe is the
    # verified stable path on PC and touch devices alike (docs/device-quirks.md).
    return touch_scroll(transport, x, y, direction, amount, display_id)


def touch_scroll(transport, x, y, direction="down", amount=3, display_id=0):
    amount = _require_int(amount, "amount", 1)
    distance = amount * 100
    x, y, display_id = _coords(x, y, display_id)
    # Touch scrolling moves content with the finger: scrolling the viewport
    # "down" (revealing lower content) requires swiping the finger UP, and
    # symmetrically for up/left/right.
    if direction == "up":
        end = (x, y + distance)
    elif direction == "down":
        end = (x, max(0, y - distance))
    elif direction == "left":
        end = (x + distance, y)
    elif direction == "right":
        end = (max(0, x - distance), y)
    else:
        raise ValidationError("direction must be up, down, left, or right")
    return swipe(transport, x, y, end[0], end[1], 600, display_id)


def hold_key(transport, keys, duration_ms=500, display_id=0):
    display_id = _require_int(display_id, "display_id", 0)
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int):
        raise ValidationError("duration_ms must be an integer")
    if not 0 <= duration_ms <= 10000:
        raise ValidationError("duration_ms must be between 0 and 10000")
    codes = parse_key_combo(keys)
    argv = ["uinput", "-D", str(display_id), "-K"]
    for code in codes:
        argv += ["-d", str(code)]
    argv += ["-i", str(duration_ms)]
    for code in reversed(codes):
        argv += ["-u", str(code)]
    return transport.shell(argv)


def tap(transport, x, y, display_id=0):
    x, y, display_id = _coords(x, y, display_id)
    return transport.shell(
        ["uitest", "uiInput", "click", str(x), str(y), str(display_id)]
    )


def double_tap(transport, x, y, display_id=0):
    x, y, display_id = _coords(x, y, display_id)
    return transport.shell(
        ["uitest", "uiInput", "doubleClick", str(x), str(y), str(display_id)]
    )


def long_press(transport, x, y, display_id=0):
    x, y, display_id = _coords(x, y, display_id)
    return transport.shell(
        ["uitest", "uiInput", "longClick", str(x), str(y), str(display_id)]
    )


def swipe(
    transport,
    x1,
    y1,
    x2,
    y2,
    velocity=600,
    display_id=0,
    fling=False,
    step_length=None,
):
    x1 = _require_int(x1, "x1", 0)
    y1 = _require_int(y1, "y1", 0)
    x2 = _require_int(x2, "x2", 0)
    y2 = _require_int(y2, "y2", 0)
    velocity = _require_int(velocity, "velocity", 1)
    display_id = _require_int(display_id, "display_id", 0)
    if step_length is not None:
        step_length = _require_int(step_length, "step_length", 1)
    kind = "fling" if fling else "swipe"
    argv = [
        "uitest",
        "uiInput",
        kind,
        str(x1),
        str(y1),
        str(x2),
        str(y2),
        str(velocity),
    ]
    if fling:
        argv.append(str(step_length if step_length is not None else 10))
    argv.append(str(display_id))
    return transport.shell(argv)


def press_keys(transport, keys, display_id=0, hold_ms=50, use_uitest=False):
    display_id = _require_int(display_id, "display_id", 0)
    hold_ms = _require_int(hold_ms, "hold_ms", 0)
    codes = parse_key_combo(keys)
    if use_uitest and len(codes) == 1:
        return transport.shell(
            ["uitest", "uiInput", "keyEvent", str(codes[0]), str(display_id)]
        )
    argv = ["uinput", "-D", str(display_id), "-K"]
    for code in codes:
        argv += ["-d", str(code)]
    argv += ["-i", str(hold_ms)]
    for code in reversed(codes):
        argv += ["-u", str(code)]
    return transport.shell(argv)


def type_text(transport, text, x=None, y=None, display_id=0):
    if not isinstance(text, str):
        raise ValidationError("text must be a string")
    display_id = _require_int(display_id, "display_id", 0)
    if x is not None:
        x = _require_int(x, "x", 0)
    if y is not None:
        y = _require_int(y, "y", 0)

    lines = text.split("\n")
    results = []
    focused = False
    for index, line in enumerate(lines):
        if line:
            if not focused and x is not None and y is not None:
                argv = [
                    "uitest",
                    "uiInput",
                    "inputText",
                    str(x),
                    str(y),
                    line,
                    str(display_id),
                ]
                focused = True
            else:
                argv = ["uitest", "uiInput", "text", line, str(display_id)]
            try:
                results.append(transport.shell(argv))
            except CommandExecutionError as exc:
                exc.sensitive = True
                raise
        elif not focused and x is not None and y is not None:
            results.append(tap(transport, x, y, display_id=display_id))
            focused = True
        if index < len(lines) - 1:
            results.append(press_keys(transport, ["enter"], display_id=display_id))
    if results:
        return results[-1]
    return None
