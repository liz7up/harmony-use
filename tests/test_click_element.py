"""Element references belong to the layout shown to the caller."""

import json
import unittest
from unittest import mock

from harmony_use.device import HarmonyDevice
from harmony_use.errors import ElementNotFoundError, ValidationError
from harmony_use.mcp.server import MCPServer
from harmony_use.models import SafetyConfig
from tests.mock_transport import MockTransport


def button(label="OK", key="confirm", x=100, **attrs):
    return {
        "attributes": {
            "type": "Button",
            "clickable": "true",
            "id": key,
            "text": label,
            "bounds": f"[{x},100][{x + 200},180]",
            **attrs,
        }
    }


def layout(*children):
    return {
        "attributes": {"type": "root", "bundleName": "test.app", "hostWindowId": "72"},
        "children": list(children),
    }


class ElementClickTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()
        self.device = HarmonyDevice(self.transport)
        self.layout = layout(button())
        patch = mock.patch("tests.mock_transport.LAYOUT", self.layout)
        patch.start()
        self.addCleanup(patch.stop)

    def inputs(self):
        return [
            c
            for c in self.transport.calls
            if c[0] == "uinput" or c[:2] == ["uitest", "uiInput"]
        ]

    def test_text_search_always_uses_fresh_bounds(self):
        self.device.ui_tree()
        for left in (400, 800):
            self.layout["children"] = [button(x=left)]
            result = self.device.click_element(text="OK", exact=True)
            self.assertEqual(result.detail["x"], left + 100)
        self.assertEqual(
            [c[5:7] for c in self.inputs()], [["500", "140"], ["900", "140"]]
        )

    def test_ref_survives_reorder_and_retains_scope_without_rebinding(self):
        original = self.device.ui_tree(
            display_id=1,
            window_id=72,
            bundle_name="test.app",
            max_elements=1,
            merge_windows=False,
        )
        self.layout["children"] = [button("Cancel", "cancel"), button(x=400)]
        self.device.ui_tree(update_refs=False)
        for _ in range(2):
            self.device.click_element(ref=original.elements[0].ref)
            query = next(c for c in reversed(self.transport.calls) if "dumpLayout" in c)
            self.assertEqual(
                query[-8:], ["-b", "test.app", "-w", "72", "-d", "1", "-m", "false"]
            )
        self.assertEqual(
            [c[2:7] for c in self.inputs()], [["1", "-M", "-m", "500", "140"]] * 2
        )

    def test_ref_rejects_replacement_removal_and_duplicates_even_on_retry(self):
        self.device.ui_tree(max_elements=1)
        for children in (
            [],
            [button("Delete")],
            [button(key="delete")],
            [button(hostWindowId="99")],
            [button(bundleName="another.app")],
            [button(), button(x=400)],
            [button(enabled="false")],
        ):
            self.layout["children"] = children
            with (
                self.subTest(children=children),
                self.assertRaises(ElementNotFoundError),
            ):
                self.device.click_element(ref=1)
        self.assertEqual(self.inputs(), [])

    def test_ambiguous_source_or_fresh_text_stops_before_click(self):
        self.layout["children"].append(button(x=400))
        self.device.ui_tree()
        with self.assertRaisesRegex(ElementNotFoundError, "ambiguous"):
            self.device.click_element(text="OK")
        self.layout["children"].pop(0)
        with self.assertRaisesRegex(ElementNotFoundError, "ambiguous"):
            self.device.click_element(ref=1)
        self.assertEqual(self.inputs(), [])

    def test_explicit_display_zero_never_reuses_display_one(self):
        self.device.ui_tree(display_id=1)
        with self.assertRaisesRegex(ElementNotFoundError, "display 1"):
            self.device.click_element(ref=1, display_id=0)
        self.device.click_element(text="OK", display_id=0)
        self.assertEqual([c[2] for c in self.inputs()], ["0"])

    def test_invalid_selectors_never_inject(self):
        for args in (
            {},
            {"text": " "},
            {"ref": 1, "text": "OK"},
            {"ref": True},
            {"ref": 0},
        ):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                self.device.click_element(**args)
        self.assertEqual(self.inputs(), [])

    def test_current_layout_can_still_be_behind_another_window(self):
        self.layout["attributes"]["hostWindowId"] = "115"
        self.layout["children"][0]["attributes"]["bounds"] = "[700,300][800,400]"
        self.device.ui_tree(window_id=115)
        with self.assertRaisesRegex(ElementNotFoundError, "occluded by window 72"):
            self.device.click_element(ref=1)
        self.assertEqual(self.inputs(), [])

    def test_text_lookup_rejects_ignored_window_or_bundle_filter(self):
        self.device.ui_tree(window_id=72, bundle_name="test.app")
        for attrs in ({"hostWindowId": "90"}, {"bundleName": "other"}):
            self.layout["children"] = [button(**attrs)]
            with self.assertRaisesRegex(ElementNotFoundError, "outside"):
                self.device.click_element(text="OK")
        self.assertEqual(self.inputs(), [])

    def test_missing_ref_and_unlabeled_controls_never_fall_back_to_position(self):
        self.layout["children"] = [button("", "")]
        self.device.ui_tree()
        for ref in (1, 2):
            with self.assertRaises(ElementNotFoundError):
                self.device.click_element(ref=ref)
        self.assertEqual(self.inputs(), [])

    def test_dry_run_refreshes_text_and_keeps_the_original_ref(self):
        device = HarmonyDevice(self.transport, SafetyConfig(dry_run=True))
        device.ui_tree()
        self.layout["children"] = [button("Next", "next"), button(x=400)]
        self.assertEqual(device.click_element(text="Next").detail["x"], 200)
        result = device.click_element(ref=1)
        self.assertTrue(result.detail["dry_run"])
        self.assertEqual(result.detail["x"], 500)
        self.assertEqual(self.inputs(), [])

    def test_mcp_ref_is_bound_to_the_observation(self):
        server = MCPServer(self.device)

        def call(name, **args):
            return server.handle(
                {
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": args},
                }
            )["result"]

        self.assertFalse(call("get_ui_tree", display_id=1)["isError"])
        self.layout["children"] = [button("Other", "other"), button(x=400)]
        payload = json.loads(call("click_element", ref=1)["content"][0]["text"])
        self.assertEqual(payload["detail"]["x"], 500)
        self.assertEqual(payload["detail"]["display_id"], 1)
        self.layout["children"].pop()
        self.assertTrue(call("click_element", ref=1)["isError"])
        self.assertEqual(len(self.inputs()), 1)
