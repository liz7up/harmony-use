"""Unit tests for container-scoped Locator.scroll_into_view."""

import unittest
from unittest import mock

from harmony_use import HarmonyDevice, Rect, WindowInfo
from harmony_use.errors import ActionError, CommandExecutionError, SemanticError, ValidationError
from harmony_use.models import SafetyConfig
from tests.mock_transport import MockTransport


def _item(name, y1, y2, *, list_idx=0):
    return {
        "attributes": {
            "type": "ListItem",
            "bounds": f"[50,{y1}][450,{y2}]",
            "visible": "true",
            "enabled": "true",
            "clickable": "true",
            "accessibilityId": f"item_{name}",
        },
        "children": [
            {
                "attributes": {
                    "type": "Text",
                    "text": name,
                    "bounds": f"[60,{y1 + 5}][400,{y2 - 5}]",
                    "visible": "true",
                    "enabled": "true",
                },
                "children": [],
            }
        ],
    }


def _list_layout(*items, list_bounds="[40,100][460,700]", extra_children=()):
    list_node = {
        "attributes": {
            "type": "List",
            "id": "rows",
            "bounds": list_bounds,
            "visible": "true",
            "enabled": "true",
            "scrollable": "true",
            "clip": "true",
        },
        "children": list(items),
    }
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
                "children": [list_node, *extra_children],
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


class LocatorScrollTests(unittest.TestCase):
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

    def test_pre_io_validation_rejects_bad_args_and_scope_mismatch(self):
        rows = self.device.locator(resource_id="rows", scrollable=True, bundle_name="test.app")
        target = self.device.locator(text="Item 10", bundle_name="test.app")
        other_bundle = self.device.locator(text="Item 10", bundle_name="other.app")

        with self.assertRaises(ValidationError):
            other_bundle.scroll_into_view(container=rows)
        with self.assertRaises(ValidationError):
            target.scroll_into_view(container=rows, direction="left")
        with self.assertRaises(ValidationError):
            target.scroll_into_view(container=rows, method="bad")
        with self.assertRaises(ValidationError):
            target.scroll_into_view(container=rows, max_steps=0)
        with self.assertRaises(ValidationError):
            target.scroll_into_view(container=rows, timeout_s=0)
        with self.assertRaises(ValidationError):
            target.scroll_into_view(container=rows, wheel_amount=30, swipe_ratio=0.5)
        with self.assertRaises(ValidationError):
            target.scroll_into_view(container=rows, method="swipe", wheel_amount=30)
        self.assertEqual(self.transport.calls, [])

    def test_step_zero_hit_ignores_half_clipped_and_nested_or_sibling(self):
        rows = self.device.locator(resource_id="rows", scrollable=True, bundle_name="test.app")
        target = self.device.locator(text="Target", exact=True, bundle_name="test.app")

        # 1. Sibling outside container does not count -> dry_run gives next_action
        sibling = {"attributes": {"type": "Text", "text": "Target", "bounds": "[600,200][700,250]", "visible": "true", "enabled": "true"}, "children": []}
        dry_dev = HarmonyDevice(self.transport, SafetyConfig(dry_run=True))
        dry_rows = dry_dev.locator(resource_id="rows", scrollable=True, bundle_name="test.app")
        dry_target = dry_dev.locator(text="Target", exact=True, bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", _list_layout(_item("A", 120, 200), extra_children=(sibling,))):
            res = dry_target.scroll_into_view(container=dry_rows)
        self.assertTrue(res.ok)
        self.assertFalse(res.found)
        self.assertEqual(res.dispatch, "dry_run")
        self.assertIsNotNone(res.next_action)
        self.assertEqual(self._inputs(), [])

        # 2. Target inside container and centered -> step 0 hit
        with mock.patch("tests.mock_transport.LAYOUT", _list_layout(_item("Target", 200, 280))):
            res2 = target.scroll_into_view(container=rows)
        self.assertTrue(res2.ok)
        self.assertTrue(res2.found)
        self.assertEqual(res2.steps, 0)
        self.assertEqual(self._inputs(), [])

        # 3. Nested scrollable list inside container must not hijack ownership
        nested = {
            "attributes": {
                "type": "List",
                "bounds": "[50,120][440,500]",
                "visible": "true",
                "enabled": "true",
                "scrollable": "true",
            },
            "children": [_item("Target", 200, 280)],
        }
        dry_nested = _list_layout(nested)
        with mock.patch("tests.mock_transport.LAYOUT", dry_nested):
            res3 = dry_target.scroll_into_view(container=dry_rows)
        self.assertFalse(res3.found)

    def test_last_step_hit_skips_half_clipped_and_stops_cleanly(self):
        rows = self.device.locator(resource_id="rows", scrollable=True, bundle_name="test.app")
        target = self.device.locator(text="Item 15", exact=True, bundle_name="test.app")

        # Step 0: Item 15 is half-clipped at y=[690, 770] (center 730 > 700)
        f0 = _list_layout(_item("Item 00", 120, 200), _item("Item 15", 690, 770))
        # After step 1: stabilized with Item 00 & Item 15 centered
        f1 = _list_layout(_item("Item 00", 100, 180), _item("Item 15", 500, 580))

        frames = [f0, f1, f1]
        idx = {"i": 0}

        def next_frame(*a, **kw):
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_frame):
            res = target.scroll_into_view(
                container=rows,
                method="swipe",
                max_steps=1,
                timeout_s=30.0,
                _clock=self.clock,
                _sleep=self.clock.sleep,
            )
        self.assertTrue(res.ok)
        self.assertTrue(res.found)
        self.assertEqual(res.steps, 1)
        self.assertEqual(len(self._inputs()), 1)

    def test_no_progress_with_bounce_and_coverage_unknown_and_cycle(self):
        rows = self.device.locator(resource_id="rows", scrollable=True, bundle_name="test.app")
        target = self.device.locator(text="Missing", exact=True, bundle_name="test.app")

        # 1. Two consecutive no_progress steps (<=2px bounce)
        b0 = _list_layout(_item("Item 00", 120, 200), _item("Item 01", 210, 290))
        b1 = _list_layout(_item("Item 00", 121, 201), _item("Item 01", 211, 291))
        frames = [b0, b1, b1, b0, b0]
        idx = {"i": 0}

        def next_b(*a, **kw):
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_b):
            res = target.scroll_into_view(
                container=rows, method="wheel", max_steps=5, _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertFalse(res.ok)
        self.assertFalse(res.found)
        self.assertEqual(res.reason, "no_progress")
        self.assertEqual(res.steps, 2)

        # 2. Coverage unknown when zero overlap between pre and post rows
        s0 = _list_layout(_item("Item 00", 120, 200))
        s1 = _list_layout(_item("Item 20", 120, 200))
        frames2 = [s0, s1, s1]
        idx2 = {"i": 0}

        def next_s(*a, **kw):
            f = frames2[min(idx2["i"], len(frames2) - 1)]
            idx2["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_s):
            res2 = target.scroll_into_view(
                container=rows, method="wheel", max_steps=5, _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertFalse(res2.ok)
        self.assertEqual(res2.reason, "coverage_unknown")

        # 3. Cycle detected: state A -> B -> A
        c_a = _list_layout(_item("Item 00", 120, 200), _item("Item 01", 210, 290))
        c_b = _list_layout(_item("Item 01", 120, 200), _item("Item 02", 210, 290))
        frames3 = [c_a, c_b, c_b, c_a, c_a]
        idx3 = {"i": 0}

        def next_c(*a, **kw):
            f = frames3[min(idx3["i"], len(frames3) - 1)]
            idx3["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_c):
            res3 = target.scroll_into_view(
                container=rows, method="wheel", max_steps=5, _clock=self.clock, _sleep=self.clock.sleep
            )
        self.assertFalse(res3.ok)
        self.assertEqual(res3.reason, "cycle_detected")

    def test_container_lost_short_container_and_hitl(self):
        rows = self.device.locator(resource_id="rows", scrollable=True, bundle_name="test.app")
        target = self.device.locator(text="Missing", exact=True, bundle_name="test.app")

        # Short container (<40px height) -> out_of_bounds for swipe
        with mock.patch("tests.mock_transport.LAYOUT", _list_layout(list_bounds="[40,100][460,120]")):
            with self.assertRaises(ActionError) as ctx:
                target.scroll_into_view(container=rows, method="swipe")
            self.assertEqual(ctx.exception.result.reason, "out_of_bounds")

        # Container lost after step 1
        f0 = _list_layout(_item("Item 00", 120, 200))
        empty_root = _list_layout()
        empty_root["children"][0]["children"] = []
        frames = [f0, empty_root]
        idx = {"i": 0}

        def next_l(*a, **kw):
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f

        with mock.patch("harmony_use.perception.a11y.json.load", side_effect=next_l):
            with self.assertRaises(ActionError) as ctx:
                target.scroll_into_view(
                    container=rows, method="wheel", _clock=self.clock, _sleep=self.clock.sleep
                )
            self.assertEqual(ctx.exception.result.reason, "container_lost")

    def test_scroll_second_send_disconnect_keeps_first_step_and_pid_change_fails(self):
        shell = self.transport.shell

        def broken(argv, **kw):
            if argv[0] == "uinput" and self._inputs():
                raise CommandExecutionError("gone", returncode=1, stdout="[Fail]target not found")
            return shell(argv, **kw)

        with mock.patch("tests.mock_transport.LAYOUT", _list_layout(_item("a", 180, 230))), mock.patch.object(
            self.transport, "shell", side_effect=broken
        ):
            with self.assertRaises(SemanticError) as ctx:
                self.device.locator(text="b").scroll_into_view(
                    container=self.device.locator(resource_id="rows"),
                    max_steps=3,
                    _clock=self.clock,
                    _sleep=self.clock.sleep,
                )
        self.assertEqual(len(self._inputs()), 1)
        self.assertEqual((ctx.exception.result.steps, ctx.exception.result.dispatch), (1, "dispatched"))

        # PID change on reused window_id cannot verify
        self.transport.calls.clear()
        w10 = [WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True)]
        w12 = [WindowInfo("a", 0, 12, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True)]
        first = _list_layout(_item("a", 180, 230))
        other = _list_layout(_item("b", 180, 230))
        with mock.patch.object(
            self.device, "windows", side_effect=lambda **kw: w12 if self._inputs() else w10
        ), mock.patch("harmony_use.perception.a11y.json.load", side_effect=lambda *a, **kw: other if self._inputs() else first):
            with self.assertRaises(ActionError) as ctx2:
                self.device.locator(text="b").scroll_into_view(
                    container=self.device.locator(resource_id="rows"),
                    max_steps=1,
                    _clock=self.clock,
                    _sleep=self.clock.sleep,
                )
        self.assertEqual(ctx2.exception.result.reason, "container_lost")

    def test_scroll_hitl_before_first_step_sends_zero_inputs(self):
        self.transport.calls.clear()
        f0 = _list_layout(_item("Item 00", 120, 200))
        hitl_dev = HarmonyDevice(self.transport, SafetyConfig(hitl_guard=True))
        hitl_dev.guard.arm(0)
        self.transport.last_input = 9999
        h_rows = hitl_dev.locator(resource_id="rows", scrollable=True, bundle_name="test.app")
        h_target = hitl_dev.locator(text="Missing", exact=True, bundle_name="test.app")
        with mock.patch("tests.mock_transport.LAYOUT", f0):
            with self.assertRaises(ActionError) as ctx:
                h_target.scroll_into_view(container=h_rows)
            self.assertEqual(ctx.exception.result.reason, "human_intervention")
            self.assertTrue(ctx.exception.result.requires_user_action)
            self.assertEqual(ctx.exception.result.steps, 0)
            self.assertEqual(ctx.exception.result.dispatch, "not_sent")
            self.assertEqual(self._inputs(), [])

    def test_scroll_transport_failure_keeps_steps_and_dispatch(self):
        rows = self.device.locator(resource_id="rows")
        real_recv = self.transport.recv_file
        attempts = 0

        def flaky(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise CommandExecutionError("lost", returncode=1)
            return real_recv(*args, **kwargs)

        with mock.patch("tests.mock_transport.LAYOUT", _list_layout(_item("a", 180, 230))), mock.patch.object(
            self.transport, "recv_file", side_effect=flaky
        ):
            with self.assertRaises(SemanticError) as ctx:
                self.device.locator(text="b").scroll_into_view(
                    container=rows, _clock=self.clock, _sleep=self.clock.sleep
                )
        self.assertEqual((ctx.exception.result.steps, ctx.exception.result.dispatch), (1, "dispatched"))

    def test_scroll_does_not_verify_transparent_target(self):
        row = _item("B", 180, 230)
        row["children"][0]["attributes"]["opacity"] = "0"
        d = HarmonyDevice(self.transport, safety=SafetyConfig(dry_run=True))
        with mock.patch("tests.mock_transport.LAYOUT", _list_layout(row)):
            r = d.locator(text="B").scroll_into_view(container=d.locator(resource_id="rows"))
        self.assertFalse(r.found and r.verified)

    def test_swipe_avoids_occluded_start_point_and_rejects_fully_occluded_dry_run(self):
        windows = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(0, 500, 1000, 300), True, focused=True),
        ]
        d = HarmonyDevice(self.transport, safety=SafetyConfig(dry_run=True))
        with mock.patch.object(d, "windows", return_value=windows), mock.patch(
            "tests.mock_transport.LAYOUT", _list_layout(_item("a", 180, 230))
        ):
            r = d.locator(text="b").scroll_into_view(
                container=d.locator(resource_id="rows"), method="swipe"
            )
            if r.next_action:
                self.assertLess(r.next_action["y1"], 500, r.next_action)
                self.assertLess(r.next_action["y2"], 500, r.next_action)

        full_cover = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True),
            WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(0, 0, 1000, 1000), True, focused=True),
        ]
        with mock.patch.object(d, "windows", return_value=full_cover), mock.patch(
            "tests.mock_transport.LAYOUT", _list_layout(_item("a", 180, 230))
        ):
            with self.assertRaises(ActionError) as ctx:
                d.locator(text="b").scroll_into_view(
                    container=d.locator(resource_id="rows"), method="swipe"
                )
            self.assertEqual(ctx.exception.result.reason, "occluded")

    def test_same_display_scroll_cannot_switch_to_another_list_window(self):
        first = _list_layout(_item("a", 180, 230))
        other = _list_layout(_item("b", 180, 230))
        other["children"][0]["attributes"].update(hostWindowId="99", bundleName="other.app")
        first_window = WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True)
        other_window = WindowInfo("b", 0, 11, 99, 1, 1, 20, Rect(0, 0, 1000, 1000), True, focused=True)
        with mock.patch.object(
            self.device, "windows", side_effect=[[first_window], [other_window], [other_window]]
        ), mock.patch("harmony_use.perception.a11y.json.load", side_effect=[first, other, other]):
            with self.assertRaises(ActionError) as ctx:
                self.device.locator(text="b").scroll_into_view(
                    container=self.device.locator(element_type="List"),
                    max_steps=1,
                    _clock=self.clock,
                    _sleep=self.clock.sleep,
                )
            self.assertEqual(ctx.exception.result.reason, "container_lost")
