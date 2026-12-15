"""Unit tests for wait_for and expect polling engine."""

import unittest
from unittest import mock

from harmony_use import HarmonyDevice
from harmony_use.errors import (
    AssertionFailedError,
    ObservationError,
    ValidationError,
)
from tests.mock_transport import MockTransport


def _node(
    element_type="Button",
    *,
    text=None,
    content=None,
    enabled="true",
    checked="false",
    focused="false",
    resource_id="",
    bounds="[10,10][110,60]",
    extra=None,
):
    attrs = {"type": element_type, "bounds": bounds}
    if text is not None:
        attrs["text"] = text
    if content is not None:
        attrs["content"] = content
    if enabled is not None:
        attrs["enabled"] = enabled
    if checked is not None:
        attrs["checked"] = checked
    if focused is not None:
        attrs["focused"] = focused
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
        self.now = 100.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class WaitAndExpectTests(unittest.TestCase):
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

    def test_immediate_and_delayed_hit_with_fake_clock(self):
        self.device.ui_tree()
        before_tree = self.device._last_ui_tree
        frames = [
            _layout(),
            _layout(_node(text="Ready", enabled="false")),
            _layout(_node(text="Ready", enabled="true")),
        ]
        idx = {"i": 0}

        def next_layout(*args, **kwargs):
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_layout):
            res = self.device.locator(text="Ready", bundle_name="test.app").wait_for(
                state="enabled",
                timeout_s=5.0,
                interval_s=0.5,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertTrue(res.ok)
        self.assertTrue(res.matched)
        self.assertEqual(res.attempts, 3)
        self.assertEqual(self.clock.sleeps, [0.5, 0.5])
        self.assertEqual(self._inputs(), [])
        self.assertIs(self.device._last_ui_tree, before_tree)

    def test_negative_assertions_require_scope_evidence(self):
        shell_only = {
            "attributes": {"type": "", "bounds": "[0,0][0,0]", "opacity": "", "hostWindowId": "", "displayId": ""},
            "children": [],
        }
        with mock.patch("tests.mock_transport.LAYOUT", shell_only):
            # Neither absent nor count=0 may pass when scope is not ready!
            for state, val in (("absent", None), ("count", 0)):
                res = self.device.locator(text="Missing", bundle_name="test.app").wait_for(
                    state=state,
                    value=val,
                    timeout_s=0.8,
                    interval_s=0.4,
                    _clock=self.clock,
                    _sleep=self.clock.sleep,
                )
                self.assertFalse(res.ok)
                self.assertEqual(res.reason, "scope_not_ready")

                with self.assertRaises(AssertionFailedError) as ctx:
                    self.device.locator(text="Missing", bundle_name="test.app").expect(
                        state=state,
                        value=val,
                        timeout_s=0.0,
                        _clock=self.clock,
                        _sleep=self.clock.sleep,
                    )
                self.assertEqual(ctx.exception.result.reason, "scope_not_ready")

    def test_scope_not_ready_recovers_when_app_launches(self):
        shell_only = {
            "attributes": {"type": "", "bounds": "[0,0][0,0]", "opacity": "", "hostWindowId": "", "displayId": ""},
            "children": [],
        }
        frames = [shell_only, _layout(_node(text="Launched"))]
        idx = {"i": 0}

        def next_layout(*args, **kwargs):
            i = min(idx["i"], len(frames) - 1)
            idx["i"] += 1
            return frames[i]

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_layout):
            res = self.device.locator(text="Launched", bundle_name="test.app").expect(
                state="present",
                timeout_s=2.0,
                interval_s=0.4,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertTrue(res.ok)
        self.assertEqual(res.attempts, 2)

    def test_text_equals_empty_string_vs_missing_attribute_and_ambiguity(self):
        with mock.patch(
            "tests.mock_transport.LAYOUT",
            _layout(_node("TextInput", text="", resource_id="box")),
        ):
            res = self.device.locator(resource_id="box", bundle_name="test.app").expect(
                state="text_equals", value="", timeout_s=0
            )
            self.assertTrue(res.ok)

        # Missing text attribute (even with content) must report missing_attribute, not ""
        with mock.patch(
            "tests.mock_transport.LAYOUT",
            _layout(_node("Text", text=None, content="Fallback", resource_id="lbl")),
        ):
            with self.assertRaises(AssertionFailedError) as ctx:
                self.device.locator(resource_id="lbl", bundle_name="test.app").expect(
                    state="text_equals", value="", timeout_s=0
                )
            self.assertEqual(ctx.exception.result.reason, "missing_attribute")

        # Ambiguous matches
        with mock.patch(
            "tests.mock_transport.LAYOUT",
            _layout(_node(text="Dup"), _node(text="Dup")),
        ):
            with self.assertRaises(AssertionFailedError) as ctx:
                self.device.locator(text="Dup", bundle_name="test.app").expect(
                    state="enabled", timeout_s=0
                )
            self.assertEqual(ctx.exception.result.reason, "ambiguous")

    def test_invalid_state_and_value_types_rejected_without_io(self):
        bad = [
            ("present", "val"),
            ("absent", 0),
            ("enabled", True),
            ("count", -1),
            ("count", True),
            ("count", "1"),
            ("text_equals", 123),
            ("text_equals", None),
            ("unknown_state", None),
        ]
        loc = self.device.locator(text="OK")
        for state, val in bad:
            with self.subTest(state=state, val=val), self.assertRaises(ValidationError):
                loc.wait_for(state=state, value=val, timeout_s=0)
        for timeout_s, interval_s in ((-1, 0.4), (True, 0.4), (float("nan"), 0.4), (5.0, 0.0), (5.0, False), (200.0, 0.4)):
            with self.subTest(timeout_s=timeout_s, interval_s=interval_s), self.assertRaises(ValidationError):
                loc.wait_for(timeout_s=timeout_s, interval_s=interval_s)
        self.assertEqual(self.transport.calls, [])

    def test_invalid_layout_fails_fast_as_observation_error(self):
        with mock.patch("harmony_use.perception.a11y.json.load", return_value="not-a-dict"):
            with self.assertRaises(ObservationError) as ctx:
                self.device.locator(text="OK").wait_for(timeout_s=5.0, _clock=self.clock, _sleep=self.clock.sleep)
            self.assertEqual(ctx.exception.result.reason, "invalid_layout")
            self.assertEqual(ctx.exception.result.attempts, 1)

    def test_wait_does_not_verify_after_shared_deadline(self):
        from harmony_use.errors import CommandExecutionError

        shell, recv = self.transport.shell, self.transport.recv_file

        def delay(t):
            if t < 0.7:
                self.clock.sleep(t)
                raise CommandExecutionError("timeout", timed_out=True)
            self.clock.sleep(0.7)

        def delayed_shell(argv, **kw):
            if "dumpLayout" in argv:
                delay(kw["timeout"])
            return shell(argv, **kw)

        def delayed_recv(*a, **kw):
            delay(kw["timeout"])
            return recv(*a, **kw)

        with mock.patch.object(self.transport, "shell", side_effect=delayed_shell), mock.patch.object(
            self.transport, "recv_file", side_effect=delayed_recv
        ), mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="OK"))):
            r = self.device.locator(text="OK", bundle_name="test.app").wait_for(
                timeout_s=1.0, _clock=self.clock, _sleep=self.clock.sleep
            )
            self.assertFalse(r.ok and r.elapsed_ms > 1000, r.to_dict())
            self.assertEqual(r.reason, "timeout")
