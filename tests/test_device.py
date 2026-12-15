import os
import tempfile
import unittest
from dataclasses import replace
from unittest import mock

from harmony_use.device import HarmonyDevice
from harmony_use.errors import ElementNotFoundError, ValidationError, WindowFocusError
from harmony_use.models import SafetyConfig
from tests.mock_transport import MockTransport


class PhoneTransport(MockTransport):
    def shell(self, argv, timeout=30.0, check=True):
        result = super().shell(argv, timeout, check)
        if [str(part) for part in argv][:2] == ["sh", "-c"]:
            result.stdout = result.stdout.replace("2in1", "phone")
        return result


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()
        self.device = HarmonyDevice(self.transport)

    def test_info_and_screenshot_mapping_click(self):
        info = self.device.info()
        self.assertEqual(info.device_type.value, "pc")
        self.assertEqual(info.model, "HAD-W32")
        shot = self.device.screenshot(max_width=1280)
        self.assertEqual((shot.width, shot.height), (1280, 853))
        self.assertTrue(shot.data.startswith(b"\xff\xd8"))
        self.device.click(640, 426, coord_space="screenshot")
        command = self.transport.calls[-1]
        self.assertIn("1560", command)
        self.assertIn("1039", command)

    def test_click_button_and_click_count_dispatch(self):
        self.device.click(10, 20, button="right", clicks=2)
        command = self.transport.calls[-1]
        self.assertNotIn("-b", command)
        self.assertNotIn("-c", command)
        self.assertEqual(command.count("-d"), 2)
        self.assertEqual(command.count("-u"), 2)
        self.assertIn("1", command)
        self.device.click(10, 20, clicks=3)
        triple = self.transport.calls[-1]
        self.assertEqual(triple.count("-d"), 3)
        self.assertEqual(triple.count("-u"), 3)
        with self.assertRaises(ValidationError):
            self.device.click(1, 2, button="bad")

    def test_tree_click_element(self):
        tree = self.device.ui_tree()
        self.assertEqual(len(tree.elements), 3)
        self.assertEqual(tree.elements[0].ref, 1)
        self.device.click_element(text="OK")
        self.assertTrue(any("uinput" in command for command in self.transport.calls))

    def test_type_text_coordinate_mapping_and_submit(self):
        self.device.screenshot(max_width=1280)
        self.device.type_text(
            "hello",
            x=640,
            y=426,
            coord_space="screenshot",
            submit=True,
        )
        input_commands = [
            command
            for command in self.transport.calls
            if command[:3] == ["uitest", "uiInput", "inputText"]
        ]
        self.assertEqual(input_commands[0][3:5], ["1560", "1039"])
        key_commands = [
            command
            for command in self.transport.calls
            if command[:2] == ["uinput", "-D"]
        ]
        self.assertTrue(any("2054" in command for command in key_commands))

    def test_missing_element(self):
        self.device.ui_tree()
        with self.assertRaises(ElementNotFoundError):
            self.device.click_element(text="missing")

    def test_pc_vs_phone_click_dispatch(self):
        self.device.click(10, 20)
        self.assertEqual(self.transport.calls[-1][0], "uinput")

        phone_transport = PhoneTransport()
        phone = HarmonyDevice(phone_transport)
        phone.click(10, 20)
        self.assertEqual(phone_transport.calls[-1][:3], ["uitest", "uiInput", "click"])
        phone.click(10, 20, clicks=2)
        self.assertEqual(
            phone_transport.calls[-1][:3], ["uitest", "uiInput", "doubleClick"]
        )
        phone.press_key("enter")
        self.assertEqual(
            phone_transport.calls[-1][:3], ["uitest", "uiInput", "keyEvent"]
        )

    def test_phone_drag_uses_uitest_drag(self):
        phone_transport = PhoneTransport()
        phone = HarmonyDevice(phone_transport)
        phone.drag(0, 0, 1000, 0, duration_ms=500)
        self.assertEqual(
            phone_transport.calls[-1],
            ["uitest", "uiInput", "drag", "0", "0", "1000", "0", "2000", "0"],
        )
        phone.drag(0, 0, 1000, 0, duration_ms=1000)
        self.assertEqual(
            phone_transport.calls[-1],
            ["uitest", "uiInput", "drag", "0", "0", "1000", "0", "1000", "0"],
        )

    def test_focus_window_substring_and_ambiguity(self):
        window = self.device.windows()[1]
        focused = replace(window, focused=True)
        with (
            mock.patch.object(
                self.device, "windows", side_effect=[[window], [window], [focused]]
            ),
            mock.patch("harmony_use.device.time.sleep"),
        ):
            result = self.device.focus_window("VIDEOPLAYER")
        self.assertEqual(result.detail["window_id"], window.window_id)
        self.assertTrue(result.detail["verified"])
        self.assertEqual(sum(cmd[0] == "uinput" for cmd in self.transport.calls), 1)
        with self.assertRaises(ElementNotFoundError):
            self.device.focus_window("player-missing")

    def test_focus_blocked_and_already_focused_skip_input(self):
        self.assertTrue(self.device.focus_window(72).detail["already_focused"])
        with self.assertRaisesRegex(WindowFocusError, "occluded by window 72"):
            self.device.focus_window(115)
        self.assertFalse(any(cmd[0] == "uinput" for cmd in self.transport.calls))

    def test_focus_does_not_accept_another_display_or_repeat_click(self):
        current, target = self.device.windows()
        current.display_id = 1
        wrong_display = replace(target, display_id=1, focused=True)
        with (
            mock.patch.object(
                self.device,
                "windows",
                side_effect=[
                    [current, target],
                    [wrong_display],
                ],
            ),
            mock.patch("harmony_use.device.time.monotonic", side_effect=[1, 3]),
            self.assertRaisesRegex(WindowFocusError, "verify focus for window 115"),
        ):
            self.device.focus_window(115)
        self.assertEqual(sum(cmd[0] == "uinput" for cmd in self.transport.calls), 1)

    def test_focus_dry_run_skips_verification_and_system_layers(self):
        device = HarmonyDevice(self.transport, SafetyConfig(dry_run=True))
        layer, target = device.windows()
        layer.window_type = 2111
        layer.focused = False
        with mock.patch.object(
            device, "windows", return_value=[layer, target]
        ) as windows:
            result = device.focus_window(115)
        windows.assert_called_once()
        self.assertTrue(result.detail["dry_run"])
        self.assertFalse(result.detail["verified"])
        self.assertFalse(any(cmd[0] == "uinput" for cmd in self.transport.calls))

    def test_vertical_swipe_override_keeps_wheel_default(self):
        self.device.scroll(500, 700, "down", 3)
        self.assertEqual(self.transport.calls[-1][-2:], ["-s", "3"])
        self.device.scroll(500, 700, "down", 3, method="swipe")
        self.assertEqual(
            self.transport.calls[-1],
            ["uitest", "uiInput", "swipe", "500", "700", "500", "400", "600", "0"],
        )
        with self.assertRaises(ValidationError):
            self.device.scroll(1, 2, method="invalid")

    def test_focus_window_ambiguous_substring(self):
        original = self.device.windows
        try:
            windows = original()
            duplicate = type(windows[1])(
                name="videoplayer_settings",
                display_id=windows[1].display_id,
                pid=1,
                window_id=999,
                window_type=1,
                mode=1,
                z_order=1,
                rect=windows[1].rect,
                visible=True,
            )
            self.device.windows = lambda include_hidden=False: windows + [duplicate]
            with self.assertRaises(ElementNotFoundError):
                self.device.focus_window("videoplayer")
        finally:
            self.device.windows = original

    def test_display_caching_and_refresh(self):
        self.device.screenshot(max_width=1280)
        self.device.screenshot(max_width=640)
        display_calls = [
            command
            for command in self.transport.calls
            if "DisplayManagerService" in command
        ]
        self.assertEqual(len(display_calls), 1)
        self.device.displays(refresh=True)
        display_calls = [
            command
            for command in self.transport.calls
            if "DisplayManagerService" in command
        ]
        self.assertEqual(len(display_calls), 2)

    def test_hold_key_scroll_clipboard_info_and_resume(self):
        result = self.device.hold_key("shift", 100)
        self.assertTrue(result.ok)
        self.assertIn("100", self.transport.calls[-1])
        self.device.scroll(10, 20, "left", 2)
        key_commands = [
            command
            for command in self.transport.calls
            if command[:4] == ["uinput", "-D", "0", "-K"]
        ]
        self.assertEqual(key_commands[-1][-2:], ["-u", "2047"])
        info = self.device.clipboard_info()
        self.assertEqual(info.owner, "com.example.app")
        self.assertTrue(self.device.resume_hitl().ok)

    def test_window_screenshot_matching(self):
        # Use physical crop; Pillow is optional, so only validate dispatch when available.
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow unavailable")
        from tests.vision_helpers import ValidImageTransport

        transport = ValidImageTransport()
        device = HarmonyDevice(transport)
        shot = device.window_screenshot("videoplayer", max_width=500)
        self.assertEqual(shot.mapper.offset_x, 646)
        self.assertEqual(shot.mapper.offset_y, 218)
        self.assertLessEqual(shot.width, 500)

    def test_paste_mode_phone_tap_and_focus_helper_reuse(self):
        class MemoryClipboard:
            def __init__(self):
                self.text = None

            def set_text(self, text):
                self.text = text

        transport = PhoneTransport()
        phone = HarmonyDevice(transport, clipboard=MemoryClipboard())
        phone.type_text("paste me", 10, 20, mode="paste")
        self.assertIn(["uitest", "uiInput", "click", "10", "20", "0"], transport.calls)

        with mock.patch.object(
            self.device, "_find_window", wraps=self.device._find_window
        ) as finder:
            self.device.focus_window("hishell")
        finder.assert_called_once_with("hishell", windows=mock.ANY)

    def test_zoom_dimension_validation(self):
        with self.assertRaises(ValidationError):
            self.device.zoom_screenshot(0, 0, 0, 10, coord_space="physical")
        with self.assertRaises(ValidationError):
            self.device.zoom_screenshot(0, 0, 10, True, coord_space="physical")

    def test_zoom_screenshot_edge_does_not_lose_one_pixel(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow unavailable")
        from tests.vision_helpers import ValidImageTransport

        device = HarmonyDevice(ValidImageTransport())
        device.screenshot(max_width=1280)
        shot = device.zoom_screenshot(
            0, 0, 1280, 853, coord_space="screenshot", max_width=None
        )
        self.assertEqual(shot.physical_width, 3120)
        self.assertEqual(shot.physical_height, 2080)
        self.assertEqual((shot.width, shot.height), (3120, 2080))

    def test_wait_validation(self):
        with self.assertRaises(ValidationError):
            self.device.wait(31)
        with self.assertRaises(ValidationError):
            self.device.wait(-1)
        with self.assertRaises(ValidationError):
            self.device.wait(float("nan"))
        with self.assertRaises(ValidationError):
            self.device.wait_for_change(interval_s=float("nan"))
        self.assertTrue(self.device.wait(0).ok)

    def test_temp_file_cleanup_on_failure(self):
        class FailingTransport(MockTransport):
            def recv_file(self, remote_path, local_path, timeout=30.0):
                raise RuntimeError("recv failed")

        tmp = tempfile.gettempdir()
        before = set(os.listdir(tmp))
        device = HarmonyDevice(FailingTransport())
        with self.assertRaises(RuntimeError):
            device.screenshot()
        with self.assertRaises(RuntimeError):
            device.ui_tree()
        after = set(os.listdir(tmp))
        self.assertFalse(
            [
                name
                for name in after - before
                if name.startswith("hu_shot_") or name.startswith("hu_layout_")
            ]
        )

    def test_dry_run(self):
        device = HarmonyDevice(self.transport, SafetyConfig(dry_run=True))
        result = device.click(1, 2)
        self.assertTrue(result.detail["dry_run"])
        self.assertFalse(
            any(
                command and command[0] in {"uinput", "uitest"}
                for command in self.transport.calls
            )
        )

    def test_selftest(self):
        batch_invocations = []
        orig_batch = self.transport.shell_batch

        def tracked_batch(cmds, timeout=30.0, retry_on_disconnect=False):
            batch_invocations.append(list(cmds))
            return orig_batch(cmds, timeout=timeout, retry_on_disconnect=retry_on_disconnect)

        self.transport.shell_batch = tracked_batch
        result = self.device.selftest()
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["checks"]), 9)
        self.assertEqual(len(batch_invocations), 1)
        self.assertEqual(len(batch_invocations[0]), 6)



    def test_selftest_fails_on_disconnected_output(self):
        from harmony_use.transport.base import CommandResult

        class DisconnectedTransport(MockTransport):
            def list_targets(self):
                return []

            def shell(self, argv, timeout=30.0, check=True):
                if check:
                    from harmony_use.errors import CommandExecutionError

                    raise CommandExecutionError(
                        "disconnected", " ".join(map(str, argv)), 1
                    )
                return CommandResult(
                    1,
                    "[Fail]Not match target founded, check connect-key please\n",
                    "",
                )

        result = HarmonyDevice(DisconnectedTransport()).selftest()
        self.assertFalse(result["ok"])
        by_name = {c["name"]: c for c in result["checks"]}
        self.assertFalse(by_name["info"]["ok"])
        self.assertFalse(by_name["apps"]["ok"])
        self.assertFalse(by_name["last_input_time"]["ok"])

    def test_type_text_submit_settles_and_reports_honest_verification(self):
        events = []
        orig_type = self.transport.shell

        def tracked_shell(argv, **kwargs):
            events.append(list(argv))
            return orig_type(argv, **kwargs)

        self.transport.shell = tracked_shell
        with mock.patch("harmony_use.device.time.sleep", side_effect=lambda s: events.append(["sleep", s])):
            res = self.device.type_text("https://example.com", submit=True)
        self.assertTrue(res.ok)
        self.assertTrue(res.detail["submit"])
        self.assertTrue(res.detail["submit_dispatched"])
        self.assertFalse(res.detail["submit_verified"])
        type_idx = next(i for i, e in enumerate(events) if e[:3] == ["uitest", "uiInput", "text"])
        sleep_idx = next(i for i, e in enumerate(events) if e[0] == "sleep")
        enter_idx = next(i for i, e in enumerate(events) if e[:2] == ["uinput", "-D"])
        self.assertLess(type_idx, sleep_idx)
        self.assertLess(sleep_idx, enter_idx)

        dry = HarmonyDevice(MockTransport(), SafetyConfig(dry_run=True))
        dry_res = dry.type_text("https://example.com", submit=True)
        self.assertTrue(dry_res.detail["submit"])
        self.assertFalse(dry_res.detail["submit_dispatched"])
        self.assertFalse(dry_res.detail["submit_verified"])

        no_submit = self.device.type_text("plain", submit=False)
        self.assertNotIn("submit_verified", no_submit.detail)

    def test_focus_occluded_hint_and_activate_recovery(self):
        from harmony_use.models import ActionResult

        with mock.patch(
            "harmony_use.device.resolve_window_bundle",
            return_value="com.example.video",
        ):
            with self.assertRaises(WindowFocusError) as ctx:
                self.device.focus_window(115)
        msg = str(ctx.exception)
        self.assertIn("occluded by window 72", msg)
        self.assertIn("harmony-use focus videoplayer0 --activate", msg)
        self.assertIn("harmony-use launch com.example.video", msg)

        focused_win = replace(self.device.windows()[1], focused=True)
        with (
            mock.patch.object(
                self.device,
                "windows",
                side_effect=[self.device.windows(), [focused_win]],
            ),
            mock.patch(
                "harmony_use.device.resolve_window_bundle",
                return_value="com.example.video",
            ),
            mock.patch.object(
                self.device,
                "launch_app",
                return_value=ActionResult(True, "launch_app", {"bundle": "com.example.video"}),
            ) as launch_mock,
            mock.patch("harmony_use.device.time.sleep"),
        ):
            res = self.device.focus_window("videoplayer0", activate=True)
        launch_mock.assert_called_once_with("com.example.video")
        self.assertTrue(res.ok)
        self.assertTrue(res.detail["activated"])
        self.assertTrue(res.detail["verified"])
        self.assertEqual(res.detail["bundle"], "com.example.video")

        dry = HarmonyDevice(MockTransport(), SafetyConfig(dry_run=True))
        with (
            mock.patch(
                "harmony_use.device.resolve_window_bundle",
                return_value="com.example.video",
            ),
            mock.patch.object(dry, "launch_app", wraps=dry.launch_app) as dry_launch,
        ):
            dry_res = dry.focus_window(115, activate=True)
        dry_launch.assert_called_once_with("com.example.video")
        self.assertTrue(dry_res.detail["dry_run"])
        self.assertFalse(dry_res.detail["verified"])


if __name__ == "__main__":
    unittest.main()
