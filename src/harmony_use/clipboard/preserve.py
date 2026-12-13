"""Opt-in foreground paste. The saved PasteData never leaves the helper."""

from __future__ import annotations

import base64
import time
import uuid

from harmony_use.clipboard.base import (
    DEFAULT_ABILITY,
    DEFAULT_BUNDLE,
    HelperAbilityClipboard,
    require_helper_ability,
)
from harmony_use.errors import CommandExecutionError, HarmonyUseError, ValidationError
from harmony_use.models import DeviceType

ABILITY = "PreserveAbility"
MINIMIZE = "EnhanceMinimizeBtn"
FIELDS = {"TextInput", "TextArea", "SearchField"}
MANUAL = (
    "Do not retry or submit automatically. Check the target. "
    "Reopen the helper window if minimized. "
    "Choose Restore clipboard within two minutes of starting or Discard snapshot."
)


def _local_text(info):
    return (
        info.record_count == 1
        and info.mime_types == ["text/plain"]
        and info.source_device == "local"
        and bool(info.timestamp)
    )


def _field(elements):
    fields = [e for e in elements if e.focused and e.element_type in FIELDS]
    return fields[0] if len(fields) == 1 else None


def _same_field(a, b):
    return (
        a is not None
        and b is not None
        and a.element_type == b.element_type
        and a.resource_id == b.resource_id
        and a.bounds == b.bounds
    )


def _verified(before, after, text):
    """Require an exact insertion or full replacement in the same focused field."""
    if not _same_field(before, after) or before.text == after.text:
        return False
    if after.text == text:
        return True
    if len(after.text) != len(before.text) + len(text):
        return False
    pos = after.text.find(text)
    while pos != -1:
        if after.text[:pos] + after.text[pos + len(text) :] == before.text:
            return True
        pos = after.text.find(text, pos + 1)
    return False


def _control(elements, key):
    if key == "PasteButton":
        matches = [e for e in elements if e.element_type == key]
    else:
        matches = [
            e for e in elements if e.resource_id == key and e.element_type == "Button"
        ]
    if len(matches) != 1:
        raise HarmonyUseError(f"missing or ambiguous helper control {key}")
    return matches[0]


class _Session:
    def __init__(self, device):
        self.device = device
        self.transport = device.transport
        self.request = uuid.uuid4().hex
        self.pending = False
        self.target = device.focused_window()
        if not self.target or self.target.display_id != 0:
            raise HarmonyUseError("paste_restore needs a focused target on display 0")

    def open(self, text=None):
        # A resume never carries the payload. A restarted helper must report loss.
        argv = [
            "aa",
            "start",
            "-b",
            DEFAULT_BUNDLE,
            "-a",
            ABILITY,
            "--ps",
            "request",
            self.request,
        ]
        if text is not None:
            argv.extend(["--ps", "text_b64", base64.b64encode(text.encode()).decode()])
        try:
            result = self.transport.shell(argv)
        except CommandExecutionError:
            # Command errors can include the entire base64-encoded payload.
            raise HarmonyUseError("could not launch PreserveAbility") from None
        if result.returncode or "error:" in (result.stdout + result.stderr).lower():
            raise HarmonyUseError("could not launch PreserveAbility")

    def panel(self, state):
        prefix = f"HU_CLIP:{self.request}:"
        deadline = time.monotonic() + 8
        while True:
            tree = self.device.ui_tree(max_elements=400, update_refs=False)
            window = self.device.focused_window()
            if window and tree.window_bundle == DEFAULT_BUNDLE:
                items = [
                    e
                    for e in tree.elements
                    if e.window_id == window.window_id
                    and e.bundle_name == DEFAULT_BUNDLE
                ]
                for e in items:
                    if e.text.startswith(prefix):
                        actual = e.text[len(prefix) :]
                        if actual == state:
                            return items
                        if actual in {
                            "changed",
                            "lost",
                            "expired",
                            "unsupported",
                            "denied",
                            "failed",
                        }:
                            self.pending = False
                            raise HarmonyUseError(f"clipboard helper reported {actual}")
                    elif e.text.startswith("HU_CLIP:"):
                        raise HarmonyUseError("another clipboard session is open")
            if time.monotonic() >= deadline:
                raise HarmonyUseError(f"helper did not confirm {state}")
            time.sleep(0.15)

    def click(self, items, key):
        button = _control(items, key)
        window = self.device.focused_window()
        if not window or window.window_id != button.window_id:
            raise HarmonyUseError("helper lost focus")
        self.device.click(*button.bounds.center)

    def target_focused(self):
        window = self.device.focused_window()
        return bool(
            window
            and window.window_id == self.target.window_id
            and window.pid == self.target.pid
            and window.display_id == 0
        )

    def target_items(self):
        tree = self.device.ui_tree(max_elements=400, update_refs=False)
        if not self.target_focused():
            raise HarmonyUseError("original window lost focus")
        items = [e for e in tree.elements if e.window_id == self.target.window_id]
        if not items or not tree.window_bundle:
            raise HarmonyUseError("cannot identify original window in layout")
        return tree.window_bundle, items

    def stage(self, text, original):
        self.open(text)
        items = self.panel("ready")
        _control(items, MINIMIZE)
        if self.device.clipboard_info() != original:
            raise HarmonyUseError("clipboard changed before snapshot")
        self.pending = True
        self.click(items, "PasteButton")
        items = self.panel("staged")
        temporary = self.device.clipboard_info()
        if (
            not _local_text(temporary)
            or temporary.owner != DEFAULT_BUNDLE
            or temporary.timestamp == original.timestamp
        ):
            raise HarmonyUseError("could not confirm temporary clipboard ownership")
        self.click(items, MINIMIZE)
        return temporary

    def run(self, text, click_at, submit, original):
        bundle, items = self.target_items()
        if click_at:
            x, y = click_at
            if not any(
                e.bounds.x <= x < e.bounds.x2 and e.bounds.y <= y < e.bounds.y2
                for e in items
            ):
                raise HarmonyUseError("coordinates outside the focused target")
            self.device.click(x, y)
            bundle, items = self.target_items()
        before = _field(items)
        if submit and not before:
            raise ValidationError("submit requires a verifiable focused input field")

        temporary = self.stage(text, original)
        current_bundle, items = self.target_items()
        current = _field(items)
        if current_bundle != bundle or (
            before and (not _same_field(before, current) or before.text != current.text)
        ):
            raise HarmonyUseError("target changed before paste")
        if self.device.clipboard_info() != temporary or not self.target_focused():
            raise HarmonyUseError("clipboard or target changed before paste")

        keys = (
            ["ctrl", "shift", "v"]
            if bundle == "com.huawei.hmos.hishell"
            else ["ctrl", "v"]
        )
        self.device.press_key(keys)
        # No replay. Only an observed edit authorizes automatic restoration.
        after_bundle, items = self.target_items()
        after = _field(items)
        verified = after_bundle == bundle and _verified(before, after, text)
        self.open()
        panel = self.panel("staged")
        if not verified:
            return {
                "clipboard": "manual",
                "requires_user_action": True,
                "paste_verified": False,
                "submitted": False,
                "message": MANUAL,
            }
        self.click(panel, "huRestore")
        restored = self.panel("restored")
        self.pending = False
        self.click(restored, "huClose")
        if submit:
            final_bundle, items = self.target_items()
            final = _field(items)
            if (
                final_bundle != bundle
                or not _same_field(after, final)
                or final.text != after.text
            ):
                raise HarmonyUseError(
                    "clipboard restored but target changed. Enter was not sent"
                )
            self.device.press_key(["enter"])
        return {"clipboard": "restored", "paste_verified": True, "submitted": submit}


def paste_restore(device, text, click_at, submit):
    backend = device.clipboard
    if backend is not None and not (
        isinstance(backend, HelperAbilityClipboard)
        and backend.bundle_name == DEFAULT_BUNDLE
        and backend.ability_name == DEFAULT_ABILITY
    ):
        raise ValidationError("paste_restore requires the stock helper")
    info = device.info()
    if (
        info.device_type != DeviceType.PC
        or not info.api_version.isdigit()
        or int(info.api_version) < 18
    ):
        raise HarmonyUseError("paste_restore requires a HarmonyOS PC with API 18+")
    require_helper_ability(device.transport, ABILITY)
    original = device.clipboard_info()
    if not _local_text(original):
        raise HarmonyUseError(
            "paste_restore requires one local plain-text clipboard record"
        )
    session = _Session(device)
    try:
        return session.run(text, click_at, submit, original)
    except HarmonyUseError as exc:
        if session.pending:
            raise HarmonyUseError(f"{exc}. {MANUAL}") from exc
        raise
