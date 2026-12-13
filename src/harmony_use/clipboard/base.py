"""Clipboard metadata parsing and optional helper-backed clipboard access."""

from __future__ import annotations

import base64
import os
import re
import time
import uuid
from typing import Optional, Protocol

from harmony_use.actions.apps import bundle_info
from harmony_use.errors import CommandExecutionError, HarmonyUseError, ValidationError
from harmony_use.models import ClipboardInfo
from harmony_use.transport.base import shell_readonly

DEFAULT_BUNDLE = "org.harmonyuse.helper"
DEFAULT_ABILITY = "ClipboardAbility"


def parse_clipboard_info(text: str) -> ClipboardInfo:
    """Parse hidumper PasteboardService output into structured metadata."""
    values = {
        "owner": "",
        "timestamp": "",
        "mime_types": [],
        "record_count": 0,
        "source_device": "",
    }
    for raw in text.splitlines():
        line = raw.strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lstrip("|").strip().lower().replace(" ", "_")
        value = value.strip().strip("[]{}")
        if key == "owner":
            values["owner"] = value
        elif key == "timestamp":
            values["timestamp"] = value
        elif key in {"mime_types", "mime_type", "mimetypes"}:
            values["mime_types"] = [
                part.strip() for part in value.split(",") if part.strip()
            ]
        elif key == "record_count":
            try:
                values["record_count"] = int(value)
            except ValueError:
                pass
        elif key in {"source_device", "source_device_id"}:
            values["source_device"] = value
    return ClipboardInfo(**values)


def get_clipboard_info(transport) -> ClipboardInfo:
    result = shell_readonly(
        transport, ["hidumper", "-s", "PasteboardService", "-a", "--data"], check=False
    )
    if result.returncode:
        raise HarmonyUseError("could not read clipboard metadata")
    return parse_clipboard_info(result.stdout or "")


class ClipboardBackend(Protocol):
    def set_text(self, text: str) -> ClipboardInfo | None: ...

    def get_text(self) -> str: ...


class HelperAbilityClipboard:
    """Clipboard backend delegated to an optional on-device helper ability."""

    def __init__(
        self,
        transport,
        bundle_name: str,
        ability_name: str = DEFAULT_ABILITY,
        settle_s: float = 0.2,
    ):
        self.transport = transport
        self.bundle_name = bundle_name
        self.ability_name = ability_name
        self.settle_s = settle_s

    def _wait_for_write(self, request: str) -> None:
        # Only accept the latest event from the stock writer. Never use an
        # earlier success if another request has since written the clipboard.
        deadline = time.monotonic() + 3
        prefix = f"/{DEFAULT_BUNDLE}/HUClipboard: "
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            result = shell_readonly(
                self.transport,
                ["hilog", "-t", "app", "-T", "HUClipboard", "-z", "1"],
                timeout=remaining,
                check=False,
            )
            if result.returncode:
                break
            # HiTrace may add a bracketed trace ID before the message.
            line = result.stdout.rstrip().split("\n")[-1]
            message = line.partition(prefix)[2]
            message = re.sub(r"^\[[0-9a-fA-F ]+\]\s*", "", message)
            if message == f"written {request}":
                return
            if message == f"failed {request}":
                raise HarmonyUseError("clipboard helper failed to write")
            time.sleep(0.1)
        raise HarmonyUseError(
            "clipboard write not confirmed. Check helper 0.2.1+ and hilog access"
        )

    def set_text(self, text: str) -> ClipboardInfo:
        if not isinstance(text, str):
            raise ValidationError("clipboard text must be a string")
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        stock = (
            self.bundle_name == DEFAULT_BUNDLE and self.ability_name == DEFAULT_ABILITY
        )
        request = uuid.uuid4().hex if stock else None
        # Older stock helpers ignore the new action, leaving the clipboard alone.
        args = ["aa", "start", "-b", self.bundle_name, "-a", self.ability_name]
        args.extend(["--ps", "action", "set_confirmed" if stock else "set"])
        if request:
            args.extend(["--ps", "request", request])
        args.extend(["--ps", "text_b64", encoded])
        before = get_clipboard_info(self.transport)
        if not request and not before.timestamp:
            # With no receipt, a missing baseline could make stale data look new.
            raise HarmonyUseError(
                "custom helper requires a clipboard timestamp before writing"
            )
        try:
            result = self.transport.shell(args)
        except CommandExecutionError:
            raise HarmonyUseError("could not launch the clipboard helper") from None
        # aa can report a launch failure in text with a zero shell exit code.
        output = result.stdout + "\n" + result.stderr
        if result.returncode or any(
            line.strip().lower().startswith(("error:", "[fail]"))
            for line in output.splitlines()
        ):
            raise HarmonyUseError("could not launch the clipboard helper")
        # Allow the transient ability to close before routing input.
        if self.settle_s > 0:
            time.sleep(self.settle_s)
        if request:
            self._wait_for_write(request)
        written = get_clipboard_info(self.transport)
        if (
            not written.timestamp
            or written.timestamp == before.timestamp
            or written.owner != self.bundle_name
            or written.source_device != "local"
            or written.record_count != 1
            or written.mime_types != ["text/plain"]
        ):
            raise HarmonyUseError("could not confirm a fresh helper clipboard write")
        return written

    def get_text(self) -> str:
        raise HarmonyUseError(
            "reading clipboard text requires an interactive helper output channel; "
            "use get_clipboard_info() for metadata"
        )


def clipboard_from_env(transport) -> Optional[HelperAbilityClipboard]:
    """Return only the explicitly configured writer, without discovery."""
    return clipboard_settings_from_env(transport)[0]


def clipboard_settings_from_env(
    transport,
) -> tuple[Optional[HelperAbilityClipboard], bool]:
    """Return the explicit writer and whether helper discovery is disabled."""
    configured = os.environ.get("HARMONY_CLIPBOARD_HELPER", "").strip()
    if not configured:
        return None, False
    if configured.lower() == "off":
        return None, True
    if "/" in configured:
        bundle, ability = configured.split("/", 1)
    else:
        bundle, ability = configured, DEFAULT_ABILITY
    if not bundle or not ability or "/" in ability:
        raise ValidationError(
            "HARMONY_CLIPBOARD_HELPER must be bundle or bundle/ability"
        )
    return HelperAbilityClipboard(transport, bundle, ability), False


def _has_clipboard_ability(data: dict, name: str) -> bool:
    if data.get("name") != DEFAULT_BUNDLE:
        return False
    app = data.get("applicationInfo", {})
    if not isinstance(app, dict) or app.get("enabled", True) is not True:
        return False
    modules = data.get("hapModuleInfos", [])
    if not isinstance(modules, list):
        return False
    for container in [data, *modules]:
        if not isinstance(container, dict):
            continue
        abilities = container.get("abilityInfos")
        if not isinstance(abilities, list):
            continue
        for ability in abilities:
            if (
                isinstance(ability, dict)
                and ability.get("name") == name
                and ability.get("bundleName", DEFAULT_BUNDLE) == DEFAULT_BUNDLE
                and ability.get("enabled") is True
                and ability.get("visible", ability.get("exported")) is True
            ):
                return True
    return False


def require_helper_ability(transport, ability: str) -> None:
    """Check the installed stock helper before launching a clipboard operation."""
    message = f"paste mode requires an enabled, visible {DEFAULT_BUNDLE}/{ability}"
    if ability == DEFAULT_ABILITY:
        message += " or a custom helper configured with HARMONY_CLIPBOARD_HELPER"
    try:
        data = bundle_info(transport, DEFAULT_BUNDLE)
    except CommandExecutionError as exc:
        raise HarmonyUseError(f"{message} ({exc})") from exc
    if not _has_clipboard_ability(data, ability):
        raise HarmonyUseError(message)


def discover_clipboard(transport) -> HelperAbilityClipboard:
    """Resolve the stock writer for one explicit paste, without launching it."""
    require_helper_ability(transport, DEFAULT_ABILITY)
    return HelperAbilityClipboard(transport, DEFAULT_BUNDLE)
