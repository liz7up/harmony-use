"""Unit tests for Locator.click pre-click verification and max-one-click guarantee."""

import tempfile
import unittest
from unittest import mock

from harmony_use import FailureCapture, HarmonyDevice
from harmony_use.errors import ActionError, CommandExecutionError, ObservationError, SemanticError
from harmony_use.models import SafetyConfig
from harmony_use.transport.base import CommandResult
from tests.fixtures import WMS
from tests.mock_transport import MockTransport


def _node(
    element_type="Button",
    *,
    text=None,
    resource_id="",
    bounds="[100,100][300,180]",
    visible="true",
    enabled="true",
    clickable="true",
    clip=None,
    opacity="1.000000",
    accessibility_id="",
    children=None,
):
    attrs = {
        "type": element_type,
        "bounds": bounds,
        "clickable": clickable,
    }
    if text is not None:
        attrs["text"] = text
    if resource_id:
        attrs["id"] = resource_id
    if visible is not None:
        attrs["visible"] = visible
    if enabled is not None:
        attrs["enabled"] = enabled
    if clip is not None:
        attrs["clip"] = clip
    if opacity is not None:
        attrs["opacity"] = opacity
    if accessibility_id:
        attrs["accessibilityId"] = accessibility_id
    return {"attributes": attrs, "children": children or []}


def _layout(*children, root_bounds="[0,0][1000,1000]", window_id="72", bundle="test.app"):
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
                    "bundleName": bundle,
                    "hostWindowId": window_id,
                    "displayId": "0",
                    "bounds": root_bounds,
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


class LocatorClickTests(unittest.TestCase):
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

    def _dumps(self):
        return [c for c in self.transport.calls if "dumpLayout" in c]

    def test_normal_hit_reads_layout_once_and_clicks_once(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="Go", resource_id="go"))):
            res = self.device.locator(resource_id="go", bundle_name="test.app").click(
                timeout_s=5.0, _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertTrue(res.ok)
        self.assertEqual(res.dispatch, "dispatched")
        self.assertFalse(res.verified)
        self.assertEqual(res.point, {"x": 200, "y": 140, "display_id": 0})
        self.assertEqual(len(self._dumps()), 1)
        self.assertEqual(len(self._inputs()), 1)

    def test_clickable_ancestor_allowed_and_sibling_rejected(self):
        row = _node(
            "ListItem",
            clickable="true",
            bounds="[50,50][450,150]",
            children=[_node("Text", text="Item", clickable="false", bounds="[60,60][260,140]")],
        )
        with mock.patch("tests.mock_transport.LAYOUT", _layout(row)):
            res = self.device.locator(text="Item", bundle_name="test.app").click(timeout_s=0)
        self.assertEqual(res.point, {"x": 160, "y": 100, "display_id": 0})
        self.assertEqual(len(self._dumps()), 1)

        # Sibling is clickable, but leaf's own parent chain has no clickable node
        sibling_tree = _layout(
            _node("Button", text="Other", clickable="true", bounds="[50,50][450,150]"),
            _node("Text", text="Plain", clickable="false", bounds="[60,60][260,140]"),
        )
        with mock.patch("tests.mock_transport.LAYOUT", sibling_tree):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(text="Plain", bundle_name="test.app").click(timeout_s=0)
            self.assertEqual(ctx.exception.result.reason, "not_actionable")
        self.assertEqual(len(self._inputs()), 1)

    def test_delayed_enable_countdown_and_position_shift(self):
        frames = [
            _layout(_node(text="3s", resource_id="btn", enabled="false", bounds="[100,100][300,180]")),
            _layout(_node(text="2s", resource_id="btn", enabled="true", bounds="[400,200][600,280]")),
        ]
        idx = {"i": 0}

        def next_frame(*a, **kw):
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_frame):
            res = self.device.locator(resource_id="btn", bundle_name="test.app").click(
                timeout_s=5.0, interval_s=0.4, _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertEqual(res.point, {"x": 500, "y": 240, "display_id": 0})
        self.assertEqual(len(self._inputs()), 1)

    def test_target_replaced_across_rounds_stops(self):
        frames = [
            _layout(_node(text="Wait", accessibility_id="10", enabled="false")),
            _layout(_node(text="Wait", accessibility_id="99", enabled="true")),
        ]
        idx = {"i": 0}

        def next_frame(*a, **kw):
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_frame):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(text="Wait", bundle_name="test.app").click(
                    timeout_s=5.0, interval_s=0.4, _clock=self.clock, _sleep=self.clock.sleep
                )
            self.assertEqual(ctx.exception.result.reason, "target_replaced")
        self.assertEqual(self._inputs(), [])

    def test_missing_enabled_opacity_zero_and_half_clipped_bounds(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="NoEn", enabled=None))):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(text="NoEn", bundle_name="test.app").click(timeout_s=0)
            self.assertEqual(ctx.exception.result.reason, "missing_attribute")

        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="Trans", opacity="0.0"))):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(text="Trans", bundle_name="test.app").click(timeout_s=0)
            self.assertEqual(ctx.exception.result.reason, "not_actionable")

        # Empty opacity string from 7.0.0.130 real devices is valid; half-clipped center outside root -> out_of_bounds
        clipped = _layout(
            _node(text="Clipped", opacity="", bounds="[100,950][300,1100]"),
            root_bounds="[0,0][1000,1000]",
        )
        with mock.patch("tests.mock_transport.LAYOUT", clipped):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(text="Clipped", bundle_name="test.app").click(timeout_s=0)
            self.assertEqual(ctx.exception.result.reason, "out_of_bounds")
        self.assertEqual(self._inputs(), [])

    def test_phone_system_layers_no_false_positive_and_hidden_app_occluded(self):
        phone_params = (
            "const.product.devicetype=phone\n"
            "const.product.model=SGT-AL10\n"
            "const.ohos.apiversion=26\n"
            "const.ohos.fullname=OpenHarmony-7.0.0.130\n"
        )
        phone_wms_ok = (
            "WindowName DisplayId Pid WindowId Type Mode Flag ZOrder Orientation Rect\n"
            "helper0 0 100 72 1 1 0 100 0 [0 0 1320 2848]\n"
            "softKeyboard1 0 200 2105 2105 1 0 200 0 [0 0 1320 2848]\n"
            "Focus window: 72\n"
        )
        phone_wms_occluded = (
            "WindowName DisplayId Pid WindowId Type Mode Flag ZOrder Orientation Rect\n"
            "settings0 0 300 88 1 1 0 102 0 [0 0 1320 2848]\n"
            "------------------------------------------------------------------\n"
            "helper0 0 100 72 1 1 0 -1 0 [0 0 1320 2848]\n"
            "Focus window: 88\n"
        )

        def shell_side_effect(argv, **kwargs):
            from harmony_use.transport.base import CommandResult

            if argv[:2] == ["sh", "-c"]:
                return CommandResult(0, phone_params, "")
            if "WindowManagerService" in argv:
                return CommandResult(0, phone_wms_ok, "")
            return MockTransport.shell(self.transport, argv, **kwargs)

        with mock.patch.object(self.transport, "shell", side_effect=shell_side_effect):
            with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="TapMe"))):
                res = self.device.locator(text="TapMe", bundle_name="test.app", window_id=72).click(timeout_s=0)
            self.assertEqual(res.dispatch, "dispatched")
            self.assertIn("uitest", self._inputs()[-1])

        # Now helper0 is in hidden zone (visible=False, z=-1)
        def shell_occluded(argv, **kwargs):
            from harmony_use.transport.base import CommandResult

            if argv[:2] == ["sh", "-c"]:
                return CommandResult(0, phone_params, "")
            if "WindowManagerService" in argv:
                return CommandResult(0, phone_wms_occluded, "")
            return MockTransport.shell(self.transport, argv, **kwargs)

        self.device._device_info = None
        with mock.patch.object(self.transport, "shell", side_effect=shell_occluded):
            with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="TapMe"))):
                with self.assertRaises(ActionError) as ctx:
                    self.device.locator(text="TapMe", bundle_name="test.app", window_id=72).click(timeout_s=0)
                self.assertEqual(ctx.exception.result.reason, "occluded")

    def test_dispatch_phases_hitl_pre_disconnect_unknown_and_post_guard(self):
        # 1. HITL before_action -> not_sent
        hitl_dev = HarmonyDevice(self.transport, SafetyConfig(hitl_guard=True))
        hitl_dev.guard.arm(0)
        self.transport.last_input = 9999
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="Go"))):
            with self.assertRaises(ActionError) as ctx:
                hitl_dev.locator(text="Go", bundle_name="test.app").click(timeout_s=0)
            self.assertEqual(ctx.exception.result.reason, "human_intervention")
            self.assertEqual(ctx.exception.result.dispatch, "not_sent")
            self.assertTrue(ctx.exception.result.requires_user_action)

        # 2. Pre-dispatch disconnect -> not_sent
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="Go"))):
            with mock.patch(
                "harmony_use.actions.input.click",
                side_effect=CommandExecutionError("disconnect", "uinput", 1, "[Fail]need connect-key"),
            ):
                with self.assertRaises(ActionError) as ctx:
                    self.device.locator(text="Go", bundle_name="test.app").click(timeout_s=0)
                self.assertEqual(ctx.exception.result.dispatch, "not_sent")
                self.assertEqual(ctx.exception.result.reason, "transport_error")

        # 3. Mid-flight failure -> dispatch_unknown (no retry)
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="Go"))):
            with mock.patch(
                "harmony_use.actions.input.click",
                side_effect=CommandExecutionError("timed out", "uinput", None),
            ) as mock_click:
                with self.assertRaises(ActionError) as ctx:
                    self.device.locator(text="Go", bundle_name="test.app").click(timeout_s=0)
                self.assertEqual(ctx.exception.result.dispatch, "dispatch_unknown")
                self.assertEqual(ctx.exception.result.reason, "dispatch_unknown")
                self.assertEqual(mock_click.call_count, 1)

        # 4. after_action failure -> dispatched + post_guard_failed
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="Go"))):
            with mock.patch.object(self.device.guard, "after_action", side_effect=RuntimeError("mmi fail")):
                with self.assertRaises(ActionError) as ctx:
                    self.device.locator(text="Go", bundle_name="test.app").click(timeout_s=0)
                self.assertEqual(ctx.exception.result.dispatch, "dispatched")
                self.assertTrue(ctx.exception.result.post_guard_failed)
                self.assertEqual(ctx.exception.result.reason, "post_guard_failed")

    def test_dry_run_injects_zero_inputs(self):
        dry_dev = HarmonyDevice(self.transport, SafetyConfig(dry_run=True))
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="Go"))):
            res = dry_dev.locator(text="Go", bundle_name="test.app").click(timeout_s=0)
        self.assertTrue(res.ok)
        self.assertEqual(res.dispatch, "dry_run")
        self.assertFalse(res.verified)
        self.assertIsNotNone(res.next_action)
        self.assertEqual(self._inputs(), [])

    def test_device_info_failure_raises_observation_error_without_mouse_fallback(self):
        with mock.patch.object(self.device, "info", side_effect=CommandExecutionError("fail")):
            with self.assertRaises(ObservationError) as ctx:
                self.device.locator(text="Go").click(timeout_s=0)
            self.assertEqual(ctx.exception.result.reason, "transport_error")
            self.assertEqual(ctx.exception.result.dispatch, "not_sent")

    def test_wms_failure_does_not_authorize_click(self):
        real_shell = self.transport.shell
        for wms_res in (CommandResult(1, "", "unavailable"), CommandResult(0, "", "")):
            self.transport.calls.clear()

            def fail_wms(argv, **kw):
                if "WindowManagerService" in argv:
                    return wms_res
                return real_shell(argv, **kw)

            with mock.patch.object(self.transport, "shell", side_effect=fail_wms), mock.patch(
                "tests.mock_transport.LAYOUT", _layout(_node(text="A"))
            ):
                with self.assertRaises(SemanticError):
                    self.device.locator(text="A", window_id=72).click(timeout_s=0)
            self.assertEqual(self._inputs(), [])

    def test_click_rejects_fully_transparent_parent(self):
        parent = _node("Column", clickable="false", opacity="0", children=[_node(text="A")])
        with mock.patch("tests.mock_transport.LAYOUT", _layout(parent)):
            with self.assertRaises(SemanticError):
                self.device.locator(text="A").click(timeout_s=0)
        self.assertEqual(self._inputs(), [])

    def test_failure_screenshot_is_on_requested_display_across_actions(self):
        layout = _layout(_node(text="A"))
        layout["children"][0]["attributes"]["displayId"] = "1"
        with tempfile.TemporaryDirectory() as temp, mock.patch(
            "tests.mock_transport.LAYOUT", layout
        ), mock.patch.object(self.device, "screenshot", wraps=self.device.screenshot) as shot:
            with self.assertRaises(SemanticError):
                self.device.locator(text="missing", display_id=1).click(
                    timeout_s=0, failure=FailureCapture(temp, save_screenshot=True)
                )
            self.assertEqual(shot.call_args.kwargs["display_id"], 1)

            shot.reset_mock()
            with self.assertRaises(SemanticError):
                self.device.locator(text="missing", display_id=1).fill(
                    "x", timeout_s=0, failure=FailureCapture(temp, save_screenshot=True)
                )
            self.assertEqual(shot.call_args.kwargs["display_id"], 1)

            shot.reset_mock()
            rows = self.device.locator(resource_id="rows", display_id=1)
            with self.assertRaises(SemanticError):
                self.device.locator(text="missing", display_id=1).scroll_into_view(
                    container=rows, failure=FailureCapture(temp, save_screenshot=True)
                )
            self.assertEqual(shot.call_args.kwargs["display_id"], 1)

    def test_unparseable_wms_table_cannot_authorize_click(self):
        wms = "WindowName DisplayId Pid WinId\nmalformed row\nFocus window: 99\n"
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_node(text="A"))), mock.patch(
            "tests.mock_transport.WMS", wms
        ):
            with self.assertRaises(ObservationError):
                self.device.locator(text="A", window_id=72).click(timeout_s=0)
        self.assertEqual(self._inputs(), [])

    def test_header_only_wms_is_not_positive_empty_table_evidence(self):
        with mock.patch("tests.mock_transport.WMS", WMS.splitlines()[0] + "\n"), mock.patch(
            "tests.mock_transport.LAYOUT", _layout(_node(text="A"))
        ):
            with self.assertRaises(ObservationError):
                self.device.locator(text="A", window_id=72).click(timeout_s=0)
        self.assertEqual(self._inputs(), [])
