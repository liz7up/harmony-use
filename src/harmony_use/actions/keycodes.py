"""Verified OpenHarmony keycode table and key-combination parsing."""

from __future__ import annotations

from harmony_use.errors import ValidationError

KEYCODES = {
    "fn": 0,
    "home": 1,
    "back": 2,
    "search": 9,
    "media_play_pause": 10,
    "media_stop": 11,
    "media_next": 12,
    "media_prev": 13,
    "volume_up": 16,
    "volume_down": 17,
    "power": 18,
    "volume_mute": 22,
    "mute": 23,
    "brightness_up": 40,
    "brightness_down": 41,
    "multitask": 2210,
    "recent": 2210,
    "sleep": 2600,
    "up": 2012,
    "down": 2013,
    "left": 2014,
    "right": 2015,
    "center": 2016,
    "comma": 2043,
    ",": 2043,
    ".": 2044,
    "period": 2044,
    "alt": 2045,
    "alt_left": 2045,
    "alt_right": 2046,
    "shift": 2047,
    "shift_left": 2047,
    "shift_right": 2048,
    "tab": 2049,
    "space": 2050,
    "enter": 2054,
    "return": 2054,
    "backspace": 2055,
    "del": 2055,
    "grave": 2056,
    "`": 2056,
    "minus": 2057,
    "-": 2057,
    "equals": 2058,
    "=": 2058,
    "left_bracket": 2059,
    "[": 2059,
    "right_bracket": 2060,
    "]": 2060,
    "backslash": 2061,
    "\\": 2061,
    "semicolon": 2062,
    ";": 2062,
    "apostrophe": 2063,
    "'": 2063,
    "slash": 2064,
    "/": 2064,
    "at": 2065,
    "@": 2065,
    "plus": 2066,
    "+": 2066,
    "menu": 2067,
    "page_up": 2068,
    "pageup": 2068,
    "pgup": 2068,
    "page_down": 2069,
    "pagedown": 2069,
    "pgdn": 2069,
    "esc": 2070,
    "escape": 2070,
    "delete": 2071,
    "forward_del": 2071,
    "ctrl": 2072,
    "control": 2072,
    "ctrl_left": 2072,
    "ctrl_right": 2073,
    "caps_lock": 2074,
    "scroll_lock": 2075,
    "meta": 2076,
    "super": 2076,
    "win": 2076,
    "cmd": 2076,
    "meta_left": 2076,
    "meta_right": 2077,
    "sysrq": 2079,
    "print_screen": 2079,
    "break": 2080,
    "pause": 2080,
    "move_home": 2081,
    "line_home": 2081,
    "end": 2082,
    "move_end": 2082,
    "insert": 2083,
    "num_lock": 2102,
    "numpad_enter": 2119,
}
for index in range(10):
    KEYCODES[str(index)] = 2000 + index
    KEYCODES[f"numpad_{index}"] = 2103 + index
for index, char in enumerate("abcdefghijklmnopqrstuvwxyz"):
    KEYCODES[char] = 2017 + index
for index in range(1, 13):
    KEYCODES[f"f{index}"] = 2089 + index


def resolve_keycode(key) -> int:
    """Resolve a key alias, numeric string, or raw integer keycode."""
    if isinstance(key, bool):
        raise ValidationError(f"unknown key: {key!r}")
    if isinstance(key, int):
        if 0 <= key <= 4000:
            return key
        raise ValidationError(f"keycode integer out of range: {key}")
    if isinstance(key, str):
        normalized = key.strip().lower()
        if normalized in KEYCODES:
            return KEYCODES[normalized]
        if len(normalized) > 1 and normalized.isdigit():
            code = int(normalized)
            if 0 <= code <= 4000:
                return code
    raise ValidationError(f"unknown key: {key!r}")


def parse_key_combo(keys) -> list[int]:
    """Parse combinations such as ctrl+shift+p, ctrl++, or key sequences."""
    if isinstance(keys, int) and not isinstance(keys, bool):
        return [resolve_keycode(keys)]
    if isinstance(keys, str):
        value = keys.strip()
        if not value:
            raise ValidationError("empty key combo")
        if value == "+":
            parts = ["+"]
        elif value.endswith("++"):
            parts = value[:-2].split("+") + ["+"]
        elif "+" in value:
            parts = value.split("+")
        else:
            parts = value.split()
    else:
        parts = list(keys)
    codes = [resolve_keycode(part) for part in parts if str(part).strip()]
    if not codes:
        raise ValidationError("empty key combo")
    return codes


def list_keycodes():
    """Return the public key alias table sorted by keycode."""
    return dict(sorted(KEYCODES.items(), key=lambda item: (item[1], item[0])))
