"""Key-name normalization for Anthropic, OpenAI CUA, and X11 conventions."""

from __future__ import annotations

from collections.abc import Sequence

_ALIASES = {
    "return": "enter",
    "enter": "enter",
    "kp_enter": "numpad_enter",
    "backspace": "backspace",
    "escape": "esc",
    "esc": "esc",
    "control_l": "ctrl",
    "control_r": "ctrl_right",
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift_l": "shift",
    "shift_r": "shift_right",
    "alt_l": "alt",
    "alt_r": "alt_right",
    "option": "alt",
    "super_l": "meta",
    "super_r": "meta_right",
    "meta_l": "meta",
    "cmd": "meta",
    "command": "meta",
    "page_up": "page_up",
    "prior": "page_up",
    "page_down": "page_down",
    "next": "page_down",
    "delete": "delete",
    "del": "backspace",
    "home": "move_home",
    "end": "end",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "space": "space",
    "tab": "tab",
}
for number in range(1, 13):
    _ALIASES[f"f{number}"] = f"f{number}"


def normalize_external_key(key: str) -> str:
    if not isinstance(key, str) or not key.strip():
        raise ValueError("key must be a non-empty string")
    value = key.strip()
    return _ALIASES.get(value.lower(), value.lower())


def normalize_external_combo(keys: str | Sequence[str]) -> list[str]:
    if isinstance(keys, str):
        value = keys.strip()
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
    return [normalize_external_key(str(part)) for part in parts if str(part).strip()]
