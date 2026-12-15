"""Unit tests for combined same-display observe and atomic ref/mapper publishing."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harmony_use.cli import main
from harmony_use.device import HarmonyDevice
from harmony_use.errors import ObservationError, ValidationError
from harmony_use.mcp.server import MCPServer
from harmony_use.models import Rect, WindowInfo
from tests.mock_transport import MockTransport


def _btn(label, x=100):
    return {
        "attributes": {
            "type": "Button",
            "text": label,
            "clickable": "true",
            "enabled": "true",
            "bounds": f"[{x},100][{x + 120},160]",
        },
        "children": [],
    }


def _layout(*children):
    return {
        "attributes": {
            "type": "root",
            "bundleName": "test.app",
            "hostWindowId": "72",
            "displayId": "0",
            "bounds": "[0,0][1000,1000]",
        },
        "children": list(children),
    }


class ObserveTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()
        self.device = HarmonyDevice(self.transport)

    def test_truncation_and_to_compact_text_none(self):
        with mock.patch(
            "tests.mock_transport.LAYOUT",
            _layout(_btn("A", 10), _btn("B", 200), _btn("C", 400)),
        ):
            t_under = self.device.ui_tree(max_elements=4)
            self.assertFalse(t_under.truncated)
            self.assertEqual(t_under.total_elements, 3)

            t_exact = self.device.ui_tree(max_elements=3)
            self.assertFalse(t_exact.truncated)
            self.assertEqual(t_exact.total_elements, 3)

            t_over = self.device.ui_tree(max_elements=2)
            self.assertTrue(t_over.truncated)
            self.assertEqual(t_over.total_elements, 3)
            self.assertIn("Button", t_over.to_compact_text(None))

    def test_inconsistent_observation_preserves_old_ref_scope_and_mapper(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_btn("Init"))):
            orig_tree = self.device.ui_tree(bundle_name="orig.app")
            orig_shot = self.device.screenshot(display_id=0)
        orig_scope = dict(self.device._last_ui_scope)

        w_before = [
            WindowInfo("app0", 0, 10, 72, 1, 1, 10, Rect(0, 0, 1000, 1000), True, focused=True),
        ]
        w_after = [
            WindowInfo("app1", 0, 20, 99, 1, 1, 20, Rect(0, 0, 1000, 1000), True, focused=True),
        ]
        with mock.patch.object(self.device, "windows", side_effect=[w_before, w_after]):
            with mock.patch("tests.mock_transport.LAYOUT", _layout(_btn("New"))):
                with self.assertRaises(ObservationError) as ctx:
                    self.device.observe(include_screenshot=True)
                self.assertEqual(ctx.exception.result.reason, "inconsistent_observation")

        self.assertIs(self.device._last_ui_tree, orig_tree)
        self.assertEqual(self.device._last_ui_scope, orig_scope)
        self.assertIs(self.device._last_mappers[0], orig_shot.mapper)

    def test_multi_focus_ambiguous_and_cross_display_ignored(self):
        w_multi = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 500, 500), True, focused=True),
            WindowInfo("b", 0, 11, 73, 1, 1, 11, Rect(500, 0, 500, 500), True, focused=True),
            WindowInfo("ext", 1, 12, 88, 1, 1, 10, Rect(0, 0, 500, 500), True, focused=True),
        ]
        w_multi_after = [
            WindowInfo("a", 0, 10, 72, 1, 1, 10, Rect(0, 0, 500, 500), True, focused=True),
            WindowInfo("b", 0, 11, 73, 1, 1, 11, Rect(500, 0, 500, 500), True, focused=True),
            WindowInfo("ext2", 1, 13, 89, 1, 1, 10, Rect(0, 0, 500, 500), True, focused=True),
        ]
        with mock.patch.object(self.device, "windows", side_effect=[w_multi, w_multi_after]):
            with mock.patch("tests.mock_transport.LAYOUT", _layout(_btn("OK"))):
                with mock.patch.dict(sys.modules, {"PIL": None}):
                    res = self.device.observe(include_screenshot=False)
        self.assertTrue(res.ok)
        self.assertTrue(res.ambiguous_focus)
        self.assertEqual(res.focused_window_ids, [72, 73])
        self.assertIsNone(res.screenshot_meta)

    def test_invalid_params_and_cli_screenshot_out_pairing(self):
        for bad in (
            {"max_width": 0},
            {"max_width": True},
            {"max_elements": 0},
            {"max_elements": False},
            {"display_id": -1},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.device.observe(**bad)

        with mock.patch("harmony_use.cli.connect", return_value=self.device):
            self.assertEqual(main(["observe", "--include-screenshot", "--json"]), 2)
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(
                    main(["observe", "--out", str(Path(tmp) / "a.jpg"), "--json"]), 2
                )

    def test_mcp_observe_then_wait_then_click_ref_after_reorder(self):
        server = MCPServer(self.device)
        lay1 = _layout(_btn("Target", x=100), _btn("Other", x=400))
        with mock.patch("tests.mock_transport.LAYOUT", lay1):
            obs = server.handle(
                {
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "observe", "arguments": {"include_screenshot": True}},
                }
            )["result"]
            self.assertFalse(obs["isError"])
            self.assertEqual(obs["content"][0]["type"], "image")
            dumps_after_obs = len([c for c in self.transport.calls if "dumpLayout" in c])
            self.assertEqual(dumps_after_obs, 1)

            # Internal wait_for does NOT rebind refs
            wres = server.handle(
                {
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "wait_for_element",
                        "arguments": {"locator": {"text": "Target", "bundle_name": "test.app"}, "timeout_s": 0},
                    },
                }
            )["result"]
            self.assertFalse(wres["isError"])

        # Layout reorders: Other moves to ref 1 position, Target moves to x=700!
        lay2 = _layout(_btn("Other", x=100), _btn("Target", x=700))
        with mock.patch("tests.mock_transport.LAYOUT", lay2):
            cres = server.handle(
                {
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "click_element", "arguments": {"ref": 1}},
                }
            )["result"]
            self.assertFalse(cres["isError"])
            payload = json.loads(cres["content"][0]["text"])
            self.assertEqual(payload["detail"]["x"], 760)

    def test_scope_mismatch_and_shell_only_cannot_publish_refs(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_btn("A"))):
            old = self.device.ui_tree(bundle_name="test.app")
            old_scope = dict(self.device._last_ui_scope)
            self.transport.calls.clear()
            with self.assertRaises(ObservationError) as ctx:
                self.device.observe(bundle_name="other.app", window_id=999)
            self.assertEqual(ctx.exception.result.reason, "scope_mismatch")
            self.assertIs(self.device._last_ui_tree, old)
            self.assertEqual(self.device._last_ui_scope, old_scope)
            self.assertEqual(
                len([c for c in self.transport.calls if "dumpLayout" in c]), 1
            )

        shell_only = {
            "attributes": {
                "type": "",
                "bounds": "[0,0][0,0]",
                "opacity": "",
                "hostWindowId": "",
                "displayId": "",
            },
            "children": [],
        }
        with mock.patch("tests.mock_transport.LAYOUT", shell_only):
            with self.assertRaises(ObservationError) as ctx2:
                self.device.observe(bundle_name="test.app", window_id=72)
            self.assertEqual(ctx2.exception.result.reason, "scope_not_ready")
            self.assertIs(self.device._last_ui_tree, old)

        # Valid floating window (no WMS row, but present in layout) succeeds with single dumpLayout
        self.transport.calls.clear()
        with mock.patch("tests.mock_transport.LAYOUT", _layout(_btn("Float"))):
            res = self.device.observe(bundle_name="test.app", window_id=72)
        self.assertTrue(res.ok)
        self.assertEqual(len([c for c in self.transport.calls if "dumpLayout" in c]), 1)

    def test_scoped_observe_does_not_publish_outside_window(self):
        raw = {
            "attributes": {
                "type": "root",
                "bundleName": "other.app",
                "hostWindowId": "115",
                "displayId": "0",
                "bounds": "[0,0][1000,1000]",
            },
            "children": [
                _btn("OUTSIDE"),
                {
                    "attributes": {
                        "type": "root",
                        "bundleName": "test.app",
                        "hostWindowId": "72",
                        "displayId": "0",
                        "bounds": "[0,0][1000,1000]",
                    },
                    "children": [_btn("WANTED")],
                },
            ],
        }
        with mock.patch("tests.mock_transport.LAYOUT", raw):
            res = self.device.observe(bundle_name="test.app", window_id=72, max_elements=1)
        self.assertTrue(res.ok)
        self.assertEqual(len(res.ui_tree.elements), 1)
        self.assertTrue(all(e.window_id == 72 for e in res.ui_tree.elements), res.compact_text)
        self.assertNotIn("OUTSIDE", res.compact_text)
        self.assertIn("WANTED", res.compact_text)

    def test_window_only_scope_uses_correct_compact_header(self):
        raw = {
            "attributes": {
                "type": "root",
                "bundleName": "other.app",
                "hostWindowId": "115",
                "displayId": "0",
                "bounds": "[0,0][1000,1000]",
            },
            "children": [
                _btn("outside"),
                {
                    "attributes": {
                        "type": "root",
                        "bundleName": "test.app",
                        "hostWindowId": "72",
                        "displayId": "0",
                        "bounds": "[0,0][1000,1000]",
                    },
                    "children": [_btn("wanted")],
                },
            ],
        }
        with mock.patch("tests.mock_transport.LAYOUT", raw):
            res = self.device.observe(window_id=72, max_elements=1)
        self.assertEqual([e.bundle_name for e in res.ui_tree.elements], ["test.app"])
        self.assertNotIn("other.app", res.compact_text)
