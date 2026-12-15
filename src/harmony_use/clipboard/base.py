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
from harmony_use.transport.base import CommandResult, is_disconnect_failure, shell_readonly

DEFAULT_BUNDLE = "org.harmonyuse.helper"
DEFAULT_ABILITY = "ClipboardAbility"


class ClipboardError(HarmonyUseError):
    """Clipboard operation failure with a machine-readable semantic reason."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "clipboard_unknown",
        helper_state: Optional[str] = None,
        clipboard_state: Optional[str] = None,
    ):
        super().__init__(message)
        self.reason = reason
        self.helper_state = helper_state
        self.clipboard_state = clipboard_state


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


def get_clipboard_info(transport, timeout: float = 30.0) -> ClipboardInfo:
    result = shell_readonly(
        transport,
        ["hidumper", "-s", "PasteboardService", "-a", "--data"],
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise ClipboardError("could not read clipboard metadata", reason="clipboard_unknown")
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

    def _wait_for_write(
        self,
        request: str,
        *,
        deadline=None,
        _clock=None,
        _sleep=None,
    ) -> None:
        # Only accept the latest event from the stock writer. Never use an
        # earlier success if another request has since written the clipboard.
        clock = _clock or time.monotonic
        sleep_fn = _sleep or time.sleep
        end_at = min(clock() + 3.0, deadline._end_at) if deadline is not None else clock() + 3.0
        prefix = f"/{DEFAULT_BUNDLE}/HUClipboard: "
        while True:
            if deadline is not None and not deadline.single_shot and deadline.expired():
                raise ClipboardError(
                    "deadline expired waiting for clipboard write",
                    reason="timeout",
                    clipboard_state="unknown",
                )
            remaining = end_at - clock()
            if remaining <= 0:
                break
            if deadline is not None:
                rem_io = deadline.io_timeout()
                if rem_io is None:
                    raise ClipboardError(
                        "deadline expired waiting for clipboard write",
                        reason="timeout",
                        clipboard_state="unknown",
                    )
                rem_io = min(remaining, rem_io)
            else:
                rem_io = remaining
            result = shell_readonly(
                self.transport,
                ["hilog", "-t", "app", "-T", "HUClipboard", "-z", "1"],
                timeout=rem_io,
                check=False,
            )
            if deadline is not None and not deadline.single_shot and deadline.expired():
                raise ClipboardError(
                    "deadline expired waiting for clipboard write",
                    reason="timeout",
                    clipboard_state="unknown",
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
                raise ClipboardError("clipboard helper failed to write", reason="receipt_mismatch")
            if deadline is not None or _clock is not None:
                sleep_for = min(0.1, max(0.0, end_at - clock()))
                if sleep_for > 0:
                    sleep_fn(sleep_for)
            else:
                sleep_fn(0.1)
        if deadline is not None and not deadline.single_shot and deadline.expired():
            raise ClipboardError(
                "deadline expired waiting for clipboard write",
                reason="timeout",
                clipboard_state="unknown",
            )
        raise ClipboardError(
            "clipboard write not confirmed. Check helper 0.2.1+ and hilog access",
            reason="receipt_mismatch",
        )

    def set_text(
        self,
        text: str,
        *,
        deadline=None,
        _clock=None,
        _sleep=None,
    ) -> ClipboardInfo:
        if not isinstance(text, str):
            raise ValidationError("clipboard text must be a string")
        clock = _clock or time.monotonic
        sleep_fn = _sleep or time.sleep

        def _pre_launch_expired() -> None:
            if deadline is not None and not deadline.single_shot and deadline.expired():
                raise ClipboardError(
                    "deadline expired before launching clipboard helper",
                    reason="timeout",
                    clipboard_state="unchanged",
                )

        _pre_launch_expired()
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
        if deadline is not None:
            rem_before = deadline.io_timeout()
            if rem_before is None:
                raise ClipboardError(
                    "deadline expired before launching clipboard helper",
                    reason="timeout",
                    clipboard_state="unchanged",
                )
            before = get_clipboard_info(self.transport, timeout=rem_before)
        else:
            before = get_clipboard_info(self.transport)
        if not request and not before.timestamp:
            # With no receipt, a missing baseline could make stale data look new.
            raise ClipboardError(
                "custom helper requires a clipboard timestamp before writing",
                reason="clipboard_unknown",
            )
        _pre_launch_expired()
        try:
            if deadline is not None:
                rem_start = deadline.io_timeout()
                if rem_start is None:
                    raise ClipboardError(
                        "deadline expired before launching clipboard helper",
                        reason="timeout",
                        clipboard_state="unchanged",
                    )
                result = self.transport.shell(args, timeout=rem_start)
            else:
                result = self.transport.shell(args)
        except CommandExecutionError as exc:
            pre_only = getattr(exc, "pre_dispatch_disconnect", False) or is_disconnect_failure(
                CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
                pre_dispatch_only=True,
            )
            if pre_only:
                raise ClipboardError(
                    "could not launch the clipboard helper",
                    reason="helper_missing",
                    clipboard_state="unchanged",
                ) from None
            is_timeout = getattr(exc, "timed_out", False) or (
                deadline is not None and not deadline.single_shot and deadline.expired()
            )
            reason = "clipboard_unknown" if is_timeout else "helper_missing"
            raise ClipboardError(
                "could not launch the clipboard helper",
                reason=reason,
                clipboard_state="unknown",
            ) from None
        # aa can report a launch failure in text with a zero shell exit code.
        output = result.stdout + "\n" + result.stderr
        if result.returncode or any(
            line.strip().lower().startswith(("error:", "[fail]"))
            for line in output.splitlines()
        ):
            raise ClipboardError(
                "could not launch the clipboard helper", reason="helper_missing"
            )
        # Allow the transient ability to close before routing input.
        if self.settle_s > 0:
            if deadline is not None:
                sleep_for = min(self.settle_s, max(0.0, deadline.remaining()))
                if sleep_for > 0:
                    sleep_fn(sleep_for)
            else:
                sleep_fn(self.settle_s)
        write_confirmed = False
        if request:
            try:
                if deadline is not None or _clock is not None or _sleep is not None:
                    self._wait_for_write(
                        request, deadline=deadline, _clock=clock, _sleep=sleep_fn
                    )
                else:
                    self._wait_for_write(request)
                write_confirmed = True
            except ClipboardError as exc:
                raise ClipboardError(
                    str(exc),
                    reason=exc.reason,
                    clipboard_state=exc.clipboard_state or "unknown",
                ) from None
        if deadline is not None:
            if not deadline.single_shot and deadline.expired():
                raise ClipboardError(
                    "deadline expired confirming clipboard write",
                    reason="timeout",
                    clipboard_state="written" if write_confirmed else "unknown",
                )
            rem_after = deadline.io_timeout()
            if rem_after is None:
                raise ClipboardError(
                    "deadline expired confirming clipboard write",
                    reason="timeout",
                    clipboard_state="written" if write_confirmed else "unknown",
                )
        try:
            if deadline is not None:
                written = get_clipboard_info(self.transport, timeout=rem_after)
            else:
                written = get_clipboard_info(self.transport)
        except ClipboardError as exc:
            raise ClipboardError(
                str(exc),
                reason=exc.reason,
                clipboard_state="written" if write_confirmed else "unknown",
            ) from None
        if deadline is not None and not deadline.single_shot and deadline.expired():
            raise ClipboardError(
                "deadline expired confirming clipboard write",
                reason="timeout",
                clipboard_state="written" if write_confirmed else "unknown",
            )
        if (
            not written.timestamp
            or written.timestamp == before.timestamp
            or written.owner != self.bundle_name
            or written.source_device != "local"
            or written.record_count != 1
            or written.mime_types != ["text/plain"]
        ):
            raise ClipboardError(
                "could not confirm a fresh helper clipboard write",
                reason="receipt_mismatch",
                clipboard_state="written" if write_confirmed else "unknown",
            )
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


def require_helper_ability(
    transport, ability: str, *, timeout: float = 30.0
) -> None:
    """Check the installed stock helper before launching a clipboard operation."""
    message = f"paste mode requires an enabled, visible {DEFAULT_BUNDLE}/{ability}"
    if ability == DEFAULT_ABILITY:
        message += " or a custom helper configured with HARMONY_CLIPBOARD_HELPER"
    try:
        data = bundle_info(transport, DEFAULT_BUNDLE, timeout=timeout)
    except CommandExecutionError as exc:
        reason = "timeout" if getattr(exc, "timed_out", False) else "helper_missing"
        raise ClipboardError(f"{message} ({exc})", reason=reason) from exc
    if not _has_clipboard_ability(data, ability):
        raise ClipboardError(message, reason="helper_missing")


def discover_clipboard(transport, *, timeout: float = 30.0) -> HelperAbilityClipboard:
    """Resolve the stock writer for one explicit paste, without launching it."""
    require_helper_ability(transport, DEFAULT_ABILITY, timeout=timeout)
    return HelperAbilityClipboard(transport, DEFAULT_BUNDLE)
