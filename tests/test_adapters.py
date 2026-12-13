import unittest

from harmony_use.adapters import (
    AnthropicComputerAdapter,
    OpenAICUAAdapter,
    normalize_external_combo,
    normalize_external_key,
)
from harmony_use.device import HarmonyDevice

from tests.vision_helpers import ValidImageTransport

try:
    import PIL  # noqa: F401

    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.transport = ValidImageTransport()
        self.device = HarmonyDevice(self.transport)
        self.device.screenshot(max_width=1280)

    def test_normalize_external_keys(self):
        self.assertEqual(normalize_external_key("Return"), "enter")
        self.assertEqual(normalize_external_key("BackSpace"), "backspace")
        self.assertEqual(normalize_external_key("Control_L"), "ctrl")
        self.assertEqual(normalize_external_key("ARROWUP"), "up")
        self.assertEqual(normalize_external_key("Home"), "move_home")
        self.assertEqual(
            normalize_external_combo("CTRL+ALT+Delete"), ["ctrl", "alt", "delete"]
        )
        self.assertEqual(normalize_external_combo(["F5", "ESC"]), ["f5", "esc"])
        self.assertEqual(normalize_external_combo("+"), ["+"])
        self.assertEqual(normalize_external_combo("ctrl++"), ["ctrl", "+"])

    def test_anthropic_tool_definition_and_actions(self):
        adapter = AnthropicComputerAdapter(self.device, max_width=1280)
        definition = adapter.tool_definition()
        self.assertEqual(definition["type"], "computer_20251124")
        self.assertEqual(definition["display_width_px"], 1280)
        cases = [
            {"action": "left_click", "coordinate": [100, 100]},
            {"action": "right_click", "coordinate": [100, 100]},
            {"action": "middle_click", "coordinate": [100, 100]},
            {"action": "double_click", "coordinate": [100, 100]},
            {"action": "triple_click", "coordinate": [100, 100]},
            {"action": "mouse_move", "coordinate": [100, 100]},
            {
                "action": "left_click_drag",
                "start_coordinate": [1, 2],
                "end_coordinate": [3, 4],
            },
            {"action": "left_mouse_down", "coordinate": [1, 2]},
            {"action": "left_mouse_up", "coordinate": [1, 2]},
            {
                "action": "scroll",
                "coordinate": [100, 100],
                "direction": "left",
                "amount": 2,
            },
            {"action": "type", "text": "hello"},
            {"action": "key", "text": "ctrl+p"},
            {"action": "hold_key", "text": "shift", "duration_ms": 100},
            {"action": "wait", "duration": 0},
        ]
        for case in cases:
            result = adapter.execute(case)
            self.assertEqual(result[0]["type"], "image", case)
        cursor = adapter.execute({"action": "cursor_position"})
        expected = self.device._last_mappers[0].to_logical(1171, 898)
        self.assertEqual(cursor[0]["text"], f"({expected[0]}, {expected[1]})")
        if PIL_AVAILABLE:
            zoom = adapter.execute({"action": "zoom", "region": [0, 0, 100, 100]})
            self.assertEqual(zoom[0]["type"], "image")
        shot = adapter.execute({"action": "screenshot"})
        self.assertEqual(shot[0]["source"]["media_type"], "image/jpeg")

    def test_anthropic_schema_scroll_hold_and_cursor_mapping(self):
        adapter = AnthropicComputerAdapter(self.device, max_width=1280)
        adapter.execute(
            {
                "action": "scroll",
                "coordinate": [100, 100],
                "scroll_direction": "left",
                "scroll_amount": 7,
            }
        )
        self.assertTrue(
            any(
                command[:3] == ["uitest", "uiInput", "swipe"]
                for command in self.transport.calls
            )
        )
        adapter.execute({"action": "hold_key", "text": "shift", "duration": 0.75})
        self.assertTrue(any("750" in command for command in self.transport.calls))

        cursor = adapter.execute({"action": "cursor_position"})[0]["text"]
        mapper = self.device._last_mappers[0]
        expected = mapper.to_logical(1171, 898)
        self.assertEqual(cursor, f"({expected[0]}, {expected[1]})")

        original_cursor = self.device.cursor
        self.device.cursor = lambda: None
        try:
            unavailable = adapter.execute({"action": "cursor_position"})[0]["text"]
        finally:
            self.device.cursor = original_cursor
        self.assertEqual(unavailable, "cursor unavailable")

    def test_openai_tool_definition_and_actions(self):
        adapter = OpenAICUAAdapter(self.device, max_width=1280)
        definition = adapter.tool_definition()
        self.assertEqual(definition["type"], "computer_use_preview")
        self.assertEqual(definition["display_width"], 1280)
        cases = [
            {"type": "click", "x": 10, "y": 10, "button": "right"},
            {"type": "double_click", "x": 10, "y": 10},
            {"type": "move", "x": 10, "y": 10},
            {"type": "drag", "path": [{"x": 1, "y": 2}, {"x": 3, "y": 4}]},
            {"type": "scroll", "x": 10, "y": 10, "scroll_y": 100},
            {"type": "scroll", "x": 10, "y": 10, "scroll_x": -100},
            {"type": "type", "text": "hello"},
            {"type": "keypress", "keys": ["CTRL", "P"]},
            {"type": "wait", "ms": 0},
        ]
        for case in cases:
            result = adapter.execute(case)
            self.assertEqual(result["type"], "computer_screenshot", case)
        result = adapter.execute({"type": "screenshot"})
        self.assertTrue(result["image_url"].startswith("data:image/jpeg;base64,"))
        result = adapter.execute(
            {"type": "move", "x": 1, "y": 1}, include_screenshot=False
        )
        self.assertTrue(result["ok"])



    def test_adapters_scale_coordinates_before_first_screenshot_and_validate_display(self):
        from harmony_use.errors import ValidationError

        fresh_transport = ValidImageTransport()
        fresh_device = HarmonyDevice(fresh_transport)
        ant = AnthropicComputerAdapter(fresh_device, max_width=1280)
        ant.execute({"action": "left_click", "coordinate": [640, 426]})
        click_cmd = next(
            cmd for cmd in fresh_transport.calls if cmd[:2] == ["uinput", "-D"]
        )
        self.assertIn("1560", click_cmd)
        self.assertIn("1039", click_cmd)

        fresh_transport2 = ValidImageTransport()
        fresh_device2 = HarmonyDevice(fresh_transport2)
        oai = OpenAICUAAdapter(fresh_device2, max_width=1280)
        oai.execute({"type": "click", "x": 640, "y": 426}, include_screenshot=False)
        click_cmd2 = next(
            cmd for cmd in fresh_transport2.calls if cmd[:2] == ["uinput", "-D"]
        )
        self.assertIn("1560", click_cmd2)

        with self.assertRaises(ValidationError):
            AnthropicComputerAdapter(fresh_device, display_id=99).display_size()
        with self.assertRaises(ValidationError):
            OpenAICUAAdapter(fresh_device2, display_id=99).display_size()


if __name__ == "__main__":
    unittest.main()
