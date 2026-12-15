import unittest

from harmony_use.actions.apps import list_apps, resolve_main_ability
from harmony_use.models import CoordinateMapper, UITree
from harmony_use.perception.a11y import parse_bounds, prune_layout
from harmony_use.perception.screen import compute_scaled_size, capture_screenshot
from harmony_use.perception.device_info import (
    parse_cursor_info,
    parse_dms_displays,
    parse_last_input_times,
    parse_mmi_displays,
)
from harmony_use.perception.windows import parse_windows

from tests.fixtures import DMS, LAYOUT, MMI_C, MMI_L, WMS, WMS_MULTI_FOCUS
from tests.mock_transport import MockTransport


class PerceptionTests(unittest.TestCase):
    def test_windows_visible_hidden_merged_focus(self):
        windows = parse_windows(WMS)
        self.assertEqual(len(windows), 3)
        self.assertTrue(windows[0].visible)
        self.assertTrue(windows[0].focused)
        self.assertTrue(windows[0].highlighted)
        self.assertEqual(windows[1].rect.x, 646)
        self.assertEqual(windows[1].rect.width, 1140)
        self.assertFalse(windows[2].visible)

    def test_multi_display_all_focus_window(self):
        windows = parse_windows(WMS_MULTI_FOCUS)
        focused = {window.window_id for window in windows if window.focused}
        self.assertEqual(focused, {72, 115})

    def test_dms(self):
        displays = parse_dms_displays(DMS)
        self.assertEqual(len(displays), 2)
        self.assertEqual(
            (displays[0].width, displays[0].height, displays[0].density),
            (3120, 2080, 1.9),
        )

    def test_mmi(self):
        displays = parse_mmi_displays(MMI_C)
        self.assertEqual((displays[0].width, displays[0].height), (3120, 2080))
        cursor = parse_cursor_info(MMI_C)
        self.assertEqual(
            (cursor.x, cursor.y, cursor.window_id, cursor.pid), (1171, 898, 72, 18809)
        )
        self.assertEqual(parse_last_input_times(MMI_L)[0], 87602442343)

    def test_apps(self):
        transport = MockTransport()
        apps = list_apps(transport)
        self.assertIn("com.huawei.hmos.settings", apps)
        self.assertEqual(
            resolve_main_ability(transport, "com.huawei.hmos.settings"),
            "com.huawei.hmos.settings.MainAbility",
        )
        self.assertEqual(list_apps(transport, "demo"), ["com.example.demo"])

    def test_layout_prune_filtering_refs_and_propagation(self):
        elements, count = prune_layout(LAYOUT)
        self.assertGreaterEqual(count, 7)
        self.assertEqual([element.ref for element in elements], [1, 2, 3])
        self.assertNotIn("Column", [element.element_type for element in elements])
        self.assertNotIn("root", [element.element_type for element in elements])
        self.assertEqual(elements[0].text, "OK")
        self.assertEqual(elements[0].bundle_name, "com.example.ui")
        self.assertEqual(elements[0].window_id, 72)
        self.assertEqual(elements[1].resource_id, "name_input")
        self.assertEqual(elements[1].hint, "输入姓名")
        self.assertEqual(elements[2].text, "你好")

    def test_specific_param_probe_and_full_res_screenshot(self):
        transport = MockTransport()
        from harmony_use.perception.device_info import get_device_props

        props = get_device_props(transport)
        self.assertEqual(props["const.product.model"], "HAD-W32")
        self.assertEqual(transport.calls[0][:2], ["sh", "-c"])
        self.assertEqual(compute_scaled_size(3120, 2080, None), (3120, 2080))
        shot = capture_screenshot(transport, physical_size=(3120, 2080), max_width=None)
        self.assertEqual((shot.width, shot.height), (3120, 2080))
        snapshot = next(
            command for command in transport.calls if command[0] == "snapshot_display"
        )
        self.assertNotIn("-w", snapshot)

    def test_actionable_duplicate_regions_prefer_resourceful_child(self):
        raw = {
            "attributes": {
                "type": "Row",
                "bounds": "[1,1][100,50]",
                "visible": "true",
                "enabled": "true",
                "clickable": "true",
            },
            "children": [
                {
                    "attributes": {
                        "type": "Flex",
                        "bounds": "[1,1][100,50]",
                        "visible": "true",
                        "enabled": "true",
                        "clickable": "true",
                        "id": "meaningful_action",
                    },
                    "children": [],
                }
            ],
        }
        elements, _count = prune_layout(raw)
        self.assertEqual(len(elements), 1)
        self.assertEqual(elements[0].element_type, "Flex")
        self.assertEqual(elements[0].resource_id, "meaningful_action")

    def test_window_focus_does_not_make_layout_wrappers_interactive(self):
        raw = {
            "attributes": {
                "type": "Column",
                "bounds": "[0,0][100,100]",
                "visible": "true",
                "enabled": "true",
                "focused": "true",
            },
            "children": [
                {
                    "attributes": {
                        "type": "TextInput",
                        "bounds": "[1,1][90,40]",
                        "visible": "true",
                        "enabled": "true",
                        "focused": "true",
                    },
                    "children": [],
                }
            ],
        }
        elements, _count = prune_layout(raw)
        self.assertEqual(len(elements), 1)
        self.assertEqual(elements[0].element_type, "TextInput")

    def test_layout_deduplicates_nested_identical_wrappers(self):
        duplicated = {
            "attributes": {
                "type": "Text",
                "text": "same",
                "bounds": "[1,1][100,50]",
                "visible": "true",
                "enabled": "true",
            },
            "children": [
                {
                    "attributes": {
                        "type": "Text",
                        "text": "same",
                        "bounds": "[1,1][100,50]",
                        "visible": "true",
                        "enabled": "true",
                    },
                    "children": [],
                }
            ],
        }
        elements, _count = prune_layout(duplicated)
        self.assertEqual(len(elements), 1)

    def test_tree_find_compact_and_bounds(self):
        elements, _count = prune_layout(LAYOUT)
        tree = UITree(elements, window_bundle="com.example.ui", raw_node_count=7)
        self.assertEqual(tree.find(text="OK", exact=True)[0].element_type, "Button")
        self.assertEqual(tree.find(text="输入姓名")[0].element_type, "TextInput")
        compact = tree.to_compact_text()
        self.assertTrue(compact.startswith("Window: com.example.ui"))
        self.assertIn("hint='输入姓名'", compact)
        self.assertIn("clickable", compact)
        self.assertIn("[1]", compact)
        self.assertEqual(parse_bounds("[1,2][5,8]").width, 4)

    def test_mapper(self):
        mapper = CoordinateMapper(3000, 2000, 1500, 1000)
        self.assertEqual(mapper.to_physical(750, 500), (1500, 1000))
        self.assertEqual(mapper.to_logical(1500, 1000), (750, 500))
        self.assertEqual(mapper.to_physical(9999, 9999), (2999, 1999))

    def test_compact_text_truncation_header_and_multiwindow_grouping(self):
        from harmony_use.models import Rect, UIElement
        from harmony_use.perception.windows import resolve_window_bundle
        from harmony_use.transport.base import CommandResult
        from tests.mock_transport import MockTransport

        single = [
            UIElement(1, "Button", "OK", "", "", "", Rect(1, 1, 20, 20), True, False, False, True, False, False, False, False, bundle_name="com.app.a", window_id=10),
            UIElement(2, "Button", "Cancel", "", "", "", Rect(30, 1, 20, 20), True, False, False, True, False, False, False, False, bundle_name="com.app.a", window_id=10),
        ]
        # Simulate dump_ui_tree already slicing elements to max_elements while preserving total_elements
        sliced_tree = UITree(single[:1], window_bundle="com.app.a", raw_node_count=12, total_elements=2)
        compact_single = sliced_tree.to_compact_text(1)
        self.assertIn("1/2 compact, 12 raw nodes, truncated", compact_single)
        self.assertIn("... truncated at 1 of 2 compact elements (12 raw); raise --max-elements (or use 0 for unlimited)", compact_single)
        self.assertNotIn("--- Window", compact_single)

        multi = [
            UIElement(1, "Button", "A", "", "", "", Rect(1, 1, 20, 20), True, False, False, True, False, False, False, False, bundle_name="com.app.a", window_id=10),
            UIElement(2, "Button", "B", "", "", "", Rect(30, 1, 20, 20), True, False, False, True, False, False, False, False, bundle_name="com.app.b", window_id=20),
        ]
        compact_multi = UITree(multi, window_bundle="", raw_node_count=20, total_elements=2).to_compact_text()
        self.assertIn("--- Window 10: com.app.a ---", compact_multi)
        self.assertIn("--- Window 20: com.app.b ---", compact_multi)
        self.assertNotIn("truncated", compact_multi)

        t = MockTransport()
        t.shell = lambda argv, **kw: CommandResult(0, "com.huawei.hmos.browser:render \n", "")
        self.assertEqual(resolve_window_bundle(t, 1234), "com.huawei.hmos.browser")
        t.shell = lambda argv, **kw: CommandResult(0, "/system/bin/sh\n", "")
        self.assertIsNone(resolve_window_bundle(t, 1234))
        self.assertIsNone(resolve_window_bundle(t, 0))


if __name__ == "__main__":
    unittest.main()
