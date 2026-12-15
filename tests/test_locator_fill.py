"""Unit tests for Locator.fill whole-value echo and preserve_restore."""

import base64
import os
import traceback
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from harmony_use import HarmonyDevice, Rect, WindowInfo
from harmony_use.clipboard.base import ClipboardError, HelperAbilityClipboard
from harmony_use.clipboard.preserve import PreservePendingError
from harmony_use.errors import (
    ActionError,
    BlockedActionError,
    CommandExecutionError,
    HumanInterventionError,
    SemanticError,
    ValidationError,
)
from harmony_use.models import ClipboardInfo, SafetyConfig
from harmony_use.transport.base import CommandResult
from harmony_use.transport.hdc import HdcCliTransport
from harmony_use.transport.hdc_server import HdcServerTransport
from tests.fixtures import PARAMS
from tests.mock_transport import MockTransport


def _ti(
    *,
    text="",
    hint="PROBE_INPUT",
    resource_id="",
    accessibility_id="11",
    hashcode="72:11",
    hierarchy="0/0/1",
    bounds="[100,200][500,260]",
    focused="false",
    enabled="true",
    element_type="TextInput",
    extra=None,
):
    attrs = {
        "type": element_type,
        "bounds": bounds,
        "hint": hint,
        "focused": focused,
        "enabled": enabled,
        "clickable": "true",
        "scrollable": "true",
        "accessibilityId": accessibility_id,
        "hashcode": hashcode,
        "hierarchy": hierarchy,
    }
    if text is not None:
        attrs["text"] = text
    if resource_id:
        attrs["id"] = resource_id
    if extra:
        attrs.update(extra)
    return {"attributes": attrs, "children": []}


def _layout(*children):
    return {
        "attributes": {
            "type": "",
            "bounds": "[0,0][0,0]",
            "opacity": "",
            "hostWindowId": "",
            "displayId": "",
        },
        "children": [
            {
                "attributes": {
                    "type": "root",
                    "bundleName": "test.app",
                    "hostWindowId": "72",
                    "displayId": "0",
                    "bounds": "[0,0][1000,1000]",
                },
                "children": list(children),
            }
        ],
    }


class FakeClock:
    def __init__(self):
        self.now = 10.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


class LocatorFillTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()
        self.device = HarmonyDevice(self.transport)
        self.clock = FakeClock()

    def _inputs(self):
        return [
            c
            for c in self.transport.calls
            if c[0] == "uinput" or c[:2] == ["uitest", "uiInput"]
        ]

    def test_rejects_multiline_and_unsupported_controls_and_missing_text(self):
        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        for bad in ("a\nb", "a\rb", 123):
            with self.assertRaises(ValidationError):
                loc.fill(bad)
        with self.assertRaises(ValidationError):
            loc.fill("ok", mode="bad")

        for node in (
            _ti(element_type="TextArea"),
            _ti(element_type="Search"),
            _ti(extra={"password": "true"}),
            _ti(extra={"readOnly": "true"}),
            _ti(extra={"editable": "false"}),
            _ti(extra={"multiline": "true"}),
        ):
            with mock.patch("tests.mock_transport.LAYOUT", _layout(node)):
                with self.assertRaises(ActionError) as ctx:
                    self.device.locator(hint="PROBE_INPUT", bundle_name="test.app").fill(
                        "abc", timeout_s=0
                    )
                self.assertEqual(ctx.exception.result.reason, "unsupported_control")

        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text=None))):
            with self.assertRaises(ActionError) as ctx:
                loc.fill("abc", timeout_s=0)
            self.assertEqual(ctx.exception.result.reason, "missing_attribute")
        self.assertEqual(self._inputs(), [])

    def test_already_matched_and_dry_run_do_no_input_or_helper_launch(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="方案A12"))):
            res = self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                "方案A12", mode="paste", timeout_s=0
            )
        self.assertTrue(res.ok)
        self.assertEqual(res.reason, "already_matched")
        self.assertTrue(res.verified)
        self.assertFalse(res.changed)
        self.assertEqual(self._inputs(), [])

        dry_dev = HarmonyDevice(self.transport, SafetyConfig(dry_run=True))
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text=""))):
            res2 = dry_dev.locator(element_type="TextInput", bundle_name="test.app").fill(
                "方案A12", mode="paste", timeout_s=0
            )
        self.assertTrue(res2.ok)
        self.assertEqual(res2.dispatch, "dry_run")
        self.assertFalse(res2.verified)
        self.assertEqual(self._inputs(), [])

    def test_uitest_with_keyboard_shift_and_delayed_echo_and_ime_mangle(self):
        # 1. Focus once -> soft keyboard shifts bounds -> type_text -> delayed echo
        frames = [
            _layout(_ti(text="", focused="false", bounds="[100,800][500,860]")),
            _layout(_ti(text="", focused="true", bounds="[100,400][500,460]")),
            _layout(_ti(text="", focused="true", bounds="[100,400][500,460]")),
            _layout(_ti(text="方案A12", focused="true", bounds="[100,400][500,460]")),
        ]
        idx = {"i": 0}

        def next_frame(*a, **kw):
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_frame):
            res = self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                "方案A12",
                mode="uitest",
                timeout_s=5.0,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertTrue(res.ok)
        self.assertTrue(res.verified)
        self.assertTrue(res.changed)

        # 2. IME mangling huabc123 -> 换成23 must fail with echo_mismatch and never retry
        mangled = _layout(_ti(text="换成23", focused="true"))
        frames2 = [_layout(_ti(text="", focused="true")), mangled]
        idx2 = {"i": 0}

        def next_mangled(*a, **kw):
            f = frames2[min(idx2["i"], len(frames2) - 1)]
            idx2["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_mangled):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "huabc123",
                    mode="uitest",
                    timeout_s=5.0,
                    _clock=self.clock,
                    _sleep=self.clock.sleep,
                )
            self.assertEqual(ctx.exception.result.reason, "echo_mismatch")

    def test_clear_non_empty_and_replace(self):
        frames = [
            _layout(_ti(text="OLD", focused="true")),
            _layout(_ti(text="", focused="true")),
            _layout(_ti(text="", focused="true")),
            _layout(_ti(text="NEW", focused="true")),
        ]
        idx = {"i": 0}

        def next_frame(*a, **kw):
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_frame):
            res = self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                "NEW",
                mode="uitest",
                timeout_s=5.0,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertTrue(res.ok)
        self.assertTrue(res.verified)

    def test_paste_mode_clipboard_changed_and_helper_missing(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))):
            with mock.patch(
                "harmony_use.semantic.actions.discover_clipboard",
                side_effect=ClipboardError("missing", reason="helper_missing"),
            ):
                with self.assertRaises(ActionError) as ctx:
                    self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                        "方案A12", mode="paste", timeout_s=5.0
                    )
                self.assertEqual(ctx.exception.result.reason, "helper_missing")

        written = ClipboardInfo("org.harmonyuse.helper", "2026-01-01 00:00:01", ["text/plain"], 1, "local")
        stolen = ClipboardInfo("other.app", "2026-01-01 00:00:02", ["text/plain"], 1, "local")
        backend = mock.Mock()
        backend.set_text.return_value = written
        dev = HarmonyDevice(self.transport, clipboard=backend)
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))):
            with mock.patch("harmony_use.semantic.actions.get_clipboard_info", return_value=stolen):
                with self.assertRaises(ActionError) as ctx:
                    dev.locator(element_type="TextInput", bundle_name="test.app").fill(
                        "方案A12", mode="paste", timeout_s=5.0, _clock=self.clock, _sleep=self.clock.sleep
                    )
                self.assertEqual(ctx.exception.result.reason, "clipboard_changed")
                self.assertEqual(ctx.exception.result.clipboard, "written")

    def test_paste_restore_pending_exception_preserves_structured_manual_state(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))):
            with mock.patch(
                "harmony_use.semantic.actions.check_paste_restore_preconditions",
                return_value=self.device.clipboard_info(),
            ), mock.patch(
                "harmony_use.semantic.actions.fill_paste_restore",
                side_effect=PreservePendingError("panel staged timed out"),
            ):
                with self.assertRaises(ActionError) as ctx:
                    self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                        "方案A12", mode="paste_restore", timeout_s=10.0
                    )
                res = ctx.exception.result
                self.assertFalse(res.ok)
                self.assertTrue(res.requires_user_action)
                self.assertEqual(res.clipboard, "manual")
                self.assertFalse(res.submitted)
                self.assertEqual(res.reason, "restore_pending")
                self.assertIn("Restore clipboard", res.guidance)

    def test_missing_helper_keeps_original_value(self):
        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=[_layout(_ti(text="old", focused="true")), _layout(_ti(text="", focused="true"))],
        ), mock.patch(
            "harmony_use.semantic.actions.discover_clipboard",
            side_effect=ClipboardError("missing", reason="helper_missing"),
        ):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(ctx.exception.result.reason, "helper_missing")
        self.assertEqual(self._inputs(), [], ctx.exception.result.to_dict())

    def test_unsupported_phone_restore_keeps_original_value(self):
        with mock.patch("tests.mock_transport.PARAMS", PARAMS.replace("2in1", "phone")), mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=[_layout(_ti(text="old", focused="true"))],
        ):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(ctx.exception.result.reason, "replace_unsupported")
        self.assertEqual(self._inputs(), [], ctx.exception.result.to_dict())

    def test_paste_does_not_send_keys_to_other_focused_window(self):
        windows = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=False),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=True),
        ]
        for wid in (72, None):
            self.transport.calls.clear()
            dev = HarmonyDevice(self.transport)
            dev.clipboard = mock.Mock()
            dev.clipboard.set_text.return_value = dev.clipboard_info()
            kw = {"window_id": wid} if wid is not None else {}
            loc = dev.locator(element_type="TextInput", bundle_name="test.app", **kw)
            with mock.patch.object(dev, "windows", return_value=windows), mock.patch(
                "tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))
            ):
                with self.assertRaises(SemanticError):
                    loc.fill("new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep)
            self.assertEqual([c for c in self._inputs() if "-K" in c], [])

    def test_key_blocklist_applies_to_clear_and_paste(self):
        d = HarmonyDevice(self.transport, safety=SafetyConfig(blocked_keycodes=frozenset({2055})))
        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=[_layout(_ti(text="old", focused="true"))],
        ):
            with self.assertRaises((BlockedActionError, SemanticError)):
                d.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(self._inputs(), [])

        # Also block ctrl+v (2072 is V) before any clear/clipboard write
        d2 = HarmonyDevice(self.transport, safety=SafetyConfig(blocked_keycodes=frozenset({2072})))
        d2.clipboard = mock.Mock()
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="old", focused="true"))):
            with self.assertRaises(ActionError) as ctx:
                d2.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
                )
            self.assertEqual(ctx.exception.result.reason, "blocked_action")
        d2.clipboard.set_text.assert_not_called()
        self.assertEqual(self._inputs(), [])

    def test_verify_target_replaced_and_disconnect_after_type_keep_dispatch(self):
        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=[_layout(_ti(text="", focused="true")), _layout()],
        ):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="uitest", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(len(self._inputs()), 1)
        self.assertEqual(ctx.exception.result.dispatch, "dispatched")

        self.transport.calls.clear()
        real_recv = self.transport.recv_file
        attempts = 0

        def flaky_recv(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise CommandExecutionError("lost", returncode=1)
            return real_recv(*args, **kwargs)

        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))), mock.patch.object(
            self.transport, "recv_file", side_effect=flaky_recv
        ):
            with self.assertRaises(SemanticError) as ctx2:
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="uitest", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(ctx2.exception.result.dispatch, "dispatched")

    def test_fill_does_not_start_input_after_deadline(self):
        def slow_metadata(*args, **kwargs):
            self.clock.sleep(kwargs["timeout"])
            raise CommandExecutionError("timeout", timed_out=True)

        with mock.patch("harmony_use.semantic.actions.get_clipboard_info", side_effect=slow_metadata), mock.patch(
            "tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))
        ):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="uitest", timeout_s=1.0, _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(self._inputs(), [])

    def test_sdk_fill_traceback_protects_input_cli_and_server(self):
        secret = "CANARY_" + "q7m19"
        b64_secret = base64.b64encode(secret.encode()).decode()

        # 1. HdcCliTransport failure
        with mock.patch("harmony_use.transport.hdc.discover_hdc", return_value="/mock/hdc"):
            cli = HdcCliTransport(target="mock")
        real_shell = self.transport.shell

        def reject_cli(argv, **kw):
            if argv[:3] == ["uitest", "uiInput", "text"]:
                return cli.shell(argv, **kw)
            return real_shell(argv, **kw)

        with mock.patch.object(cli, "_run_local", return_value=CommandResult(1, "", "")), mock.patch.object(
            self.transport, "shell", side_effect=reject_cli
        ), mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    secret, mode="uitest", _clock=self.clock, _sleep=self.clock.sleep
                )
            tb = traceback.format_exc()
            self.assertNotIn(secret, tb)
            self.assertNotIn(b64_secret, tb)

        # 2. HdcServerTransport failure
        with mock.patch(
            "harmony_use.transport.hdc_server.discover_hdc_server",
            return_value=("127.0.0.1", 8710, b"OHOS HDC    "),
        ), mock.patch.object(HdcServerTransport, "list_targets", return_value=["mock"]):
            srv = HdcServerTransport(target="mock")

        def reject_srv(argv, **kw):
            if argv[:3] == ["uitest", "uiInput", "text"]:
                return srv.shell(argv, **kw)
            return real_shell(argv, **kw)

        with mock.patch.object(srv, "_run_text_command", side_effect=OSError("sock fail")), mock.patch.object(
            self.transport, "shell", side_effect=reject_srv
        ), mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    secret, mode="uitest", _clock=self.clock, _sleep=self.clock.sleep
                )
            tb2 = traceback.format_exc()
            self.assertNotIn(secret, tb2)
            self.assertNotIn(b64_secret, tb2)

    def test_expired_and_lost_restore_do_not_claim_unchanged_or_unsent(self):
        from harmony_use.clipboard import preserve

        for state in ("expired", "lost", "changed"):
            self.transport.calls.clear()
            with mock.patch.dict(os.environ, {"HARMONY_CLIPBOARD_HELPER": ""}):
                def stage(session, value, original):
                    session.pending = True
                    return original

                def panel_tree(*args, **kw):
                    marker = SimpleNamespace(
                        window_id=72,
                        bundle_name=preserve.DEFAULT_BUNDLE,
                        text=f"HU_CLIP:review:{state}",
                    )
                    return SimpleNamespace(window_bundle=preserve.DEFAULT_BUNDLE, elements=[marker])

                with mock.patch(
                    "harmony_use.perception.a11y.json.load",
                    side_effect=[
                        _layout(_ti(text="", focused="true")),
                        _layout(_ti(text="", focused="true")),
                        _layout(_ti(text="", focused="true")),
                        _layout(_ti(text="new", focused="true")),
                    ],
                ), mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
                    preserve._Session, "stage", stage
                ), mock.patch.object(
                    preserve._Session, "open", lambda session: setattr(session, "request", "review")
                ), mock.patch.object(
                    self.device, "ui_tree", side_effect=panel_tree
                ):
                    with self.assertRaises(SemanticError) as exc:
                        self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                            "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
                        )
                r = exc.exception.result
                self.assertEqual(len(self._inputs()), 1)
                self.assertTrue(r.requires_user_action)
                self.assertNotEqual(r.clipboard, "unchanged")
                self.assertEqual(r.dispatch, "dispatched")
                self.assertTrue(r.verified)
                self.assertIn("manually", r.guidance)

    def test_fill_does_not_claim_clipboard_unchanged_without_baseline(self):
        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=[_layout(_ti(text="", focused="true")), _layout(_ti(text="new", focused="true"))],
        ), mock.patch(
            "harmony_use.semantic.actions.get_clipboard_info",
            side_effect=[ClipboardError("unavailable"), self.device.clipboard_info()],
        ):
            result = self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                "new", mode="uitest", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(result.clipboard, "unknown")

    def test_focus_change_during_final_clipboard_check(self):
        from dataclasses import replace

        from harmony_use.clipboard import preserve

        windows_seq = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=False),
        ]
        windows_other = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=False),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=True),
        ]
        self.device.clipboard = mock.Mock()
        original = self.device.clipboard_info()
        receipt = replace(original, owner=preserve.DEFAULT_BUNDLE, timestamp="2026-01-01 00:00:01")
        self.device.clipboard.set_text.return_value = receipt
        current = windows_seq

        def switch(*a, **kw):
            nonlocal current
            if not self.device.clipboard.set_text.called:
                return original
            current = windows_other
            return receipt

        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))), mock.patch.object(
            self.device, "windows", side_effect=lambda **kw: current
        ), mock.patch("harmony_use.semantic.actions.get_clipboard_info", side_effect=switch):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual([c for c in self._inputs() if "-K" in c], [])

    def test_focus_changes_between_select_and_delete(self):
        w72 = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=False),
        ]
        w99 = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=False),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=True),
        ]
        with mock.patch.object(
            self.device, "windows", side_effect=lambda **kw: w99 if self._inputs() else w72
        ), mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="old", focused="true"))):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "", mode="uitest", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertFalse(any("2055" in cmd for cmd in self._inputs()), self._inputs())

    def test_pid_change_cannot_verify_new_process(self):
        w10 = [WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True)]
        w12 = [WindowInfo("a", 0, 12, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True)]
        with mock.patch.object(
            self.device, "windows", side_effect=lambda **kw: w12 if self._inputs() else w10
        ), mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=lambda *a, **kw: _layout(_ti(text="new" if self._inputs() else "", focused="true")),
        ):
            with self.assertRaises(SemanticError) as ctx:
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="uitest", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(len(self._inputs()), 1)
        self.assertFalse(ctx.exception.result.ok or ctx.exception.result.verified)

    def test_no_clear_when_clipboard_metadata_unavailable(self):
        self.device.clipboard = HelperAbilityClipboard(self.transport, "org.harmonyuse.helper")

        def unavailable(*a, **kw):
            raise ClipboardError("unavailable", reason="clipboard_unknown")

        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=lambda *a, **kw: _layout(_ti(text="" if len(self._inputs()) >= 2 else "old", focused="true")),
        ), mock.patch("harmony_use.clipboard.base.get_clipboard_info", side_effect=unavailable), mock.patch(
            "harmony_use.semantic.actions.get_clipboard_info", side_effect=unavailable
        ):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(self._inputs(), [])

    def test_preserve_intervention_after_staging_and_paste_timeout(self):
        from dataclasses import replace

        from harmony_use.clipboard import preserve

        def stage(session, value, original):
            session.pending = True
            temporary = replace(original, owner=preserve.DEFAULT_BUNDLE, timestamp="2026-01-01 00:00:01")
            session.device.clipboard_info = mock.Mock(return_value=temporary)
            return temporary

        with mock.patch.dict(os.environ, {"HARMONY_CLIPBOARD_HELPER": ""}):
            # 1. HumanInterventionError after staging
            with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))), mock.patch.object(
                preserve, "require_helper_ability"
            ), mock.patch.object(preserve._Session, "stage", stage), mock.patch.object(
                self.device, "press_key", side_effect=HumanInterventionError("stop")
            ):
                with self.assertRaises(SemanticError) as ctx:
                    self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                        "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
                    )
            r = ctx.exception.result
            self.assertTrue(r.requires_user_action and r.clipboard != "unchanged" and r.guidance)

            # 2. Timeout during paste key press -> dispatch_unknown + requires_user_action
            self.transport.calls.clear()
            shell = self.transport.shell

            def slow(argv, **kw):
                out = shell(argv, **kw)
                if argv[0] == "uinput" and "-K" in argv:
                    raise CommandExecutionError("timed out", timed_out=True)
                return out

            with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))), mock.patch.object(
                preserve, "require_helper_ability"
            ), mock.patch.object(preserve._Session, "stage", stage), mock.patch.object(
                self.transport, "shell", side_effect=slow
            ):
                with self.assertRaises(SemanticError) as ctx2:
                    self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                        "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
                    )
            r2 = ctx2.exception.result
            self.assertEqual(len(self._inputs()), 1)
            self.assertEqual(r2.dispatch, "dispatch_unknown")
            self.assertTrue(r2.requires_user_action)

            # 3. Intervention on restore click after verified echo -> dispatched + manual + guidance
            self.transport.calls.clear()
            with mock.patch(
                "harmony_use.perception.a11y.json.load",
                side_effect=lambda *a, **kw: _layout(_ti(text="new" if self._inputs() else "", focused="true")),
            ), mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
                preserve._Session, "stage", stage
            ), mock.patch.object(
                preserve._Session,
                "panel",
                return_value=[mock.Mock(element_type="Button", resource_id="huRestore", window_id=72, bounds=Rect(25, 25, 60, 60))],
            ), mock.patch.object(
                self.device, "click", side_effect=HumanInterventionError("stop")
            ):
                with self.assertRaises(SemanticError) as ctx3:
                    self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                        "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
                    )
            r3 = ctx3.exception.result
            self.assertEqual(len(self._inputs()), 1)
            self.assertTrue(r3.dispatch == "dispatched" and r3.requires_user_action and r3.clipboard == "manual" and r3.guidance)

    def test_hitl_guard_and_ctrl_a_budget_stop_before_dispatch(self):
        d = HarmonyDevice(self.transport, safety=SafetyConfig(hitl_guard=True))

        def slow_query(display_id):
            self.clock.sleep(1.1)
            return 100

        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))), mock.patch.object(
            d.guard, "query_input_time_fn", side_effect=slow_query
        ):
            with self.assertRaises(SemanticError):
                d.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="uitest", timeout_s=1.0, _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(self._inputs(), [])

        self.transport.calls.clear()
        shell = self.transport.shell

        def delayed(argv, **kw):
            out = shell(argv, **kw)
            if argv[0] == "uinput" and len(self._inputs()) == 1:
                self.clock.sleep(1.1)
            return out

        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="old", focused="true"))), mock.patch.object(
            self.transport, "shell", side_effect=delayed
        ):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "", mode="uitest", timeout_s=1.0, _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(len(self._inputs()), 1)

    def test_no_focus_proof_without_window_id(self):
        def layout(*args, **kw):
            lay = _layout(_ti(text="" if len(self._inputs()) >= 2 else "old", focused="true", hashcode="", resource_id="field"))
            lay["children"][0]["attributes"]["hostWindowId"] = ""
            return lay

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=layout):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "", mode="uitest", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(self._inputs(), [])

    def test_paste_requires_verifiable_receipt_and_lost_metadata_not_unchanged(self):
        self.device.clipboard = mock.Mock()
        self.device.clipboard.set_text.return_value = None
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))):
            with self.assertRaises(SemanticError):
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual(self._inputs(), [])

        self.transport.calls.clear()
        writer = HelperAbilityClipboard(self.transport, "org.harmonyuse.helper", settle_s=0)
        self.device.clipboard = writer
        original = self.device.clipboard_info()

        def metadata(*a, **kw):
            if any(c[:2] == ["aa", "start"] for c in self.transport.calls):
                raise ClipboardError("lost metadata")
            return original

        with mock.patch("tests.mock_transport.LAYOUT", _layout(_ti(text="", focused="true"))), mock.patch.object(
            writer, "_wait_for_write", return_value=None
        ) as receipt, mock.patch("harmony_use.clipboard.base.get_clipboard_info", side_effect=metadata):
            with self.assertRaises(SemanticError) as ctx:
                self.device.locator(element_type="TextInput", bundle_name="test.app").fill(
                    "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
                )
        receipt.assert_called_once()
        self.assertNotEqual(ctx.exception.result.clipboard, "unchanged")

    def _r3_field(self, text="", focus="true", wid="72", **kw):
        return {
            "attributes": {
                "type": "root",
                "bundleName": "test.app",
                "hostWindowId": wid,
                "displayId": "0",
                "bounds": "[0,0][1000,1000]",
            },
            "children": [_ti(text=text, focused=focus, extra={"visible": "true"}, **kw)],
        }

    def _r3_windows(self, *ids):
        return [
            WindowInfo(
                "test", 0, wid + 10, wid, 1, 1, 1,
                Rect(i * 1100, 0, 1000, 1000), True, focused=True,
            )
            for i, wid in enumerate(ids)
        ]

    @staticmethod
    def _r3_stage(session, value, original):
        session.pending = True
        tmp = replace(original, owner="org.harmonyuse.helper", timestamp="2026-01-01 00:00:01")
        session.device.clipboard_info = mock.Mock(return_value=tmp)
        return tmp

    def _r3_fill_result(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except SemanticError as e:
            return e.result

    def _r3_paste_restore(self, loc=None):
        from harmony_use.clipboard import preserve

        target = loc or self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
            preserve._Session, "stage", self._r3_stage
        ), mock.patch.object(preserve._Session, "panel", return_value=[]):
            return self._r3_fill_result(
                target.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )

    def test_restore_missing_wid_never_sends_paste(self):
        raw = self._r3_field(wid="", hashcode="", resource_id="edit")
        with mock.patch("tests.mock_transport.LAYOUT", raw), mock.patch.object(
            self.device, "windows", return_value=self._r3_windows(99)
        ):
            r = self._r3_paste_restore()
        self.assertEqual(self._inputs(), [], r.to_dict())

    def test_restore_ambiguous_focus_never_sends_paste(self):
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            self.device, "windows", return_value=self._r3_windows(72, 99)
        ):
            r = self._r3_paste_restore()
        self.assertEqual(self._inputs(), [], r.to_dict())

    def test_restore_control_single_focused_window(self):
        from harmony_use.clipboard import preserve

        def layout(*a, **kw):
            return self._r3_field("new" if self._inputs() else "")

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=layout), mock.patch.object(
            self.device, "windows", return_value=self._r3_windows(72)
        ), mock.patch.object(preserve._Session, "click"):
            r = self._r3_paste_restore()
        self.assertEqual(len(self._inputs()), 1)
        self.assertTrue(r.ok and r.verified and r.clipboard == "restored", r.to_dict())

    def test_restore_control_other_window_focus(self):
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            self.device, "windows", return_value=self._r3_windows(99)
        ):
            r = self._r3_paste_restore()
        self.assertFalse(r.ok)
        self.assertEqual(self._inputs(), [], r.to_dict())

    def test_restore_target_becomes_disabled_after_staging(self):
        def layout(*a, **kw):
            return self._r3_field(
                enabled="false" if isinstance(self.device.clipboard_info, mock.Mock) else "true"
            )

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=layout):
            r = self._r3_paste_restore()
        self.assertFalse(any("-K" in c for c in self._inputs()), r.to_dict())

    def test_restore_after_guard_disconnect_retains_dispatch(self):
        def query(display=0):
            if self._inputs():
                raise CommandExecutionError("gone", returncode=1, stdout="[Fail]target not found")
            return 1

        self.device.guard.config = SafetyConfig(hitl_guard=True)
        with mock.patch.object(self.device.guard, "query_input_time_fn", side_effect=query), mock.patch(
            "tests.mock_transport.LAYOUT", self._r3_field()
        ):
            r = self._r3_paste_restore()
        self.assertEqual(len(self._inputs()), 1)
        self.assertEqual(r.dispatch, "dispatched", r.to_dict())

    def test_restore_completed_before_close_interruption(self):
        from harmony_use.clipboard import preserve

        def click(session, panel, key):
            if key == "huClose":
                raise HumanInterventionError("stop")

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=lambda *a, **kw: self._r3_field("new" if self._inputs() else ""),
        ), mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
            preserve._Session, "stage", self._r3_stage
        ), mock.patch.object(preserve._Session, "click", click), mock.patch.object(
            preserve._Session, "panel", return_value=[]
        ) as panel:
            r = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual([c.args[0] for c in panel.call_args_list], ["staged", "restored"])
        self.assertEqual(r.clipboard, "restored", r.to_dict())

    def test_custom_helper_missing_timestamp_prevents_clear(self):
        self.device.clipboard = HelperAbilityClipboard(self.transport, "custom.app", settle_s=0)
        shell = self.transport.shell

        def missing_timestamp(argv, **kw):
            if "PasteboardService" in argv:
                return CommandResult(0, "Owner: test.app\n", "")
            return shell(argv, **kw)

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch.object(self.transport, "shell", side_effect=missing_timestamp), mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=lambda *a, **kw: self._r3_field("" if len(self._inputs()) >= 2 else "old"),
        ):
            r = self._r3_fill_result(
                loc.fill, "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(self._inputs(), [], r.to_dict())

    def test_helper_start_timeout_cannot_confirm_unchanged(self):
        from harmony_use.clipboard import preserve

        self.device.clipboard = HelperAbilityClipboard(
            self.transport, preserve.DEFAULT_BUNDLE, settle_s=0
        )
        shell = self.transport.shell

        def timeout(argv, **kw):
            res = shell(argv, **kw)
            if argv[:2] == ["aa", "start"]:
                raise CommandExecutionError("timed out", timed_out=True)
            return res

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch.object(self.transport, "shell", side_effect=timeout), mock.patch(
            "tests.mock_transport.LAYOUT", self._r3_field()
        ):
            r = self._r3_fill_result(
                loc.fill, "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(sum(c[:2] == ["aa", "start"] for c in self.transport.calls), 1)
        self.assertEqual(r.clipboard, "unknown", r.to_dict())

    def test_focus_click_must_recheck_deadline_after_guard(self):
        def slow_query(display):
            self.clock.sleep(1.1)
            return 1000

        self.device.guard.config = SafetyConfig(hitl_guard=True)
        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field(focus="false")), mock.patch.object(
            self.device.guard, "query_input_time_fn", side_effect=slow_query
        ):
            r = self._r3_fill_result(
                loc.fill, "new", mode="uitest", timeout_s=1, _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(self._inputs(), [], r.to_dict())

    def test_late_fill_echo_cannot_verify(self):
        recv = self.transport.recv_file

        def delayed(*a, **kw):
            data = recv(*a, **kw)
            if self._inputs():
                self.assertGreaterEqual(kw["timeout"], 0.9)
                self.clock.sleep(0.9)
            return data

        def parse(*a, **kw):
            if self._inputs():
                self.clock.sleep(0.2)
                return self._r3_field("new")
            return self._r3_field()

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch.object(self.transport, "recv_file", side_effect=delayed), mock.patch(
            "harmony_use.perception.a11y.json.load", side_effect=parse
        ):
            r = self._r3_fill_result(
                loc.fill, "new", mode="uitest", timeout_s=1, _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(len(self._inputs()), 1)
        self.assertFalse(r.verified and r.elapsed_ms > 1000, r.to_dict())

    def test_paste_restore_focus_switch_during_guard_never_sends_paste(self):
        from harmony_use.clipboard import preserve

        w72 = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=False),
        ]
        w99 = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=False),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=True),
        ]
        cur_wins = w72

        def query(display_id=0):
            nonlocal cur_wins
            if isinstance(self.device.clipboard_info, mock.Mock):
                cur_wins = w99
            return 1000

        self.device.guard.config = SafetyConfig(hitl_guard=True)
        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            self.device, "windows", side_effect=lambda **kw: cur_wins
        ), mock.patch.object(
            self.device.guard, "query_input_time_fn", side_effect=query
        ), mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
            preserve._Session, "stage", self._r3_stage
        ), mock.patch.object(preserve._Session, "panel", return_value=[]):
            r = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertFalse(r.ok)
        self.assertEqual([c for c in self._inputs() if "-K" in c], [], r.to_dict())
        self.assertEqual(r.reason, "focus_lost", r.to_dict())
        self.assertEqual(r.dispatch, "not_sent", r.to_dict())
        self.assertEqual(r.clipboard, "manual", r.to_dict())

    def test_paste_mode_focus_switch_during_guard_never_sends_paste(self):
        from harmony_use.clipboard import preserve

        w72 = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=False),
        ]
        w99 = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=False),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(1100, 0, 500, 500), True, focused=True),
        ]
        cur_wins = w72
        self.device.clipboard = mock.Mock()
        original = self.device.clipboard_info()
        receipt = replace(original, owner=preserve.DEFAULT_BUNDLE, timestamp="2026-01-01 00:00:01")
        self.device.clipboard.set_text.return_value = receipt

        paste_calls = 0

        def query(display_id=0):
            nonlocal cur_wins, paste_calls
            if self.device.clipboard.set_text.called:
                paste_calls += 1
                if paste_calls >= 2:
                    cur_wins = w99
            return 1000

        self.device.guard.config = SafetyConfig(hitl_guard=True)
        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            self.device, "windows", side_effect=lambda **kw: cur_wins
        ), mock.patch.object(
            self.device.guard, "query_input_time_fn", side_effect=query
        ), mock.patch("harmony_use.semantic.actions.get_clipboard_info", return_value=receipt):
            r = self._r3_fill_result(
                loc.fill, "new", mode="paste", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertFalse(r.ok)
        self.assertEqual([c for c in self._inputs() if "-K" in c], [], r.to_dict())
        self.assertEqual(r.reason, "focus_lost", r.to_dict())
        self.assertEqual(r.dispatch, "not_sent", r.to_dict())

    def test_paste_restore_guard_timeout_never_sends_paste(self):
        from harmony_use.clipboard import preserve

        def query(display_id=0):
            if isinstance(self.device.clipboard_info, mock.Mock):
                self.clock.sleep(1.1)
            return 1000

        self.device.guard.config = SafetyConfig(hitl_guard=True)
        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            self.device.guard, "query_input_time_fn", side_effect=query
        ), mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
            preserve._Session, "stage", self._r3_stage
        ), mock.patch.object(preserve._Session, "panel", return_value=[]):
            r = self._r3_fill_result(
                loc.fill,
                "new",
                mode="paste_restore",
                timeout_s=1.0,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertFalse(r.ok)
        self.assertEqual([c for c in self._inputs() if "-K" in c], [], r.to_dict())
        self.assertEqual(r.reason, "timeout", r.to_dict())
        self.assertEqual(r.dispatch, "not_sent", r.to_dict())

    def test_paste_restore_pre_stage_timeout_never_stages_clipboard(self):
        from harmony_use.clipboard import preserve

        def slow_helper(*args, **kwargs):
            self.clock.sleep(1.1)

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            preserve, "require_helper_ability", side_effect=slow_helper
        ):
            r = self._r3_fill_result(
                loc.fill,
                "new",
                mode="paste_restore",
                timeout_s=1.0,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertFalse(r.ok)
        self.assertEqual(
            [c for c in self.transport.calls if c[:2] == ["aa", "start"]], [], r.to_dict()
        )
        self.assertEqual(self._inputs(), [], r.to_dict())
        self.assertEqual(r.reason, "timeout", r.to_dict())
        self.assertEqual(r.clipboard, "unchanged", r.to_dict())

    def test_paste_restore_stage_internal_timeout_never_clicks_paste_button(self):
        from harmony_use.clipboard import preserve
        from harmony_use.models import UIElement, UITree

        paste_btn = UIElement(
            ref=1,
            element_type="PasteButton",
            text="",
            description="",
            hint="",
            resource_id="",
            bounds=Rect(100, 100, 200, 60),
            clickable=True,
            long_clickable=False,
            scrollable=False,
            checkable=False,
            checked=False,
            enabled=True,
            focused=False,
            selected=False,
            window_id=72,
            bundle_name=preserve.DEFAULT_BUNDLE,
        )
        min_btn = UIElement(
            ref=2,
            element_type="Button",
            text="",
            description="",
            hint="",
            resource_id=preserve.MINIMIZE,
            bounds=Rect(320, 100, 60, 60),
            clickable=True,
            long_clickable=False,
            scrollable=False,
            checkable=False,
            checked=False,
            enabled=True,
            focused=False,
            selected=False,
            window_id=72,
            bundle_name=preserve.DEFAULT_BUNDLE,
        )
        ready_lbl = UIElement(
            ref=3,
            element_type="Text",
            text="",
            description="",
            hint="",
            resource_id="",
            bounds=Rect(10, 10, 100, 40),
            clickable=False,
            long_clickable=False,
            scrollable=False,
            checkable=False,
            checked=False,
            enabled=True,
            focused=False,
            selected=False,
            window_id=72,
            bundle_name=preserve.DEFAULT_BUNDLE,
        )
        original = self.device.clipboard_info()
        helper_win = self._r3_windows(72)

        def slow_panel_tree(**kwargs):
            self.clock.sleep(1.1)
            for call in reversed(self.transport.calls):
                if call[:2] == ["aa", "start"] and "request" in call:
                    req = call[call.index("request") + 1]
                    ready_lbl_with_req = replace(ready_lbl, text=f"HU_CLIP:{req}:ready")
                    return UITree(
                        elements=[paste_btn, min_btn, ready_lbl_with_req],
                        window_bundle=preserve.DEFAULT_BUNDLE,
                        display_id=0,
                    )
            return UITree(elements=[], window_bundle=preserve.DEFAULT_BUNDLE, display_id=0)

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            preserve, "require_helper_ability"
        ), mock.patch.object(self.device, "windows", return_value=helper_win), mock.patch.object(
            self.device, "clipboard_info", return_value=original
        ), mock.patch.object(self.device, "ui_tree", side_effect=slow_panel_tree):
            r = self._r3_fill_result(
                loc.fill,
                "new",
                mode="paste_restore",
                timeout_s=1.0,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertFalse(r.ok)
        self.assertEqual(self._inputs(), [], r.to_dict())
        self.assertEqual(r.reason, "timeout", r.to_dict())
        self.assertEqual(r.clipboard, "unchanged", r.to_dict())

    def test_paste_helper_set_text_timeout_before_launch_never_starts_helper(self):
        from harmony_use.clipboard import preserve

        self.device.clipboard = HelperAbilityClipboard(
            self.transport, preserve.DEFAULT_BUNDLE, settle_s=0
        )
        original = self.device.clipboard_info()
        def slow_info(*args, **kwargs):
            self.clock.sleep(1.1)
            return original

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch(
            "harmony_use.clipboard.base.get_clipboard_info", side_effect=slow_info
        ), mock.patch("harmony_use.semantic.actions.get_clipboard_info", return_value=original):
            r = self._r3_fill_result(
                loc.fill,
                "new",
                mode="paste",
                timeout_s=1.0,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertFalse(r.ok)
        self.assertEqual(
            [c for c in self.transport.calls if c[:2] == ["aa", "start"]], [], r.to_dict()
        )
        self.assertEqual(r.reason, "timeout", r.to_dict())
        self.assertEqual(r.clipboard, "unchanged", r.to_dict())

    def test_paste_restore_failure_before_staging_never_reports_restore_pending(self):
        from harmony_use.clipboard import preserve

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")

        # 1. Ambiguous focus before session creation
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            preserve, "require_helper_ability"
        ), mock.patch.object(self.device, "windows", return_value=self._r3_windows(72, 99)):
            r1 = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(r1.reason, "focus_lost", r1.to_dict())
        self.assertEqual(r1.clipboard, "unchanged", r1.to_dict())
        self.assertFalse(r1.requires_user_action, r1.to_dict())

        # 2. PreserveAbility launch failure
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            preserve, "require_helper_ability"
        ), mock.patch.object(
            preserve._Session,
            "open",
            side_effect=ClipboardError("could not launch PreserveAbility", reason="helper_missing"),
        ):
            r2 = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(r2.reason, "helper_missing", r2.to_dict())
        self.assertEqual(r2.clipboard, "unchanged", r2.to_dict())
        self.assertFalse(r2.requires_user_action, r2.to_dict())

        # 3. Helper reports "unsupported" before PasteButton click
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            preserve, "require_helper_ability"
        ), mock.patch.object(preserve._Session, "open"), mock.patch.object(
            preserve._Session,
            "panel",
            side_effect=ClipboardError(
                "clipboard helper reported unsupported",
                reason="replace_unsupported",
                helper_state="unsupported",
            ),
        ):
            r3 = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(r3.reason, "replace_unsupported", r3.to_dict())
        self.assertEqual(r3.clipboard, "unchanged", r3.to_dict())
        self.assertFalse(r3.requires_user_action, r3.to_dict())

        # 4. Pre-stage TransportError
        with mock.patch("tests.mock_transport.LAYOUT", self._r3_field()), mock.patch.object(
            preserve, "require_helper_ability"
        ), mock.patch.object(
            preserve._Session, "open", side_effect=CommandExecutionError("lost", returncode=1)
        ):
            r4 = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertNotEqual(r4.reason, "restore_pending", r4.to_dict())
        self.assertEqual(r4.clipboard, "unchanged", r4.to_dict())
        self.assertFalse(r4.requires_user_action, r4.to_dict())

    def test_paste_restore_close_failure_after_restored_never_reports_restore_pending(self):
        from harmony_use.clipboard import preserve

        loc = self.device.locator(element_type="TextInput", bundle_name="test.app")

        # 1. huClose fails with focus_lost after restored confirmation
        def click_focus_lost(session, panel, key):
            if key == "huClose":
                raise ClipboardError("helper lost focus", reason="focus_lost")

        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=lambda *a, **kw: self._r3_field("new" if self._inputs() else ""),
        ), mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
            preserve._Session, "stage", self._r3_stage
        ), mock.patch.object(preserve._Session, "click", click_focus_lost), mock.patch.object(
            preserve._Session, "panel", return_value=[]
        ):
            r1 = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(r1.clipboard, "restored", r1.to_dict())
        self.assertTrue(r1.verified, r1.to_dict())
        self.assertEqual(r1.reason, "focus_lost", r1.to_dict())

        # 2. huClose fails with CommandExecutionError after restored confirmation
        self.transport.calls.clear()

        def click_transport(session, panel, key):
            if key == "huClose":
                raise CommandExecutionError("hdc failed", returncode=1)

        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=lambda *a, **kw: self._r3_field("new" if self._inputs() else ""),
        ), mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
            preserve._Session, "stage", self._r3_stage
        ), mock.patch.object(preserve._Session, "click", click_transport), mock.patch.object(
            preserve._Session, "panel", return_value=[]
        ):
            r2 = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(r2.clipboard, "restored", r2.to_dict())
        self.assertTrue(r2.verified, r2.to_dict())
        self.assertEqual(r2.reason, "transport_error", r2.to_dict())

        # 3. Control: failure after staging but BEFORE restore still reports restore_pending + manual
        self.transport.calls.clear()
        with mock.patch(
            "harmony_use.perception.a11y.json.load",
            side_effect=lambda *a, **kw: self._r3_field("new" if self._inputs() else ""),
        ), mock.patch.object(preserve, "require_helper_ability"), mock.patch.object(
            preserve._Session, "stage", self._r3_stage
        ), mock.patch.object(
            preserve._Session,
            "panel",
            side_effect=CommandExecutionError("panel failed", returncode=1),
        ):
            r3 = self._r3_fill_result(
                loc.fill, "new", mode="paste_restore", _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(r3.reason, "restore_pending", r3.to_dict())
        self.assertEqual(r3.clipboard, "manual", r3.to_dict())
