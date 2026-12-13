import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from harmony_use.clipboard.base import DEFAULT_BUNDLE
from harmony_use.clipboard.preserve import ABILITY, MINIMIZE, _verified
from harmony_use.device import HarmonyDevice
from harmony_use.errors import HarmonyUseError, ValidationError
from harmony_use.models import ClipboardInfo, DeviceType, Rect, SafetyConfig, UITree
from harmony_use.transport import CommandResult
from tests.mock_transport import MockTransport

TOKEN = "b" * 32
APP = "org.example.editor"


def element(kind, text="", key="", window=1):
    return SimpleNamespace(
        element_type=kind,
        resource_id=key,
        window_id=window,
        bundle_name=APP if window == 1 else DEFAULT_BUNDLE,
        bounds=Rect(10, 20, 100, 40),
        focused=True,
        text=text,
    )


def target(text="", kind="TextInput"):
    return UITree([element(kind, text)], APP)


def panel(state, token=TOKEN):
    keys = {
        "ready": [MINIMIZE],
        "staged": [MINIMIZE, "huRestore"],
        "restored": ["huClose"],
    }.get(state, [])
    controls = [element("Button", key=k, window=2) for k in keys]
    controls.append(element("Text", f"HU_CLIP:{token}:{state}", window=2))
    if state == "ready":
        controls.append(element("PasteButton", window=2))
    return UITree(controls, DEFAULT_BUNDLE)


def record(owner, stamp):
    return ClipboardInfo(owner, stamp, ["text/plain"], 1, "local")


@mock.patch.dict(os.environ, HARMONY_CLIPBOARD_HELPER="")
class PreserveTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch(
            "harmony_use.clipboard.preserve.uuid.uuid4",
            return_value=SimpleNamespace(hex=TOKEN),
        )
        patch.start()
        self.addCleanup(patch.stop)

    def device(self, frames):
        transport = MockTransport()
        device = HarmonyDevice(transport)
        device.info = mock.Mock(
            return_value=SimpleNamespace(device_type=DeviceType.PC, api_version="26")
        )
        device.click = mock.Mock()
        device.press_key = mock.Mock()
        device.focused_window = mock.Mock(return_value=self.window(1))
        original = record(APP, "first")
        temp = record(DEFAULT_BUNDLE, "second")
        device.clipboard_info = mock.Mock(side_effect=[original, original, temp, temp])
        layouts = iter(frames)

        def layout(**kwargs):
            frame = next(layouts)
            device.focused_window.return_value = self.window(
                frame.elements[0].window_id
            )
            return frame

        device.ui_tree = mock.Mock(side_effect=layout)
        data = {
            "name": DEFAULT_BUNDLE,
            "abilityInfos": [{"name": ABILITY, "enabled": True, "visible": True}],
        }
        transport.shell = mock.Mock(
            side_effect=[
                CommandResult(0, json.dumps(data), ""),
                CommandResult(0, "start ability successfully.", ""),
                CommandResult(0, "start ability successfully.", ""),
            ]
        )
        return device

    @staticmethod
    def window(number):
        return SimpleNamespace(window_id=number, pid=10, display_id=0)

    def test_verified_edit_restores_before_submit(self):
        d = self.device(
            [
                target(),
                target(),
                panel("ready"),
                panel("staged"),
                target(),
                target("abc"),
                panel("staged"),
                panel("restored"),
                target("abc"),
            ]
        )
        result = d.type_text("abc", 20, 30, mode="paste_restore", submit=True)
        self.assertTrue(result.ok)
        self.assertEqual(result.detail["clipboard"], "restored")
        self.assertTrue(result.detail["paste_verified"])
        self.assertTrue(result.detail["submitted"])
        self.assertEqual(
            d.press_key.call_args_list, [mock.call(["ctrl", "v"]), mock.call(["enter"])]
        )
        query, start, resume = d.transport.shell.call_args_list
        self.assertTrue(query.kwargs["retry_on_disconnect"])
        self.assertIn(ABILITY, start.args[0])
        self.assertIn("text_b64", start.args[0])
        self.assertNotIn("text_b64", resume.args[0])
        self.assertNotIn("abc", str(result.detail))
        self.assertIsNone(d.clipboard)

    def test_unverified_paste_stays_manual_without_submit_or_replay(self):
        d = self.device(
            [
                target(),
                panel("ready"),
                panel("staged"),
                target(),
                target("unrelated"),
                panel("staged"),
            ]
        )
        result = d.type_text("abc", mode="paste_restore", submit=True)
        self.assertFalse(result.ok)
        self.assertTrue(result.detail["requires_user_action"])
        self.assertEqual(result.detail["clipboard"], "manual")
        self.assertFalse(result.detail["submitted"])
        self.assertFalse(result.detail["paste_verified"])
        d.press_key.assert_called_once_with(["ctrl", "v"])
        self.assertEqual(d.click.call_count, 2)

    def test_changed_or_lost_snapshot_never_submits(self):
        for status in ("changed", "expired", "lost"):
            with self.subTest(status=status):
                d = self.device(
                    [
                        target(),
                        panel("ready"),
                        panel("staged"),
                        target(),
                        target("abc"),
                        panel("staged"),
                        panel(status),
                    ]
                )
                with self.assertRaisesRegex(HarmonyUseError, status):
                    d.type_text("abc", mode="paste_restore", submit=True)
                d.press_key.assert_called_once_with(["ctrl", "v"])

    def test_changed_clipboard_before_paste_stops_input(self):
        d = self.device([target(), panel("ready"), panel("staged"), target()])
        orig = record(APP, "first")
        d.clipboard_info.side_effect = [
            orig,
            orig,
            record(DEFAULT_BUNDLE, "second"),
            record(APP, "third"),
        ]
        with self.assertRaisesRegex(HarmonyUseError, "changed before paste"):
            d.type_text("abc", mode="paste_restore")
        d.press_key.assert_not_called()

    def test_preconditions_prevent_clipboard_write(self):
        for original in (
            ClipboardInfo(APP, "1", ["text/plain"], 2, "local"),
            ClipboardInfo(APP, "1", ["text/plain", "text/html"], 1, "local"),
            ClipboardInfo(APP, "1", ["text/plain"], 1, "remote"),
            ClipboardInfo("", "", [], 0),
        ):
            d = self.device([])
            d.clipboard_info.side_effect = [original]
            with self.assertRaisesRegex(HarmonyUseError, "one local"):
                d.type_text("abc", mode="paste_restore")
            self.assertEqual(d.transport.shell.call_count, 1)
            d.click.assert_not_called()

    def test_unsupported_helper_and_session_mismatch(self):
        d = HarmonyDevice(MockTransport())
        with self.assertRaisesRegex(HarmonyUseError, ABILITY):
            d.type_text("abc", mode="paste_restore")
        d = self.device([target(), panel("ready", "stale")])
        with self.assertRaisesRegex(HarmonyUseError, "another clipboard session"):
            d.type_text("abc", mode="paste_restore")
        d.click.assert_not_called()

    def test_focus_change_blocks_paste(self):
        d = self.device([target(), panel("ready"), panel("staged"), target("other")])
        with self.assertRaisesRegex(HarmonyUseError, "target changed"):
            d.type_text("abc", mode="paste_restore")
        d.press_key.assert_not_called()

    def test_dry_run_off_and_invalid_requests_do_no_io(self):
        t = MockTransport()
        result = HarmonyDevice(t, SafetyConfig(dry_run=True)).type_text(
            "abc", mode="paste_restore"
        )
        self.assertTrue(result.detail["dry_run"])
        with self.assertRaises(ValidationError):
            HarmonyDevice(t).type_text("", mode="paste_restore")
        with self.assertRaises(ValidationError):
            HarmonyDevice(t).type_text("abc", display_id=1, mode="paste_restore")
        os.environ["HARMONY_CLIPBOARD_HELPER"] = "custom/Writer"
        with self.assertRaisesRegex(ValidationError, "stock helper"):
            HarmonyDevice(t).type_text("abc", mode="paste_restore")
        os.environ["HARMONY_CLIPBOARD_HELPER"] = "off"
        with self.assertRaisesRegex(HarmonyUseError, "off"):
            HarmonyDevice(t).type_text("abc", mode="paste_restore")
        self.assertEqual(t.calls, [])

    def test_hishell_shortcut_requires_manual_confirmation(self):
        terminal = target(kind="XComponent")
        terminal.window_bundle = "com.huawei.hmos.hishell"
        d = self.device(
            [
                terminal,
                panel("ready"),
                panel("staged"),
                terminal,
                terminal,
                panel("staged"),
            ]
        )
        result = d.type_text("abc", mode="paste_restore")
        self.assertFalse(result.ok)
        self.assertTrue(result.detail["requires_user_action"])
        self.assertEqual(result.detail["clipboard"], "manual")
        d.press_key.assert_called_once_with(["ctrl", "shift", "v"])
        d = self.device([terminal])
        with self.assertRaisesRegex(ValidationError, "submit"):
            d.type_text("abc", mode="paste_restore", submit=True)
        d.press_key.assert_not_called()
        d.click.assert_not_called()

    def test_submit_rechecks_focus_after_restoration(self):
        d = self.device(
            [
                target(),
                panel("ready"),
                panel("staged"),
                target(),
                target("abc"),
                panel("staged"),
                panel("restored"),
                target("changed"),
            ]
        )
        with self.assertRaisesRegex(HarmonyUseError, "restored but target changed"):
            d.type_text("abc", mode="paste_restore", submit=True)
        d.press_key.assert_called_once_with(["ctrl", "v"])

    def test_failure_to_confirm_snapshot_stops_input(self):
        d = self.device([target(), panel("ready"), panel("unsupported")])
        with self.assertRaisesRegex(HarmonyUseError, "unsupported"):
            d.type_text("abc", mode="paste_restore")
        d.press_key.assert_not_called()
        self.assertEqual(d.click.call_count, 1)

    def test_edit_evidence(self):
        before = element("TextInput", "ab")
        self.assertTrue(_verified(before, element("TextInput", "a中b"), "中"))
        self.assertFalse(_verified(before, element("TextInput", "ab"), "ab"))
        self.assertFalse(_verified(before, element("TextInput", "x中y"), "中"))
        self.assertFalse(_verified(before, element("TextInput", "a中b", "other"), "中"))
        self.assertFalse(_verified(None, None, "abc"))
