"""Opt-in foreground paste. The saved PasteData never leaves the helper."""

from __future__ import annotations

import base64
import inspect
import time
import uuid

from harmony_use.actions import input as input_actions
from harmony_use.actions.keycodes import parse_key_combo
from harmony_use.clipboard.base import (
    DEFAULT_ABILITY,
    DEFAULT_BUNDLE,
    ClipboardError,
    HelperAbilityClipboard,
    require_helper_ability,
)
from harmony_use.errors import (
    BlockedActionError,
    CommandExecutionError,
    HarmonyUseError,
    HumanInterventionError,
    TransportError,
    ValidationError,
)
from harmony_use.models import DeviceType
from harmony_use.perception.a11y import dump_query_tree
from harmony_use.transport.base import CommandResult, is_disconnect_failure

ABILITY = "PreserveAbility"
MINIMIZE = "EnhanceMinimizeBtn"
FIELDS = {"TextInput", "TextArea", "SearchField"}
MANUAL = (
    "Do not retry or submit automatically. Check the target. "
    "Reopen the helper window if minimized. "
    "Choose Restore clipboard within two minutes of starting or Discard snapshot."
)
UNRECOVERABLE_MANUAL = (
    "Do not retry automatically or overwrite newer clipboard contents. "
    "The helper clipboard snapshot expired or could not be restored automatically. "
    "Check the target field and verify or restore your clipboard manually."
)
RESTORED_CLOSE_MANUAL = (
    "Clipboard was restored, but closing the helper window failed. "
    "Do not retry automatically. Close the helper window manually if it remains open."
)


class PreservePendingError(HarmonyUseError):
    """Raised when paste_restore fails after staging a snapshot that still needs manual recovery."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "restore_pending",
        clipboard: str = "manual",
        requires_user_action: bool = True,
        dispatched: bool = False,
        dispatch: str | None = None,
        paste_verified: bool = False,
        guidance: str = MANUAL,
        phase: str = "restore",
    ):
        super().__init__(message)
        self.reason = reason
        self.clipboard = clipboard
        self.requires_user_action = requires_user_action
        self.dispatch = (
            dispatch
            if dispatch is not None
            else ("dispatched" if dispatched else "not_sent")
        )
        self.dispatched = self.dispatch == "dispatched"
        self.paste_verified = paste_verified
        self.submitted = False
        self.guidance = guidance
        self.phase = phase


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


def _is_unpatched_method(obj, name: str) -> bool:
    bound = getattr(obj, name, None)
    cls_attr = getattr(type(obj), name, None)
    return cls_attr is not None and getattr(bound, "__func__", None) is cls_attr


def _call_with_timeout(fn, timeout, *args, **kwargs):
    if timeout is not None and "timeout" not in kwargs:
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            if "timeout" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            ):
                kwargs["timeout"] = timeout
        except (TypeError, ValueError):
            pass
    return fn(*args, **kwargs)


def _call_with_deadline_kwargs(fn, timeout, deadline, *args, **kwargs):
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if timeout is not None and "timeout" not in kwargs and ("timeout" in params or has_kw):
            kwargs["timeout"] = timeout
        if deadline is not None and "deadline" not in kwargs and ("deadline" in params or has_kw):
            kwargs["deadline"] = deadline
    except (TypeError, ValueError):
        pass
    return fn(*args, **kwargs)


def _deadline_expired(deadline) -> bool:
    return bool(deadline is not None and not deadline.single_shot and deadline.expired())


def _deadline_io_timeout(deadline, fallback=None):
    if deadline is None:
        return fallback
    if _deadline_expired(deadline):
        raise ClipboardError("deadline expired", reason="timeout")
    rem = deadline.io_timeout()
    if rem is None:
        raise ClipboardError("deadline expired", reason="timeout")
    return min(rem, fallback) if fallback is not None else rem


def _read_clipboard_info(device, *, deadline=None, timeout=None):
    t = _deadline_io_timeout(deadline, timeout)
    info = _call_with_timeout(device.clipboard_info, t)
    if _deadline_expired(deadline):
        raise ClipboardError("deadline expired", reason="timeout")
    return info


def _control(elements, key):
    if key == "PasteButton":
        matches = [e for e in elements if e.element_type == key]
    else:
        matches = [
            e for e in elements if e.resource_id == key and e.element_type == "Button"
        ]
    if len(matches) != 1:
        raise ClipboardError(
            f"missing or ambiguous helper control {key}", reason="element_not_found"
        )
    return matches[0]


class _Session:
    def __init__(
        self,
        device,
        *,
        clock=None,
        sleep=None,
        strict_unique_focus: bool = False,
        deadline=None,
    ):
        self.device = device
        self.transport = device.transport
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._strict_unique_focus = strict_unique_focus
        self._deadline = deadline
        self.request = uuid.uuid4().hex
        self.pending = False
        self.target = self._focused_window_display0()
        if not self.target:
            raise ClipboardError(
                "paste_restore needs a focused target on display 0", reason="focus_lost"
            )

    def _focused_window_display0(self, *, use_deadline: bool = True):
        dl = self._deadline if use_deadline else None
        t = _deadline_io_timeout(dl)
        if self._strict_unique_focus:
            focused = [
                w
                for w in _call_with_timeout(self.device.windows, t)
                if w.visible and w.focused and w.display_id == 0
            ]
            if _deadline_expired(dl):
                raise ClipboardError("deadline expired", reason="timeout")
            return focused[0] if len(focused) == 1 else None
        win = self.device.focused_window()
        if win is not None and win.display_id == 0:
            return win
        focused = [
            w
            for w in _call_with_timeout(self.device.windows, t)
            if w.visible and w.focused and w.display_id == 0
        ]
        return focused[0] if len(focused) == 1 else None

    def open(self, text=None, *, use_deadline: bool = True):
        # A resume never carries the payload. A restarted helper must report loss.
        dl = self._deadline if use_deadline else None
        t = _deadline_io_timeout(dl)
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
            result = (
                self.transport.shell(argv, timeout=t)
                if t is not None
                else self.transport.shell(argv)
            )
        except CommandExecutionError as exc:
            # Command errors can include the entire base64-encoded payload.
            if getattr(exc, "timed_out", False) or _deadline_expired(dl):
                raise ClipboardError(
                    "could not launch PreserveAbility", reason="timeout"
                ) from None
            raise ClipboardError(
                "could not launch PreserveAbility", reason="helper_missing"
            ) from None
        if result.returncode or "error:" in (result.stdout + result.stderr).lower():
            raise ClipboardError(
                "could not launch PreserveAbility", reason="helper_missing"
            )
        if text is not None and _deadline_expired(dl):
            raise ClipboardError("deadline expired before staging", reason="timeout")

    def panel(self, state, *, use_deadline: bool = True):
        dl = self._deadline if use_deadline else None
        prefix = f"HU_CLIP:{self.request}:"
        panel_deadline = (
            min(self._clock() + 8, dl._end_at) if dl is not None else self._clock() + 8
        )
        while True:
            t = _deadline_io_timeout(dl)
            tree = _call_with_deadline_kwargs(
                self.device.ui_tree, t, dl, max_elements=400, update_refs=False
            )
            window = self._focused_window_display0(use_deadline=use_deadline)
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
                            if _deadline_expired(dl):
                                raise ClipboardError(
                                    f"deadline expired waiting for {state}",
                                    reason="timeout",
                                )
                            return items
                        if actual in {
                            "changed",
                            "lost",
                            "expired",
                            "unsupported",
                            "denied",
                            "failed",
                        }:
                            # These are terminal Helper states. A PasteButton
                            # attempt is not proof of a saved or restorable snapshot.
                            attempted = self.pending
                            self.pending = False
                            reason = {
                                "changed": "clipboard_changed",
                                "unsupported": "replace_unsupported",
                                "denied": "clipboard_unconfigured",
                            }.get(actual, "clipboard_unknown")
                            uncertain = attempted and actual not in {"unsupported", "denied"}
                            raise ClipboardError(
                                f"clipboard helper reported {actual}",
                                reason=reason,
                                helper_state=actual,
                                clipboard_state="unknown" if uncertain else "unchanged",
                            )
                    elif e.text.startswith("HU_CLIP:"):
                        raise ClipboardError(
                            "another clipboard session is open",
                            reason="clipboard_unknown",
                        )
            if self._clock() >= panel_deadline or _deadline_expired(dl):
                raise ClipboardError(
                    f"helper did not confirm {state}", reason="timeout"
                )
            sleep_for = min(0.15, max(0.0, panel_deadline - self._clock()))
            if sleep_for > 0:
                self._sleep(sleep_for)

    def click(
        self,
        items,
        key,
        *,
        use_deadline: bool = True,
        mark_pending_on_dispatch: bool = False,
    ):
        dl = self._deadline if use_deadline else None
        button = _control(items, key)
        window = self._focused_window_display0(use_deadline=use_deadline)
        if not window or window.window_id != button.window_id:
            raise ClipboardError("helper lost focus", reason="focus_lost")
        if _is_unpatched_method(self.device, "click"):
            self.device.guard.before_action(0, deadline=dl)
            if _deadline_expired(dl):
                raise ClipboardError("deadline expired", reason="timeout")
            window = self._focused_window_display0(use_deadline=use_deadline)
            if not window or window.window_id != button.window_id:
                raise ClipboardError("helper lost focus", reason="focus_lost")
            if self.device.guard.is_dry_run:
                return
            if mark_pending_on_dispatch:
                self.pending = True
            try:
                input_actions.click(
                    self.transport, button.bounds.center[0], button.bounds.center[1], 0, 0
                )
            except CommandExecutionError as exc:
                pre_only = getattr(
                    exc, "pre_dispatch_disconnect", False
                ) or is_disconnect_failure(
                    CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
                    pre_dispatch_only=True,
                )
                if mark_pending_on_dispatch and pre_only:
                    self.pending = False
                raise
            try:
                self.device.guard.after_action(0, deadline=dl)
            except Exception as exc:
                try:
                    exc.after_dispatch = True
                except Exception:
                    pass
                raise
            return
        if _deadline_expired(dl):
            raise ClipboardError("deadline expired", reason="timeout")
        if mark_pending_on_dispatch:
            self.pending = True
        self.device.click(*button.bounds.center)

    def target_focused(self, *, use_deadline: bool = True):
        window = self._focused_window_display0(use_deadline=use_deadline)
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
        if _deadline_expired(self._deadline):
            raise ClipboardError("deadline expired before staging", reason="timeout")
        self.open(text, use_deadline=True)
        items = self.panel("ready", use_deadline=True)
        _control(items, MINIMIZE)
        if _read_clipboard_info(self.device, deadline=self._deadline) != original:
            raise ClipboardError(
                "clipboard changed before snapshot", reason="clipboard_changed"
            )
        if _deadline_expired(self._deadline):
            raise ClipboardError("deadline expired before staging", reason="timeout")
        self.click(
            items,
            "PasteButton",
            use_deadline=True,
            mark_pending_on_dispatch=True,
        )
        items = self.panel("staged", use_deadline=True)
        temporary = _read_clipboard_info(self.device, deadline=self._deadline)
        if (
            not _local_text(temporary)
            or temporary.owner != DEFAULT_BUNDLE
            or temporary.timestamp == original.timestamp
        ):
            raise ClipboardError(
                "could not confirm temporary clipboard ownership",
                reason="receipt_mismatch",
            )
        self.click(items, MINIMIZE, use_deadline=True)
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
        keys = (
            ["ctrl", "shift", "v"]
            if bundle == "com.huawei.hmos.hishell"
            else ["ctrl", "v"]
        )
        if _is_unpatched_method(self.device, "press_key"):
            codes = parse_key_combo(keys)
            self.device.guard.check_keys(codes)
            self.device.guard.before_action(0)
            if self.device.clipboard_info() != temporary or not self.target_focused():
                raise HarmonyUseError("clipboard or target changed before paste")
            if not self.device.guard.is_dry_run:
                input_actions.press_keys(self.transport, codes, 0)
                self.device.guard.after_action(0)
        else:
            if self.device.clipboard_info() != temporary or not self.target_focused():
                raise HarmonyUseError("clipboard or target changed before paste")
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


def check_paste_restore_preconditions(
    device,
    *,
    display_id: int = 0,
    timeout: float | None = None,
    deadline=None,
):
    """Verify platform, helper, and local clipboard preconditions before any mutation."""
    if display_id != 0:
        raise ClipboardError(
            "paste_restore only supports display 0",
            reason="replace_unsupported",
        )
    backend = device.clipboard
    if backend is not None and not (
        isinstance(backend, HelperAbilityClipboard)
        and backend.bundle_name == DEFAULT_BUNDLE
        and backend.ability_name == DEFAULT_ABILITY
    ):
        raise ValidationError("paste_restore requires the stock helper")
    t_info = _deadline_io_timeout(deadline, timeout)
    info = device.info(timeout=t_info) if t_info is not None else device.info()
    if (
        info.device_type != DeviceType.PC
        or not info.api_version.isdigit()
        or int(info.api_version) < 18
    ):
        raise ClipboardError(
            "paste_restore requires a HarmonyOS PC with API 18+",
            reason="replace_unsupported",
        )
    t_helper = _deadline_io_timeout(deadline, timeout)
    _call_with_timeout(require_helper_ability, t_helper, device.transport, ABILITY)
    original = _read_clipboard_info(device, deadline=deadline, timeout=timeout)
    if not _local_text(original):
        raise ClipboardError(
            "paste_restore requires one local plain-text clipboard record",
            reason="clipboard_unconfigured",
        )
    if _deadline_expired(deadline):
        raise ClipboardError("deadline expired", reason="timeout")
    return original


def fill_paste_restore(
    device,
    value: str,
    anchor_fn,
    *,
    bundle_name: str | None = None,
    window_id: int | None = None,
    merge_windows: bool = False,
    expected_before_text: str = "",
    expected_window_id: int | None = None,
    expected_pid: int | None = None,
    expected_bundle: str | None = None,
    deadline=None,
    echo_timeout_s: float = 3.0,
    validate_field_fn=None,
    _clock=None,
    _sleep=None,
) -> dict:
    """Whole-value verified paste_restore for Locator.fill with structured pending errors."""
    clock = _clock or time.monotonic
    sleep_fn = _sleep or time.sleep

    if expected_window_id is None or expected_window_id <= 0:
        raise ClipboardError(
            "paste_restore requires a positive expected_window_id", reason="focus_lost"
        )

    rem = _deadline_io_timeout(deadline)
    original = check_paste_restore_preconditions(
        device, display_id=0, timeout=rem, deadline=deadline
    )

    keys = (
        ["ctrl", "shift", "v"]
        if (expected_bundle or bundle_name) == "com.huawei.hmos.hishell"
        else ["ctrl", "v"]
    )
    device.guard.check_keys(parse_key_combo(keys))

    session = _Session(
        device,
        clock=clock,
        sleep=sleep_fn,
        strict_unique_focus=True,
        deadline=deadline,
    )
    if session.target.window_id != expected_window_id:
        raise ClipboardError("target window lost focus before paste_restore", reason="focus_lost")
    if expected_pid is not None and session.target.pid != expected_pid:
        raise ClipboardError("target process changed before paste_restore", reason="focus_lost")

    def _read_anchored(*, check_editable: bool = False):
        t_rem = _deadline_io_timeout(deadline, 30.0)
        tree = dump_query_tree(
            device.transport,
            display_id=0,
            bundle_name=bundle_name,
            window_id=window_id,
            merge_windows=merge_windows,
            timeout=t_rem,
            deadline=deadline,
        )
        if not session.target_focused(use_deadline=True):
            raise ClipboardError("original window lost focus", reason="focus_lost")
        node = anchor_fn(tree)
        if node is None:
            raise ClipboardError("target field identity lost", reason="target_replaced")
        if check_editable:
            opacity = getattr(node, "opacity", None)
            if (
                getattr(node, "enabled", True) is False
                or getattr(node, "visible", True) is False
                or (opacity is not None and opacity <= 0)
                or getattr(node, "editable", None) is False
                or getattr(node, "read_only", None) is True
                or getattr(node, "password", None) is True
                or getattr(node, "multiline", None) is True
            ):
                raise ClipboardError("target field is no longer editable", reason="target_replaced")
            if validate_field_fn is not None:
                disps = _call_with_timeout(device.displays, _deadline_io_timeout(deadline))
                wins = _call_with_timeout(device.windows, _deadline_io_timeout(deadline))
                if _deadline_expired(deadline):
                    raise ClipboardError("deadline expired", reason="timeout")
                _pt, fail_reason, _retryable = validate_field_fn(tree, node, disps, wins)
                if fail_reason is not None:
                    raise ClipboardError(f"target field became {fail_reason}", reason=fail_reason)
        return node

    def _require_focused_field():
        node = _read_anchored(check_editable=True)
        if node.focused is not True:
            raise ClipboardError("target field lost focus", reason="focus_lost")
        if node.text != expected_before_text:
            raise ClipboardError("target field changed before paste", reason="target_replaced")

    staged = False
    paste_dispatch = "not_sent"
    verified = False
    recovering = False
    restored_confirmed = False
    try:
        before_node = _read_anchored(check_editable=True)
        if before_node.text != expected_before_text:
            raise ClipboardError("target field changed before staging", reason="target_replaced")

        if _deadline_expired(deadline):
            raise ClipboardError("deadline expired before staging", reason="timeout")

        temporary = session.stage(value, original)
        staged = True

        current = _read_anchored(check_editable=True)
        if current.text != expected_before_text:
            raise ClipboardError("target field changed before paste", reason="target_replaced")
        if current.focused is not True:
            cx, cy = current.bounds.center
            if _is_unpatched_method(device, "click"):
                device.guard.before_action(0, deadline=deadline)
                if _deadline_expired(deadline):
                    raise ClipboardError("deadline expired before refocus", reason="timeout")
                if not session.target_focused(use_deadline=True):
                    raise ClipboardError("original window lost focus", reason="focus_lost")
                if not device.guard.is_dry_run:
                    input_actions.click(device.transport, cx, cy, 0, 0)
                    try:
                        device.guard.after_action(0, deadline=deadline)
                    except Exception as exc:
                        try:
                            exc.after_dispatch = True
                        except Exception:
                            pass
                        raise
            else:
                if _deadline_expired(deadline):
                    raise ClipboardError("deadline expired before refocus", reason="timeout")
                device.click(cx, cy, display_id=0, coord_space="physical")
            _require_focused_field()

        direct = _is_unpatched_method(device, "press_key")
        if direct:
            codes = parse_key_combo(keys)
            device.guard.check_keys(codes)
            if (
                device.guard.config.hitl_guard
                and _read_clipboard_info(device, deadline=deadline) != temporary
            ):
                raise ClipboardError("clipboard changed before paste", reason="clipboard_changed")
            device.guard.before_action(0, deadline=deadline)
            if device.guard.config.hitl_guard:
                _require_focused_field()

        # The receipt read can itself block. Check WMS last, and keep all
        # read-only failures outside the key transport's uncertainty boundary.
        if _read_clipboard_info(device, deadline=deadline) != temporary:
            raise ClipboardError("clipboard changed before paste", reason="clipboard_changed")
        if not session.target_focused():
            raise ClipboardError("original window lost focus", reason="focus_lost")
        _deadline_io_timeout(deadline)
        try:
            if direct:
                if not device.guard.is_dry_run:
                    input_actions.press_keys(device.transport, codes, 0)
                    paste_dispatch = "dispatched"
            else:
                device.press_key(keys)
                paste_dispatch = "dispatched"
        except (BlockedActionError, HumanInterventionError) as exc:
            if getattr(exc, "after_dispatch", False):
                paste_dispatch = "dispatched"
            raise
        except CommandExecutionError as exc:
            if getattr(exc, "after_dispatch", False):
                paste_dispatch = "dispatched"
            else:
                pre_only = getattr(exc, "pre_dispatch_disconnect", False) or is_disconnect_failure(
                    CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
                    pre_dispatch_only=True,
                )
                paste_dispatch = "not_sent" if pre_only else "dispatch_unknown"
            raise
        except ClipboardError:
            raise
        except Exception as exc:
            paste_dispatch = (
                "dispatched" if getattr(exc, "after_dispatch", False) else "dispatch_unknown"
            )
            raise

        if direct and paste_dispatch == "dispatched":
            device.guard.after_action(0, deadline=deadline)

        # Poll the anchored field for whole-value equality BEFORE switching back to PreserveAbility.
        echo_deadline = clock() + echo_timeout_s
        if deadline is not None:
            echo_deadline = min(echo_deadline, deadline._end_at)
        while True:
            after_node = _read_anchored()
            if _deadline_expired(deadline):
                break
            if after_node.text == value:
                verified = True
                break
            if clock() >= echo_deadline:
                break
            sleep_fn(min(0.2, max(0.0, echo_deadline - clock())))

        recovering = True
        session._deadline = None
        session.open()
        panel = session.panel("staged")
        if not verified:
            return {
                "clipboard": "manual",
                "requires_user_action": True,
                "paste_verified": False,
                "dispatch": paste_dispatch,
                "dispatched": paste_dispatch == "dispatched",
                "submitted": False,
                "message": MANUAL,
            }
        session.click(panel, "huRestore")
        restored = session.panel("restored")
        session.pending = False
        restored_confirmed = True
        session.click(restored, "huClose")
        return {
            "clipboard": "restored",
            "requires_user_action": False,
            "paste_verified": True,
            "dispatch": paste_dispatch,
            "dispatched": paste_dispatch == "dispatched",
            "submitted": False,
        }
    except PreservePendingError:
        raise
    except Exception as exc:
        if isinstance(exc, (BlockedActionError, HumanInterventionError)) and not (
            staged or session.pending or paste_dispatch != "not_sent"
        ):
            raise
        if restored_confirmed:
            if isinstance(exc, HumanInterventionError):
                reason = "human_intervention"
            elif isinstance(exc, BlockedActionError):
                reason = "blocked_action"
            elif getattr(exc, "after_dispatch", False):
                reason = "post_guard_failed"
            elif isinstance(exc, (CommandExecutionError, TransportError)):
                reason = "timeout" if getattr(exc, "timed_out", False) else "transport_error"
            elif getattr(exc, "reason", None) and getattr(exc, "reason", None) != "restore_pending":
                reason = exc.reason
            elif "focus" in str(exc).lower():
                reason = "focus_lost"
            elif "missing or ambiguous helper control" in str(exc).lower():
                reason = "element_not_found"
            else:
                reason = "unverified"
            raise PreservePendingError(
                f"{exc}. {RESTORED_CLOSE_MANUAL}",
                reason=reason,
                clipboard="restored",
                requires_user_action=True,
                dispatch=paste_dispatch,
                paste_verified=verified,
                guidance=RESTORED_CLOSE_MANUAL,
                phase="restore",
            ) from None
        terminal = getattr(exc, "helper_state", None)
        uncertain = terminal and getattr(exc, "clipboard_state", None) == "unknown"
        if staged or session.pending or paste_dispatch != "not_sent" or uncertain:
            if isinstance(exc, HumanInterventionError):
                reason = "human_intervention"
            elif isinstance(exc, BlockedActionError):
                reason = "blocked_action"
            elif isinstance(exc, TransportError) and not recovering:
                reason = "timeout" if getattr(exc, "timed_out", False) else "transport_error"
            else:
                reason = getattr(exc, "reason", "restore_pending")
            if terminal:
                # The Helper has discarded its snapshot. A conflict or a failed
                # write may have happened after board.setData already ran.
                clip_state = "unknown"
                guidance = UNRECOVERABLE_MANUAL
            else:
                clip_state = "manual" if (session.pending or staged) else "unknown"
                guidance = MANUAL
            raise PreservePendingError(
                f"{exc}. {guidance}",
                reason=reason,
                clipboard=clip_state,
                requires_user_action=True,
                dispatch=paste_dispatch,
                paste_verified=verified,
                guidance=guidance,
                phase="clipboard_write" if uncertain and not staged else "restore",
            ) from None
        raise
