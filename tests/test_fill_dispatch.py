"""Exercise the complete fill path with synthetic Helper panels, focus and receipts."""

import os
import unittest
from unittest.mock import patch

from harmony_use import HarmonyDevice, Rect, SafetyConfig, WindowInfo
from harmony_use.clipboard import HelperAbilityClipboard, preserve
from harmony_use.clipboard.base import DEFAULT_BUNDLE
from harmony_use.errors import CommandExecutionError, SemanticError
from harmony_use.transport import CommandResult
from tests.mock_transport import MockTransport
from tests.test_locator_fill import FakeClock, _layout, _ti
from tests.test_preserve import panel, record


class FillDispatchTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.transport = MockTransport()
        self.shell = self.transport.shell
        with patch.dict(os.environ, HARMONY_CLIPBOARD_HELPER=""):
            self.device = HarmonyDevice(self.transport, safety=SafetyConfig(hitl_guard=True))
        self.loc = self.device.locator(resource_id="main", bundle_name="test.app")
        self.foreground = 72
        self.state = None
        self.token = None
        self.before = record("editor", "before")
        self.temporary = record(DEFAULT_BUNDLE, "temporary")
        self.receipt = self.before
        self.focus_moved = False
        self.keys = []
        self.clicks = []
        self.guards = []
        self.final_query = False
        self.fault = None

    def windows(self, **kwargs):
        wid = self.foreground
        return [
            WindowInfo(
                "test", 0, 100 + wid, wid, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True
            )
        ]

    def layout(self, *args, **kwargs):
        return _layout(
            _ti(
                resource_id="main",
                focused="false" if self.focus_moved else "true",
                text="new" if self.keys and not self.focus_moved else "",
            ),
            _ti(
                resource_id="other",
                focused="true" if self.focus_moved else "false",
                accessibility_id="12",
                hashcode="72:12",
                hierarchy="0/0/2",
                bounds="[100,400][500,460]",
            ),
        )

    def command(self, argv, **kwargs):
        if argv[:2] == ["aa", "start"]:
            self.token = argv[argv.index("request") + 1]
            if "PreserveAbility" in argv:
                self.foreground = 2
                if "text_b64" in argv:
                    self.state = "ready"
            else:
                self.receipt = self.temporary
        elif argv[0] == "hilog":
            return CommandResult(0, f"/{DEFAULT_BUNDLE}/HUClipboard: written {self.token}", "")
        elif "PasteboardService" in argv:
            if self.final_query and not self.keys:
                if self.fault == "window":
                    self.foreground = 99
                if self.fault == "read_timeout":
                    raise CommandExecutionError("read timed out", timed_out=True)
            return CommandResult(
                0,
                f"Owner: {self.receipt.owner}\nTimestamp: {self.receipt.timestamp}\n"
                "Mime types: text/plain\nRecord Count: 1\nsource device: local\n",
                "",
            )
        elif "MultimodalInput" in argv and "-L" in argv:
            if self.receipt == self.temporary and self.foreground == 72 and not self.keys:
                # First query arms the guard after minimize/write, second precedes Ctrl+V.
                self.guards.append(kwargs.get("timeout", 30.0))
                if len(self.guards) == 2:
                    self.final_query = True
                    if self.fault == "field":
                        self.focus_moved = True
                    if self.fault == "clipboard":
                        self.receipt = record("outside", "third")
                    if self.fault == "guard_timeout":
                        self.clock.sleep(min(3.0, self.guards[-1]))
                        raise CommandExecutionError("guard timed out", timed_out=True)
        elif argv[0] == "uinput" and "-M" in argv:
            self.clicks.append(self.state)
            if self.state == "ready":
                if self.fault in ("unsupported", "changed", "failed", "denied"):
                    self.state = self.fault
                else:
                    self.state = "staged"
                    self.receipt = self.temporary
            elif self.state == "staged" and not self.keys:
                self.foreground = 72
            elif self.state == "staged":
                self.state = "restored"
                self.receipt = self.before
            elif self.state == "restored":
                self.foreground = 72
        elif argv[0] == "uinput" and "-K" in argv:
            self.keys.append((self.foreground, self.receipt))
        return self.shell(argv, **kwargs)

    def fill(self, fault=None, mode="paste_restore"):
        self.fault = fault
        if mode == "paste":
            self.device.clipboard = HelperAbilityClipboard(
                self.transport, DEFAULT_BUNDLE, settle_s=0
            )
        with (
            patch.object(preserve, "require_helper_ability"),
            patch.object(self.device, "windows", side_effect=self.windows),
            patch.object(
                self.device, "ui_tree", side_effect=lambda **kw: panel(self.state, self.token)
            ),
            patch("harmony_use.perception.a11y.json.load", side_effect=self.layout),
            patch.object(self.transport, "shell", side_effect=self.command),
        ):
            try:
                return self.loc.fill(
                    "new", mode=mode, timeout_s=1, _clock=self.clock, _sleep=self.clock.sleep
                )
            except SemanticError as exc:
                return exc.result

    def check_stopped(self, fault, reason, mode="paste_restore"):
        result = self.fill(fault, mode)
        self.assertTrue(self.final_query, result.to_dict())
        self.assertEqual(self.keys, [])
        self.assertEqual((result.reason, result.dispatch), (reason, "not_sent"))
        if mode == "paste_restore":
            self.assertTrue(result.requires_user_action and result.guidance)
            self.assertEqual(result.clipboard, "manual")
        return result

    def test_preserve_success(self):
        result = self.fill()
        self.assertTrue(result.ok and result.verified, result.to_dict())
        self.assertEqual(result.clipboard, "restored")
        self.assertEqual(self.keys, [(72, self.temporary)])
        self.assertEqual(self.clicks, ["ready", "staged", "staged", "restored"])

    def test_paste_success(self):
        result = self.fill(mode="paste")
        self.assertTrue(result.ok and result.verified, result.to_dict())
        self.assertEqual(self.keys, [(72, self.temporary)])

    def test_window_switch_during_last_receipt_read(self):
        self.check_stopped("window", "focus_lost")

    def test_preserve_field_changed_in_guard(self):
        self.check_stopped("field", "focus_lost")

    def test_paste_field_changed_in_guard(self):
        self.check_stopped("field", "focus_lost", mode="paste")

    def test_preserve_clipboard_changed_in_guard(self):
        self.check_stopped("clipboard", "clipboard_changed")

    def test_paste_clipboard_changed_in_guard(self):
        self.check_stopped("clipboard", "clipboard_changed", mode="paste")

    def test_preserve_read_timeout_before_key(self):
        self.check_stopped("read_timeout", "timeout")

    def test_paste_read_timeout_before_key(self):
        self.check_stopped("read_timeout", "timeout", mode="paste")

    def test_preserve_guard_budget(self):
        r = self.check_stopped("guard_timeout", "timeout")
        self.assertLessEqual(max(self.guards), 1)
        self.assertLessEqual(r.elapsed_ms, 1000)

    def test_paste_guard_budget(self):
        r = self.check_stopped("guard_timeout", "timeout", mode="paste")
        self.assertLessEqual(max(self.guards), 1)
        self.assertLessEqual(r.elapsed_ms, 1000)

    def check_terminal(self, state, reason, clipboard, manual):
        r = self.fill(state)
        self.assertEqual(self.clicks, ["ready"])
        self.assertEqual(self.keys, [])
        self.assertEqual((r.reason, r.clipboard), (reason, clipboard))
        self.assertEqual(r.requires_user_action, manual)
        self.assertEqual(bool(r.guidance), manual)

    def test_unsupported_before_snapshot(self):
        self.check_terminal("unsupported", "replace_unsupported", "unchanged", False)

    def test_denied_before_snapshot(self):
        self.check_terminal("denied", "clipboard_unconfigured", "unchanged", False)

    def test_conflict_during_stage(self):
        self.check_terminal("changed", "clipboard_changed", "unknown", True)

    def test_uncertain_write_during_stage(self):
        self.check_terminal("failed", "clipboard_unknown", "unknown", True)

    def test_legacy_helper_subclass(self):
        writes = []

        class LegacyWriter(HelperAbilityClipboard):
            def set_text(writer, text):
                writes.append(text)
                return self.temporary

        self.device.clipboard = LegacyWriter(self.transport, DEFAULT_BUNDLE)

        def layout(*args, **kwargs):
            n = len([c for c in self.transport.calls if "-K" in c])
            value = "old" if n < 2 else "new" if n == 3 else ""
            return _layout(_ti(resource_id="main", text=value, focused="true"))

        def metadata(*args, **kwargs):
            return self.temporary if writes else self.before

        with (
            patch("harmony_use.perception.a11y.json.load", side_effect=layout),
            patch("harmony_use.semantic.actions.get_clipboard_info", side_effect=metadata),
        ):
            r = self.loc.fill("new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep)
        self.assertTrue(r.ok and r.verified)
        self.assertEqual(writes, ["new"])

    def test_incompatible_writer_rejected_before_clear(self):
        class InvalidWriter:
            def set_text(self, text, required_flag):
                raise AssertionError("incompatible writer called")

        self.device.clipboard = InvalidWriter()
        layout = _layout(_ti(resource_id="main", text="old", focused="true"))
        with patch("tests.mock_transport.LAYOUT", layout), self.assertRaises(SemanticError) as ctx:
            self.loc.fill("new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep)
        result = ctx.exception.result
        self.assertEqual((result.reason, result.dispatch), ("invalid_argument", "not_sent"))
        self.assertFalse(any(c[0] == "uinput" for c in self.transport.calls))

    def test_backend_type_error_does_not_trigger_second_write(self):
        calls = []

        class Writer(HelperAbilityClipboard):
            def set_text(self, text, *, deadline=None):
                calls.append(deadline)
                raise TypeError("failure inside writer")

        self.device.clipboard = Writer(self.transport, DEFAULT_BUNDLE)
        with (
            patch("tests.mock_transport.LAYOUT", self.layout()),
            self.assertRaises(SemanticError) as ctx,
        ):
            self.loc.fill("new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep)
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(calls[0])
        self.assertEqual(ctx.exception.result.clipboard, "unknown")
        self.assertFalse(any(c[0] == "uinput" for c in self.transport.calls))

    def test_guard_budget_is_scoped_to_one_query(self):
        from harmony_use.semantic.results import Deadline

        limits = []

        def query(argv, **kwargs):
            limits.append(kwargs["timeout"])
            if len(limits) == 1:
                raise CommandExecutionError("clock unavailable", timed_out=True)
            return self.shell(argv, **kwargs)

        dl = Deadline(2, clock=self.clock)
        self.clock.sleep(1.5)
        with patch.object(self.transport, "shell", side_effect=query):
            with self.assertRaises(CommandExecutionError):
                self.device.guard.before_action(deadline=dl)
            self.device.guard.resume()
        self.assertEqual(limits, [0.5, 30.0])

    def test_click_and_scroll_stop_on_guard_timeout(self):
        from tests.test_locator_click import _layout as buttons
        from tests.test_locator_click import _node
        from tests.test_locator_scroll import _item, _list_layout

        limits = []

        def query(argv, **kwargs):
            if "MultimodalInput" in argv and "-L" in argv:
                limits.append(kwargs.get("timeout", 30.0))
                raise CommandExecutionError("clock unavailable", timed_out=True)
            return self.shell(argv, **kwargs)

        click = self.device.locator(resource_id="go").click
        scroll = self.device.locator(text="missing").scroll_into_view
        rows = self.device.locator(resource_id="rows")
        for layout, action, options in [
            (buttons(_node(resource_id="go")), click, {}),
            (_list_layout(_item("a", 180, 230)), scroll, {"container": rows}),
        ]:
            with (
                self.subTest(action=action.__name__),
                patch("tests.mock_transport.LAYOUT", layout),
                patch.object(self.transport, "shell", side_effect=query),
                self.assertRaises(SemanticError) as ctx,
            ):
                action(timeout_s=1, _clock=self.clock, _sleep=self.clock.sleep, **options)
            r = ctx.exception.result
            self.assertEqual((r.reason, r.dispatch), ("timeout", "not_sent"))
        self.assertEqual(limits, [1.0, 1.0])
        self.assertFalse(any(c[0] == "uinput" for c in self.transport.calls))
