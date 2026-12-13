import unittest
from harmony_use.actions import input as inp
from harmony_use.errors import (
    ValidationError,
    BlockedActionError,
    HumanInterventionError,
)
from harmony_use.safety.guard import SafetyGuard
from harmony_use.models import SafetyConfig
from tests.mock_transport import MockTransport


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.t = MockTransport()

    def test_uinput_generation(self):
        inp.click(self.t, 10, 20, 1, 0)
        self.assertEqual(
            self.t.calls[-1],
            [
                "uinput", "-D", "0", "-M", "-m", "10", "20",
                "-i", "150", "-d", "1", "-i", "120", "-u", "1",
            ],
        )
        inp.double_click(self.t, 1, 2)
        double_cmd = self.t.calls[-1]
        self.assertNotIn("-b", double_cmd)
        self.assertEqual(double_cmd.count("-d"), 2)
        self.assertEqual(double_cmd.count("-u"), 2)
        inp.triple_click(self.t, 1, 2)
        triple_cmd = self.t.calls[-1]
        self.assertEqual(triple_cmd.count("-d"), 3)
        self.assertEqual(triple_cmd.count("-u"), 3)
        for cmd in (double_cmd, triple_cmd):
            self.assertLess(cmd.index("-d"), cmd.index("-u"))
        inp.drag(self.t, 1, 2, 3, 4, 500)
        self.assertIn("-g", self.t.calls[-1])
        inp.scroll(self.t, 1, 2, "up", 2)
        self.assertEqual(self.t.calls[-1][-2:], "-s -2".split())

    def test_click_never_uses_single_command_c(self):
        # Regression for GH#1: `-M -c` clicks are a no-op on real hardware;
        # all click paths must pair -d/-u inside one invocation.
        inp.click(self.t, 10, 20, 0, 0)
        inp.double_click(self.t, 10, 20, 0, 0)
        inp.triple_click(self.t, 10, 20, 0, 0)
        for command in self.t.calls:
            self.assertNotIn("-c", command)

    def test_horizontal_scroll_uses_swipe_not_shift_wheel(self):
        # Regression for GH#2: no uinput -K at all (cross-process key state
        # wedges the modifier); horizontal scroll must be a single swipe.
        inp.scroll(self.t, 10, 20, "left", 2)
        self.assertEqual(len(self.t.calls), 1)
        command = self.t.calls[-1]
        self.assertEqual(command[:3], ["uitest", "uiInput", "swipe"])
        inp.scroll(self.t, 10, 20, "right", 2)
        self.assertEqual(self.t.calls[-1][:3], ["uitest", "uiInput", "swipe"])
        key_commands = [
            command
            for command in self.t.calls
            if command[:4] == ["uinput", "-D", "0", "-K"]
        ]
        self.assertEqual(key_commands, [])

    def test_hold_key_and_touch_scroll(self):
        inp.hold_key(self.t, "shift", 250)
        command = self.t.calls[-1]
        self.assertIn("250", command)
        self.assertLess(command.index("-d"), command.index("-u"))
        inp.touch_scroll(self.t, 10, 500, "up", 2)
        self.assertEqual(self.t.calls[-1][:3], ["uitest", "uiInput", "swipe"])
        with self.assertRaises(ValidationError):
            inp.hold_key(self.t, "shift", 10001)

    def test_touch_generation(self):
        inp.tap(self.t, 1, 2, 3)
        self.assertEqual(
            self.t.calls[-1], ["uitest", "uiInput", "click", "1", "2", "3"]
        )
        inp.swipe(self.t, 1, 2, 3, 4, 500, 0)
        self.assertIn("swipe", self.t.calls[-1])

    def test_keyboard_combo_reverse_release(self):
        inp.press_keys(self.t, "ctrl+shift+p", hold_ms=20)
        c = self.t.calls[-1]
        self.assertEqual(c[:4], ["uinput", "-D", "0", "-K"])
        self.assertLess(c.index("2072"), c.index("2047"))
        ups = [int(c[i + 1]) for i, x in enumerate(c) if x == "-u"]
        self.assertEqual(ups, [2032, 2047, 2072])

    def test_type_multiline_utf8(self):
        # Regression for GH#9: only line 1 targets (x, y) via inputText;
        # subsequent lines use `uitest uiInput text` to avoid re-clicking (x, y).
        inp.type_text(self.t, "你好\nworld", 10, 20, 0)
        input_texts = [c for c in self.t.calls if c[:3] == ["uitest", "uiInput", "inputText"]]
        plain_texts = [c for c in self.t.calls if c[:3] == ["uitest", "uiInput", "text"]]
        self.assertEqual(len(input_texts), 1)
        self.assertEqual(input_texts[0][5], "你好")
        self.assertEqual(len(plain_texts), 1)
        self.assertEqual(plain_texts[0][3], "world")
        self.assertTrue(
            any(c[:2] == ["uinput", "-D"] and "2054" in c for c in self.t.calls)
        )
        with self.assertRaises(ValidationError):
            inp.hold_key(self.t, "shift", 100, display_id=-1)

    def test_validation(self):
        with self.assertRaises(ValidationError):
            inp.click(self.t, True, 2)
        with self.assertRaises(ValidationError):
            inp.scroll(self.t, 1, 2, "sideways")

    def test_guard(self):
        times = [1000]
        g = SafetyGuard(SafetyConfig(hitl_guard=True), lambda d=0: times[0])
        g.arm()
        g.before_action()
        times[0] = 1001
        with self.assertRaises(HumanInterventionError):
            g.before_action()
        g.resume()
        g.before_action()
        with self.assertRaises(BlockedActionError):
            g.check_keys([2076])
        g.check_keys([2076], allow_blocked=True)
        self.assertFalse(g.is_dry_run)
        self.assertTrue(SafetyGuard(SafetyConfig(dry_run=True)).is_dry_run)



    def test_touch_scroll_directions_follow_natural_finger_motion(self):
        # Regression for GH#4: scrolling viewport "down" swipes finger UP, etc.
        inp.touch_scroll(self.t, 500, 500, "down", 2)
        self.assertEqual(
            self.t.calls[-1], ["uitest", "uiInput", "swipe", "500", "500", "500", "300", "600", "0"]
        )
        inp.touch_scroll(self.t, 500, 500, "up", 2)
        self.assertEqual(
            self.t.calls[-1], ["uitest", "uiInput", "swipe", "500", "500", "500", "700", "600", "0"]
        )
        inp.touch_scroll(self.t, 500, 500, "right", 2)
        self.assertEqual(
            self.t.calls[-1], ["uitest", "uiInput", "swipe", "500", "500", "300", "500", "600", "0"]
        )
        inp.touch_scroll(self.t, 500, 500, "left", 2)
        self.assertEqual(
            self.t.calls[-1], ["uitest", "uiInput", "swipe", "500", "500", "700", "500", "600", "0"]
        )


if __name__ == "__main__":
    unittest.main()
