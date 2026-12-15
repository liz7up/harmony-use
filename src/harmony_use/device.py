"""High-level HarmonyOS device facade."""

from __future__ import annotations

import math
import time
from typing import Optional

from harmony_use.actions import apps as app_actions
from harmony_use.actions import input as input_actions
from harmony_use.actions import management as mgmt_actions
from harmony_use.actions.keycodes import parse_key_combo
from harmony_use.clipboard import (
    clipboard_settings_from_env,
    discover_clipboard,
    get_clipboard_info,
)
from harmony_use.clipboard.preserve import paste_restore
from harmony_use.errors import (
    CommandExecutionError,
    ElementNotFoundError,
    HarmonyUseError,
    ValidationError,
    WindowFocusError,
)
from harmony_use.models import (
    ActionResult,
    ChangeResult,
    ClipboardInfo,
    CoordinateMapper,
    DeviceInfo,
    DeviceType,
    SafetyConfig,
)
from harmony_use.perception.a11y import dump_ui_tree, resolve_element
from harmony_use.perception.device_info import (
    device_props_script,
    device_type_from_props,
    get_cursor_info,
    get_device_info,
    get_last_input_time_us,
    list_displays,
    parse_cursor_info,
    parse_device_props,
    parse_dms_displays,
    parse_last_input_times,
    parse_mmi_displays,
)
from harmony_use.perception.screen import capture_screenshot
from harmony_use.perception.vision import (
    annotate_screenshot,
    compute_image_diff,
    crop_screenshot,
)
from harmony_use.perception.windows import (
    list_windows,
    occluding_window,
    parse_windows,
    resolve_window_bundle,
)
from harmony_use.safety.guard import SafetyGuard
from harmony_use.semantic.locator import Locator, LocatorSpec
from harmony_use.transport import create_transport, shell_batch_readonly, shell_readonly
from harmony_use.transport.base import has_hdc_fail

_BUTTONS = {"left": 0, "right": 1, "middle": 2}


def _normalize_button(button) -> int:
    if isinstance(button, str):
        normalized = button.strip().lower()
        if normalized in _BUTTONS:
            return _BUTTONS[normalized]
    elif (
        isinstance(button, int) and not isinstance(button, bool) and button in (0, 1, 2)
    ):
        return button
    raise ValidationError("button must be left/right/middle or integer 0/1/2")


class HarmonyDevice:
    """Facade combining perception, input actions, coordinate mapping, and safety."""

    _submit_settle_s: float = 0.25

    def __init__(
        self, transport, safety: Optional[SafetyConfig] = None, clipboard=None
    ):
        self.transport = transport
        self.guard = SafetyGuard(
            safety or SafetyConfig(),
            lambda display=0: get_last_input_time_us(
                self.transport, display, timeout=self.guard.query_timeout
            ),
        )
        self._device_info = None
        self._displays_cache: Optional[list] = None
        self.clipboard = clipboard
        self._clipboard_disabled = False
        if clipboard is None:
            self.clipboard, self._clipboard_disabled = clipboard_settings_from_env(
                transport
            )
        self._last_mappers: dict[int, CoordinateMapper] = {}
        self._last_ui_tree = None
        self._last_ui_scope = {}

    def _exec(self, action, fn, guard_display_id=0, **detail):
        self.guard.before_action(guard_display_id)
        if self.guard.is_dry_run:
            return ActionResult(True, action, {"dry_run": True, **detail})
        fn()
        try:
            self.guard.after_action(guard_display_id)
        except Exception as exc:
            try:
                exc.after_dispatch = True
            except Exception:
                pass
            raise
        return ActionResult(True, action, detail)

    def info(self, refresh=False, timeout=30.0):
        if refresh or self._device_info is None:
            self._device_info = get_device_info(self.transport, timeout=timeout)
            self._displays_cache = list(self._device_info.displays)
        return self._device_info

    def displays(self, refresh=False, timeout=30.0):
        if refresh or self._displays_cache is None:
            self._displays_cache = list_displays(self.transport, timeout=timeout)
        return self._displays_cache

    def windows(self, include_hidden=False, timeout=30.0):
        return list_windows(self.transport, include_hidden=include_hidden, timeout=timeout)

    def focused_window(self):
        for window in self.windows():
            if window.focused:
                return window
        return None

    def cursor(self):
        return get_cursor_info(self.transport)

    def screenshot(
        self,
        display_id=0,
        max_width=1280,
        max_height=None,
        save_path=None,
        update_mapper=True,
        timeout=30.0,
    ):
        displays = self.displays(timeout=timeout)
        physical = None
        for display in displays:
            if display.display_id == display_id:
                physical = (display.width, display.height)
                break
        shot = capture_screenshot(
            self.transport,
            display_id=display_id,
            physical_size=physical,
            max_width=max_width,
            max_height=max_height,
            save_path=save_path,
            timeout=timeout,
        )
        if update_mapper:
            self._last_mappers[display_id] = shot.mapper
        return shot

    def ui_tree(
        self,
        display_id=0,
        bundle_name=None,
        window_id=None,
        merge_windows=True,
        max_elements=200,
        save_raw_path=None,
        update_refs=True,
        timeout=30.0,
        deadline=None,
    ):
        if max_elements is not None:
            if (
                isinstance(max_elements, bool)
                or not isinstance(max_elements, int)
                or max_elements < 0
            ):
                raise ValidationError(
                    "max_elements must be a non-negative integer (0 for unlimited)"
                )
            if max_elements == 0:
                max_elements = None
        tree = dump_ui_tree(
            self.transport,
            display_id=display_id,
            bundle_name=bundle_name,
            window_id=window_id,
            merge_windows=merge_windows,
            max_elements=max_elements,
            save_raw_path=save_raw_path,
            timeout=timeout,
            deadline=deadline,
        )
        if update_refs:
            self._last_ui_tree = tree
            self._last_ui_scope = {
                "bundle_name": bundle_name,
                "window_id": window_id,
                "merge_windows": merge_windows,
            }
        return tree

    def locator(
        self,
        *,
        text=None,
        resource_id=None,
        element_type=None,
        description=None,
        hint=None,
        clickable=None,
        scrollable=None,
        exact=None,
        display_id=0,
        bundle_name=None,
        window_id=None,
        merge_windows=None,
    ) -> Locator:
        """Build a lazy, immutable semantic Locator without issuing any I/O."""
        spec = LocatorSpec.create(
            text=text,
            resource_id=resource_id,
            element_type=element_type,
            description=description,
            hint=hint,
            clickable=clickable,
            scrollable=scrollable,
            exact=exact,
            display_id=display_id,
            bundle_name=bundle_name,
            window_id=window_id,
            merge_windows=merge_windows,
        )
        return Locator(self, spec)

    def observe(
        self,
        *,
        display_id: int = 0,
        bundle_name: Optional[str] = None,
        window_id: Optional[int] = None,
        merge_windows: Optional[bool] = None,
        max_elements: int = 150,
        include_screenshot: bool = False,
        max_width: int = 1280,
        timeout_s: float = 15.0,
    ):
        """Capture same-display windows, UI tree, and optional screenshot consistently."""
        from harmony_use.semantic.observe import device_observe

        return device_observe(
            self,
            display_id=display_id,
            bundle_name=bundle_name,
            window_id=window_id,
            merge_windows=merge_windows,
            max_elements=max_elements,
            include_screenshot=include_screenshot,
            max_width=max_width,
            timeout_s=timeout_s,
        )

    def _resolve_coords(self, x, y, display_id=0, coord_space="physical"):
        if coord_space == "physical":
            return int(x), int(y)
        if coord_space in {"screenshot", "logical"}:
            mapper = self._last_mappers.get(display_id)
            if mapper:
                return mapper.to_physical(int(x), int(y))
            return int(x), int(y)
        if coord_space == "normalized":
            displays = self.displays()
            display = next(
                (item for item in displays if item.display_id == display_id),
                displays[0] if displays else None,
            )
            if not display:
                raise ValidationError(
                    "cannot resolve normalized coordinates without display info"
                )
            return (
                int(round(float(x) * display.width / 1000.0)),
                int(round(float(y) * display.height / 1000.0)),
            )
        raise ValidationError(f"unknown coordinate space: {coord_space}")

    def _primary_input_is_mouse(self):
        try:
            return self.info().device_type == DeviceType.PC
        except Exception:
            return True

    def click(
        self,
        x,
        y,
        button="left",
        clicks=1,
        display_id=0,
        coord_space="physical",
    ):
        button = _normalize_button(button)
        if (
            isinstance(clicks, bool)
            or not isinstance(clicks, int)
            or clicks not in (1, 2, 3)
        ):
            raise ValidationError("clicks must be integer 1, 2, or 3")
        x, y = self._resolve_coords(x, y, display_id, coord_space)

        if self._primary_input_is_mouse():
            if clicks == 1:
                fn = lambda: input_actions.click(
                    self.transport, x, y, button, display_id
                )
            elif clicks == 2:
                fn = lambda: input_actions.double_click(
                    self.transport, x, y, button, display_id
                )
            else:
                fn = lambda: input_actions.triple_click(
                    self.transport, x, y, button, display_id
                )
        else:
            if button != 0:
                raise ValidationError(
                    "non-primary mouse buttons are unavailable on touch devices"
                )
            if clicks == 1:
                fn = lambda: input_actions.tap(self.transport, x, y, display_id)
            elif clicks == 2:
                fn = lambda: input_actions.double_tap(self.transport, x, y, display_id)
            else:
                raise ValidationError("triple click is unavailable on touch devices")
        return self._exec(
            "click",
            fn,
            display_id,
            x=x,
            y=y,
            button=button,
            clicks=clicks,
            display_id=display_id,
        )

    def right_click(self, x, y, display_id=0, coord_space="physical"):
        return self.click(
            x, y, button="right", display_id=display_id, coord_space=coord_space
        )

    def middle_click(self, x, y, display_id=0, coord_space="physical"):
        return self.click(
            x, y, button="middle", display_id=display_id, coord_space=coord_space
        )

    def double_click(self, x, y, button=0, display_id=0, coord_space="physical"):
        return self.click(
            x,
            y,
            button=button,
            clicks=2,
            display_id=display_id,
            coord_space=coord_space,
        )

    def triple_click(self, x, y, button=0, display_id=0, coord_space="physical"):
        return self.click(
            x,
            y,
            button=button,
            clicks=3,
            display_id=display_id,
            coord_space=coord_space,
        )

    def hover(self, x, y, display_id=0, coord_space="physical"):
        x, y = self._resolve_coords(x, y, display_id, coord_space)
        return self._exec(
            "hover",
            lambda: input_actions.hover(self.transport, x, y, display_id),
            display_id,
            x=x,
            y=y,
        )

    def mouse_down(self, x, y, button=0, display_id=0, coord_space="physical"):
        x, y = self._resolve_coords(x, y, display_id, coord_space)
        button = _normalize_button(button)
        return self._exec(
            "mouse_down",
            lambda: input_actions.mouse_down(self.transport, x, y, button, display_id),
            display_id,
            x=x,
            y=y,
        )

    def mouse_up(self, x, y, button=0, display_id=0, coord_space="physical"):
        x, y = self._resolve_coords(x, y, display_id, coord_space)
        button = _normalize_button(button)
        return self._exec(
            "mouse_up",
            lambda: input_actions.mouse_up(self.transport, x, y, button, display_id),
            display_id,
            x=x,
            y=y,
        )

    def drag(
        self,
        x1,
        y1,
        x2,
        y2,
        duration_ms=500,
        display_id=0,
        coord_space="physical",
    ):
        x1, y1 = self._resolve_coords(x1, y1, display_id, coord_space)
        x2, y2 = self._resolve_coords(x2, y2, display_id, coord_space)
        if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms < 0:
            raise ValidationError("duration_ms must be a non-negative integer")
        if self._primary_input_is_mouse():
            fn = lambda: input_actions.drag(
                self.transport, x1, y1, x2, y2, duration_ms, display_id
            )
        else:
            distance = math.hypot(x2 - x1, y2 - y1)
            velocity = max(200, min(40000, int(round(distance * 1000.0 / max(1, duration_ms)))))
            fn = lambda: input_actions.touch_drag(
                self.transport, x1, y1, x2, y2, velocity, display_id
            )
        return self._exec(
            "drag",
            fn,
            display_id,
            x1=x1,
            y1=y1,
            x2=x2,
            y2=y2,
            duration_ms=duration_ms,
        )

    def scroll(
        self,
        x,
        y,
        direction="down",
        amount=3,
        display_id=0,
        coord_space="physical",
        method="auto",
    ):
        if method not in ("auto", "swipe"):
            raise ValidationError("scroll method must be auto or swipe")
        x, y = self._resolve_coords(x, y, display_id, coord_space)
        wheel = (
            method == "auto"
            and direction in ("up", "down")
            and self._primary_input_is_mouse()
        )
        if wheel:
            fn = lambda: input_actions.scroll(
                self.transport, x, y, direction, amount, display_id
            )
        else:
            fn = lambda: input_actions.touch_scroll(
                self.transport, x, y, direction, amount, display_id
            )
        return self._exec(
            "scroll",
            fn,
            display_id,
            x=x,
            y=y,
            direction=direction,
            amount=amount,
            method="wheel" if wheel else "swipe",
        )

    def tap(self, x, y, display_id=0, coord_space="physical"):
        x, y = self._resolve_coords(x, y, display_id, coord_space)
        return self._exec(
            "tap",
            lambda: input_actions.tap(self.transport, x, y, display_id),
            display_id,
            x=x,
            y=y,
        )

    def long_press(self, x, y, display_id=0, coord_space="physical"):
        x, y = self._resolve_coords(x, y, display_id, coord_space)
        return self._exec(
            "long_press",
            lambda: input_actions.long_press(self.transport, x, y, display_id),
            display_id,
            x=x,
            y=y,
        )

    def swipe(
        self,
        x1,
        y1,
        x2,
        y2,
        velocity=600,
        display_id=0,
        coord_space="physical",
    ):
        x1, y1 = self._resolve_coords(x1, y1, display_id, coord_space)
        x2, y2 = self._resolve_coords(x2, y2, display_id, coord_space)
        return self._exec(
            "swipe",
            lambda: input_actions.swipe(
                self.transport, x1, y1, x2, y2, velocity, display_id
            ),
            display_id,
            x1=x1,
            y1=y1,
            x2=x2,
            y2=y2,
        )

    def press_key(self, keys, display_id=0, hold_ms=50, use_uitest=False):
        codes = parse_key_combo(keys)
        self.guard.check_keys(codes)
        phone_single_key = (not self._primary_input_is_mouse()) and len(codes) == 1
        return self._exec(
            "press_key",
            lambda: input_actions.press_keys(
                self.transport,
                codes,
                display_id,
                hold_ms,
                use_uitest or phone_single_key,
            ),
            display_id,
            keys=codes,
        )

    def type_text(
        self,
        text,
        x=None,
        y=None,
        display_id=0,
        coord_space="physical",
        submit=False,
        mode="auto",
    ):
        if not isinstance(text, str):
            raise ValidationError("text must be a string")
        if mode not in {"auto", "uitest", "paste", "paste_restore"}:
            raise ValidationError("mode must be auto, uitest, paste, or paste_restore")
        if (x is None) != (y is None):
            raise ValidationError("x and y must be provided together")
        click_at = None
        if x is not None and y is not None:
            click_at = self._resolve_coords(x, y, display_id, coord_space)
            x, y = click_at
        # Hardware-verified (docs/device-quirks.md): uitest inputText mangles
        # ASCII letters when a Chinese IME is active, so whenever a clipboard
        # helper is configured, auto mode prefers paste for any non-empty text.
        use_paste = mode in {"paste", "paste_restore"} or (
            mode == "auto" and self.clipboard is not None and bool(text)
        )
        if use_paste and self.clipboard is None and self._clipboard_disabled:
            raise HarmonyUseError("paste mode disabled by HARMONY_CLIPBOARD_HELPER=off")

        if mode == "paste_restore":
            if not text or display_id != 0:
                raise ValidationError("paste_restore needs nonempty text on display 0")
            # The workflow has several focus-sensitive inputs, each guarded
            # separately. Dry runs must also skip helper discovery and launch.
            detail = dict(length=len(text), submit=submit, mode=mode)
            self.guard.before_action(display_id)
            if self.guard.is_dry_run:
                detail["dry_run"] = True
            else:
                detail.update(paste_restore(self, text, click_at, submit))
            return ActionResult(
                not detail.get("requires_user_action", False), "type_text", detail
            )

        def action():
            if use_paste:
                # Keep discovery inside the guard and local to this paste.
                # Caching it on self.clipboard would opt later auto calls into paste.
                backend = self.clipboard
                if backend is None:
                    backend = discover_clipboard(self.transport)
                written = backend.set_text(text)
                if click_at is not None:
                    if self._primary_input_is_mouse():
                        input_actions.click(
                            self.transport, click_at[0], click_at[1], 0, display_id
                        )
                    else:
                        input_actions.tap(
                            self.transport, click_at[0], click_at[1], display_id
                        )
                    if (
                        isinstance(written, ClipboardInfo)
                        and self.clipboard_info() != written
                    ):
                        raise HarmonyUseError("clipboard changed before paste")
                result = input_actions.press_keys(
                    self.transport, ["ctrl", "v"], display_id
                )
            else:
                result = input_actions.type_text(self.transport, text, x, y, display_id)
            if submit:
                if self._submit_settle_s > 0:
                    time.sleep(self._submit_settle_s)
                result = input_actions.press_keys(self.transport, ["enter"], display_id)
            return result

        detail = {"length": len(text), "submit": submit, "mode": mode}
        if submit:
            detail["submit_dispatched"] = not self.guard.is_dry_run
            detail["submit_verified"] = False
        return self._exec("type_text", action, display_id, **detail)

    def hold_key(self, keys, duration_ms=500, display_id=0):
        codes = parse_key_combo(keys)
        self.guard.check_keys(codes)
        return self._exec(
            "hold_key",
            lambda: input_actions.hold_key(
                self.transport, codes, duration_ms, display_id
            ),
            display_id,
            keys=codes,
            duration_ms=duration_ms,
        )

    def click_element(self, ref=None, text=None, exact=False, display_id=None):
        """Re-locate the target just before clicking, preserving the observed ref map."""
        if (ref is None) == (text is None):
            raise ValidationError("click_element requires exactly one of ref or text")
        if text is not None and (not isinstance(text, str) or not text.strip()):
            raise ValidationError("text must be a non-empty string")
        if isinstance(ref, str) and ref.isdecimal():
            ref = int(ref)
        if ref is not None and (type(ref) is not int or ref <= 0):
            raise ValidationError("ref must be a positive integer")

        source = self._last_ui_tree
        if display_id is None:
            display_id = source.display_id if source else 0
        if source is not None and source.display_id != display_id:
            if ref is not None:
                raise ElementNotFoundError(
                    f"ref belongs to display {source.display_id}. Refresh the target UI tree."
                )
            source = None

        # Read all compact elements so the observation limit cannot hide a
        # duplicate or a control that moved past the previous cutoff. Never
        # rebind the caller's refs to the new order, even on a failed lookup.
        scope = self._last_ui_scope if source else {}
        tree = self.ui_tree(
            display_id=display_id,
            max_elements=None,
            update_refs=source is None and ref is not None,
            **scope,
        )
        element = resolve_element(tree, source=source, ref=ref, text=text, exact=exact)
        if (
            scope.get("window_id") is not None
            and element.window_id != scope["window_id"]
        ) or (scope.get("bundle_name") and element.bundle_name != scope["bundle_name"]):
            raise ElementNotFoundError("element outside the requested window or bundle")
        x, y = element.bounds.center
        # dumpLayout -w can return a complete tree behind a different app.
        # Floating controls may have no WMS row, so only reject known conflicts.
        if element.window_id and self._primary_input_is_mouse():
            windows = self.windows()
            target = next(
                (
                    w
                    for w in windows
                    if w.display_id == display_id and w.window_id == element.window_id
                ),
                None,
            )
            if target and (blocker := occluding_window(windows, target, x, y)):
                raise ElementNotFoundError(
                    f"element in window {target.window_id} is occluded by window "
                    f"{blocker.window_id}. Expose the target and refresh the UI tree."
                )
        return self.click(x, y, display_id=display_id, coord_space="physical")

    def list_apps(self, keyword=None):
        return app_actions.list_apps(self.transport, keyword)

    def launch_app(self, bundle_name, ability_name=None):
        return self._exec(
            "launch_app",
            lambda: app_actions.launch_app(self.transport, bundle_name, ability_name),
            0,
            bundle=bundle_name,
            ability=ability_name,
        )

    def stop_app(self, bundle_name):
        return self._exec(
            "stop_app",
            lambda: app_actions.stop_app(self.transport, bundle_name),
            0,
            bundle=bundle_name,
        )

    def focus_window(self, window_id_or_name, *, activate: bool = False):
        windows = self.windows()
        try:
            match = self._find_window(window_id_or_name, windows=windows)
        except ElementNotFoundError:
            if not activate:
                raise
            all_windows = self.windows(include_hidden=True)
            match = self._find_window(
                window_id_or_name, windows=all_windows, include_hidden=True
            )
        if match.focused:
            if any(
                w.focused
                and w.visible
                and w.display_id == match.display_id
                and w.window_id != match.window_id
                for w in windows
            ):
                raise WindowFocusError(f"ambiguous focus on display {match.display_id}")
            return ActionResult(
                True,
                "focus_window",
                {
                    "window_id": match.window_id,
                    "already_focused": True,
                    "verified": True,
                },
            )
        rect = match.rect
        x = rect.x + rect.width // 2
        y = rect.y + min(20, rect.height // 10)
        valid_point = rect.is_valid and x >= 0 and y >= 0
        blocker = occluding_window(windows, match, x, y) if (match.visible and valid_point) else None
        if blocker or not match.visible or not valid_point:
            if activate:
                target_bundle = resolve_window_bundle(self.transport, match.pid)
                if not target_bundle:
                    raise WindowFocusError(
                        f"cannot activate occluded window {match.window_id} ({match.name}): "
                        f"could not resolve bundle name for pid {match.pid}; "
                        "launch the app bundle explicitly"
                    )
                self.launch_app(target_bundle)
                if self.guard.is_dry_run:
                    return ActionResult(
                        True,
                        "focus_window",
                        {
                            "window_id": match.window_id,
                            "window": match.name,
                            "bundle": target_bundle,
                            "activated": True,
                            "dry_run": True,
                            "verified": False,
                        },
                    )
                deadline = time.monotonic() + 2.0
                while True:
                    focused = [
                        w
                        for w in self.windows()
                        if w.display_id == match.display_id and w.visible and w.focused
                    ]
                    if len(focused) == 1 and (
                        focused[0].window_id == match.window_id
                        or focused[0].pid == match.pid
                    ):
                        return ActionResult(
                            True,
                            "focus_window",
                            {
                                "window_id": focused[0].window_id,
                                "window": focused[0].name,
                                "bundle": target_bundle,
                                "activated": True,
                                "verified": True,
                            },
                        )
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        ids = [w.window_id for w in focused]
                        raise WindowFocusError(
                            f"launched {target_bundle} to activate window {match.window_id} "
                            f"({match.name}) on display {match.display_id}, but could not "
                            f"verify focus. Focused window IDs: {ids}."
                        )
                    time.sleep(min(0.1, remaining))
            if blocker:
                target_bundle = resolve_window_bundle(self.transport, match.pid)
                hint = (
                    f" Expose the target window first, or run "
                    f"'harmony-use focus {match.name} --activate'"
                )
                if target_bundle:
                    hint += f" / 'harmony-use launch {target_bundle}'"
                hint += "."
                raise WindowFocusError(
                    f"focus point for window {match.window_id} ({match.name}) is occluded by "
                    f"window {blocker.window_id} ({blocker.name}) on display {match.display_id}."
                    + hint
                )
            raise WindowFocusError(f"invalid focus point for window {match.window_id}")
        result = self.click(x, y, display_id=match.display_id, coord_space="physical")
        result.action = "focus_window"
        result.detail.update(
            window_id=match.window_id, window=match.name, verified=False
        )
        if self.guard.is_dry_run:
            return result

        # Window activation is asynchronous. Poll WMS without replaying the click.
        deadline = time.monotonic() + 1.0
        while True:
            focused = [
                w
                for w in self.windows()
                if w.display_id == match.display_id and w.visible and w.focused
            ]
            if (
                len(focused) == 1
                and focused[0].window_id == match.window_id
                and focused[0].pid == match.pid
            ):
                result.detail["verified"] = True
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                ids = [w.window_id for w in focused]
                raise WindowFocusError(
                    f"could not verify focus for window {match.window_id} on display "
                    f"{match.display_id} after one click. Focused window IDs: {ids}. "
                    "Check the visible windows before continuing."
                )
            time.sleep(min(0.1, remaining))

    def _find_window(self, window_id_or_name, *, windows=None, include_hidden: bool = False):
        if windows is None:
            windows = self.windows(include_hidden=include_hidden)
        if not include_hidden:
            windows = [window for window in windows if window.visible]
        for window in windows:
            if (
                str(window.window_id) == str(window_id_or_name)
                or window.name == window_id_or_name
            ):
                return window
        needle = str(window_id_or_name).lower()
        matches = [window for window in windows if needle in window.name.lower()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ElementNotFoundError(
                f"ambiguous window match {window_id_or_name!r}: "
                + ", ".join(window.name for window in matches)
            )
        raise ElementNotFoundError(f"window not found: {window_id_or_name}")

    def annotated_screenshot(
        self,
        display_id=0,
        max_width=1280,
        max_elements=80,
        only_interactive=False,
        bundle_name=None,
        window_id=None,
        save_path=None,
    ):
        shot = self.screenshot(display_id=display_id, max_width=max_width)
        tree = self.ui_tree(
            display_id=display_id,
            bundle_name=bundle_name,
            window_id=window_id,
            max_elements=(
                max(200, max_elements * 3) if only_interactive else max_elements
            ),
        )
        annotated = annotate_screenshot(
            shot, tree, max_elements=max_elements, only_interactive=only_interactive
        )
        self._last_mappers[display_id] = annotated.screenshot.mapper
        if save_path:
            annotated.screenshot.save(save_path)
        return annotated

    def zoom_screenshot(
        self,
        x,
        y,
        width,
        height,
        display_id=0,
        coord_space="screenshot",
        max_width=1280,
        save_path=None,
    ):
        if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
            raise ValidationError("width must be a positive integer")
        if isinstance(height, bool) or not isinstance(height, int) or height <= 0:
            raise ValidationError("height must be a positive integer")
        if coord_space == "screenshot":
            mapper = self._last_mappers.get(display_id)
            if mapper is None:
                self.screenshot(display_id=display_id)
                mapper = self._last_mappers[display_id]
            x1, y1 = mapper.to_physical(x, y)
            x2 = min(
                mapper.offset_x + mapper.physical_width,
                mapper.offset_x + int(round((int(x) + int(width)) * mapper.scale_x)),
            )
            y2 = min(
                mapper.offset_y + mapper.physical_height,
                mapper.offset_y + int(round((int(y) + int(height)) * mapper.scale_y)),
            )
        elif coord_space == "physical":
            x1, y1, x2, y2 = int(x), int(y), int(x) + width, int(y) + height
        else:
            raise ValidationError("coord_space must be screenshot or physical")
        native = self.screenshot(
            display_id=display_id, max_width=None, update_mapper=False
        )
        cropped = crop_screenshot(
            native,
            x1,
            y1,
            x2 - x1,
            y2 - y1,
            coord_space="physical",
            max_width=max_width,
        )
        self._last_mappers[display_id] = cropped.mapper
        if save_path:
            cropped.save(save_path)
        return cropped

    def window_screenshot(self, window_id_or_name, max_width=1280, save_path=None):
        window = self._find_window(window_id_or_name)
        return self.zoom_screenshot(
            window.rect.x,
            window.rect.y,
            window.rect.width,
            window.rect.height,
            display_id=window.display_id,
            coord_space="physical",
            max_width=max_width,
            save_path=save_path,
        )

    def wait_for_change(
        self,
        timeout_s=10.0,
        interval_s=0.5,
        threshold=0.01,
        display_id=0,
        max_width=640,
    ):
        timeout_s = float(timeout_s)
        interval_s = float(interval_s)
        threshold = float(threshold)
        if not (math.isfinite(timeout_s) and 0 < timeout_s <= 60):
            raise ValidationError("timeout_s must be greater than 0 and at most 60")
        if not (math.isfinite(interval_s) and interval_s > 0):
            raise ValidationError("interval_s must be positive")
        if not (math.isfinite(threshold) and 0 < threshold <= 1.0):
            raise ValidationError("threshold must be greater than 0 and at most 1")
        started = time.monotonic()
        baseline = self.screenshot(
            display_id=display_id, max_width=max_width, update_mapper=False
        )
        polls = 1
        diff = 0.0
        latest = baseline
        while True:
            elapsed = time.monotonic() - started
            if elapsed >= timeout_s:
                return ChangeResult(False, diff, elapsed, polls, latest)
            time.sleep(interval_s)
            latest = self.screenshot(
                display_id=display_id, max_width=max_width, update_mapper=False
            )
            polls += 1
            diff = compute_image_diff(baseline.data, latest.data)
            if diff >= threshold:
                return ChangeResult(
                    True, diff, time.monotonic() - started, polls, latest
                )

    def clipboard_info(self, timeout=30.0):
        return get_clipboard_info(self.transport, timeout=timeout)

    def resume_hitl(self, display_id=0):
        self.guard.resume(display_id)
        return ActionResult(True, "resume_hitl", {"display_id": display_id})

    def connect_wireless(self, addr: str):
        self.guard.check_device_admin("connect_wireless")
        if self.guard.is_dry_run:
            mgmt_actions.connect_wireless_argv(addr)
            return ActionResult(True, "connect_wireless", {"dry_run": True, "addr": addr})
        res = mgmt_actions.connect_wireless(self.transport, addr, guard=self.guard)
        detail = {"addr": addr}
        if res and getattr(res, "stdout", "").strip():
            detail["output"] = res.stdout.strip()
        return ActionResult(True, "connect_wireless", detail)

    def disconnect_wireless(self, addr: str):
        self.guard.check_device_admin("disconnect_wireless")
        if self.guard.is_dry_run:
            mgmt_actions.disconnect_wireless_argv(addr)
            return ActionResult(True, "disconnect_wireless", {"dry_run": True, "addr": addr})
        res = mgmt_actions.disconnect_wireless(self.transport, addr, guard=self.guard)
        detail = {"addr": addr}
        if res and getattr(res, "stdout", "").strip():
            detail["output"] = res.stdout.strip()
        return ActionResult(True, "disconnect_wireless", detail)

    def install_app(self, path: str, replace: bool = True):
        self.guard.check_device_admin("install_app")
        return self._exec(
            "install_app",
            lambda: app_actions.install_app(
                self.transport, path, replace, guard=self.guard
            ),
            path=path,
            replace=replace,
        )

    def uninstall_app(self, bundle: str):
        self.guard.check_device_admin("uninstall_app")
        return self._exec(
            "uninstall_app",
            lambda: app_actions.uninstall_app(self.transport, bundle, guard=self.guard),
            bundle=bundle,
        )

    def top_app(self) -> str:
        return app_actions.top_app(self.transport)

    def app_info(self, bundle: str) -> str:
        return app_actions.app_info(self.transport, bundle)

    def push_file(self, local_path: str, remote_path: str):
        self.guard.check_device_admin("push_file")
        return self._exec(
            "push_file",
            lambda: mgmt_actions.push_file(
                self.transport, local_path, remote_path, guard=self.guard
            ),
            local=local_path,
            remote=remote_path,
        )

    def pull_file(self, remote_path: str, local_path: str):
        self.guard.check_device_admin("pull_file")
        return self._exec(
            "pull_file",
            lambda: mgmt_actions.pull_file(
                self.transport, remote_path, local_path, guard=self.guard
            ),
            remote=remote_path,
            local=local_path,
        )

    def list_port_forwards(self) -> list[str]:
        return mgmt_actions.list_port_forwards(self.transport)

    def forward_port(self, local: str, remote: str, reverse: bool = False):
        self.guard.check_device_admin("forward_port")
        return self._exec(
            "forward_port",
            lambda: mgmt_actions.forward_port(
                self.transport, local, remote, reverse, guard=self.guard
            ),
            local=local,
            remote=remote,
            reverse=reverse,
        )

    def remove_port_forward(self, local: str, remote: str):
        self.guard.check_device_admin("remove_port_forward")
        return self._exec(
            "remove_port_forward",
            lambda: mgmt_actions.remove_port_forward(
                self.transport, local, remote, guard=self.guard
            ),
            local=local,
            remote=remote,
        )

    def system_status(self) -> str:
        return mgmt_actions.system_status(self.transport)

    def hilog(
        self,
        lines: int = 200,
        level: str | None = None,
        tag: str | None = None,
        domain: str | None = None,
        regex: str | None = None,
    ) -> str:
        return mgmt_actions.get_hilog(self.transport, lines, level, tag, domain, regex)

    def wait(self, seconds, max_seconds=30.0):
        try:
            value = float(seconds)
            maximum = float(max_seconds)
        except (TypeError, ValueError) as exc:
            raise ValidationError("seconds must be numeric") from exc
        if not (math.isfinite(value) and math.isfinite(maximum)) or value < 0 or value > maximum:
            raise ValidationError(f"seconds must be between 0 and {maximum}")
        time.sleep(value)
        return ActionResult(True, "wait", {"seconds": seconds})

    def selftest(self):
        started = time.time()
        checks = []

        def add_result(name, ok_val, started_check, detail="ok", error=None, soft=False):
            entry = {
                "name": name,
                "ok": bool(ok_val) or bool(soft),
                "soft": soft,
                "elapsed_ms": round((time.time() - started_check) * 1000, 2),
            }
            if ok_val:
                entry["detail"] = (
                    detail if isinstance(detail, (str, int, bool, type(None))) else "ok"
                )
            else:
                entry["error"] = str(error)
            checks.append(entry)

        def run(name, fn, soft=False):
            started_check = time.time()
            try:
                value = fn()
                add_result(name, True, started_check, detail=value, soft=soft)
                return value
            except Exception as exc:
                add_result(name, False, started_check, error=exc, soft=soft)
                return None

        def targetcheck():
            if not self.transport.list_targets():
                raise RuntimeError("no hdc targets")
            return "ok"

        run("list_targets", targetcheck)

        batch_started = time.time()
        batch_cmds = [
            device_props_script(),
            "hidumper -s DisplayManagerService -a -a",
            "hidumper -s WindowManagerService -a -a",
            "bm dump -a",
            "hidumper -s MultimodalInput -a -c",
            "hidumper -s MultimodalInput -a -L",
        ]
        batch_results = None
        batch_error = None
        try:
            batch_results = shell_batch_readonly(self.transport, batch_cmds)
        except Exception as exc:
            batch_error = exc

        def infocheck():
            if batch_error is not None:
                raise batch_error
            props = parse_device_props(batch_results[0].stdout)
            displays = parse_dms_displays(batch_results[1].stdout)
            if not displays:
                displays = parse_mmi_displays(batch_results[4].stdout)
            device_info = DeviceInfo(
                target=self.transport.target,
                device_type=device_type_from_props(props),
                model=props.get("const.product.model", "unknown"),
                api_version=props.get("const.ohos.apiversion", ""),
                os_name=props.get("const.ohos.fullname", "OpenHarmony"),
                displays=displays,
            )
            self._device_info = device_info
            self._displays_cache = list(displays)
            if not device_info.api_version and device_info.model in ("", "unknown"):
                raise RuntimeError("device parameters unavailable")
            return device_info

        info = run("info", infocheck)

        def displaycheck():
            if not self.displays():
                raise RuntimeError("no displays")
            return "ok"

        run("displays", displaycheck)

        def windowcheck():
            if batch_error is not None:
                raise batch_error
            windows = [w for w in parse_windows(batch_results[2].stdout) if w.visible]
            if not windows:
                raise RuntimeError("no windows")
            return "ok"

        run("windows", windowcheck)

        def appcheck():
            if batch_error is not None:
                raise batch_error
            res = batch_results[3]
            if res.returncode != 0 or has_hdc_fail(res):
                raise CommandExecutionError(
                    f"bm dump failed ({res.returncode})",
                    "bm dump -a",
                    res.returncode,
                    res.stdout,
                    res.stderr,
                )
            apps = app_actions.parse_app_bundles(res.stdout)
            if not apps:
                raise RuntimeError("bm returned no application bundles")
            return len(apps)

        run("apps", appcheck)

        def cursorcheck():
            if batch_error is not None:
                raise batch_error
            return parse_cursor_info(batch_results[4].stdout)

        run("cursor", cursorcheck, soft=True)

        def inputtimecheck():
            if batch_error is not None:
                raise batch_error
            res = batch_results[5]
            if res.returncode != 0 or has_hdc_fail(res):
                raise CommandExecutionError(
                    f"hidumper -s MultimodalInput -a -L failed ({res.returncode})",
                    "hidumper -s MultimodalInput -a -L",
                    res.returncode,
                    res.stdout,
                    res.stderr,
                )
            times = parse_last_input_times(res.stdout)
            if 0 not in times:
                raise RuntimeError("no lastInputTime reported for display 0")
            return times[0] >= 0

        run("last_input_time", inputtimecheck)

        def shotcheck():
            shot = self.screenshot(max_width=1280)
            if not shot.data or not shot.data.startswith(b"\xff\xd8"):
                raise RuntimeError("invalid JPEG screenshot")
            return len(shot.data)

        run("screenshot", shotcheck)

        def treecheck():
            tree = self.ui_tree(update_refs=False)
            if not isinstance(tree.elements, list):
                raise RuntimeError("invalid UI tree")
            return len(tree.elements)

        run("ui_tree", treecheck)
        ok = all(check.get("ok") for check in checks)
        out = {
            "ok": ok,
            "target": self.transport.target,
            "transport": getattr(self.transport, "transport_kind", "unknown"),
            "device_type": info.device_type.value if info else None,
            "checks": checks,
            "elapsed_ms": round((time.time() - started) * 1000, 2),
        }
        fallback_reason = getattr(self.transport, "fallback_reason", None)
        if fallback_reason:
            out["fallback_reason"] = fallback_reason
        return out


def connect(
    target=None,
    hdc_path=None,
    safety=None,
    transport=None,
    server_host=None,
    server_port=None,
):
    """Connect to a HarmonyOS target through hdc."""
    return HarmonyDevice(
        create_transport(
            target=target,
            hdc_path=hdc_path,
            transport=transport,
            server_host=server_host,
            server_port=server_port,
        ),
        safety=safety,
    )
