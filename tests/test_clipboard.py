import base64
import json
import os
import unittest
from unittest import mock

from harmony_use.clipboard import (
    HelperAbilityClipboard,
    clipboard_from_env,
    parse_clipboard_info,
)
from harmony_use.device import HarmonyDevice
from harmony_use.errors import HarmonyUseError
from harmony_use.models import ClipboardInfo, SafetyConfig
from harmony_use.transport import CommandResult
from tests.mock_transport import MockTransport

HELPER = "org.harmonyuse.helper"
DUMP = ["bm", "dump", "-n", HELPER]
WRITER = {"name": "ClipboardAbility", "enabled": True, "visible": True}


class HelperTransport(MockTransport):
    def __init__(self):
        super().__init__()
        self.bundle = {
            "name": HELPER,
            "hapModuleInfos": [{"abilityInfos": [{"name": "EntryAbility"}, WRITER]}],
        }
        self.request = None
        self.owner = ""
        self.writes = 0
        self.event = "written"
        self.launch_result = CommandResult(0, "start ability successfully.", "")

    def shell(self, argv, **kwargs):
        result = super().shell(argv, **kwargs)
        if argv == DUMP:
            self.readonly = kwargs.get("retry_on_disconnect")
            return CommandResult(0, HELPER + ":\n" + json.dumps(self.bundle), "")
        if argv[:2] == ["aa", "start"]:
            self.owner = argv[3]
            self.writes += 1
            if "request" in argv:
                self.request = argv[argv.index("request") + 1]
            return self.launch_result
        if argv[0] == "hilog":
            return CommandResult(
                0,
                f"I A00000/{HELPER}/HUClipboard: [123abc 00]"
                f"{self.event} {self.request}\n",
                "",
            )
        if self.owner and "PasteboardService" in argv:
            return CommandResult(
                0,
                f"Owner: {self.owner}\nTimestamp: {self.writes}\nMime types: text/plain\n"
                "Record Count: 1\nsource device: local\n",
                "",
            )
        return result


@mock.patch.dict(os.environ, HARMONY_CLIPBOARD_HELPER="")
class ClipboardTests(unittest.TestCase):
    def test_parse_clipboard_info(self):
        info = parse_clipboard_info(
            "|Owner       :  com.example.app\n"
            "|Timestamp   :  2026-01-01\n"
            "|Mime types  :  {text/plain, text/html,}\n"
            "|Record Count:  2\n"
            "|source device:  local\n"
        )
        self.assertEqual(info.owner, "com.example.app")
        self.assertEqual(info.mime_types, ["text/plain", "text/html"])
        self.assertEqual(info.record_count, 2)
        self.assertEqual(info.to_dict()["source_device"], "local")

    def test_helper_set_text_base64_utf8(self):
        transport = HelperTransport()
        helper = HelperAbilityClipboard(transport, "com.example.helper")
        helper.set_text("你好\nhello")
        command = transport.calls[-2]
        encoded = command[command.index("text_b64") + 1]
        self.assertEqual(base64.b64decode(encoded).decode(), "你好\nhello")
        self.assertEqual(command[:4], ["aa", "start", "-b", "com.example.helper"])
        with self.assertRaises(HarmonyUseError):
            helper.get_text()

    def test_type_text_paste_and_auto_unicode(self):
        class MemoryClipboard:
            def __init__(self):
                self.text = None

            def set_text(self, text):
                self.text = text

        transport = MockTransport()
        clipboard = MemoryClipboard()
        device = HarmonyDevice(transport, clipboard=clipboard)
        device.type_text("plain", mode="paste")
        self.assertEqual(clipboard.text, "plain")
        self.assertTrue(
            any("2072" in command and "v" not in command for command in transport.calls)
        )
        device.type_text("你好", mode="auto")
        self.assertEqual(clipboard.text, "你好")
        self.assertFalse(
            any(
                command[:3] == ["uitest", "uiInput", "text"] and command[-2] == "你好"
                for command in transport.calls
            )
        )

    def test_explicit_paste_discovers_only_for_this_call(self):
        transport = HelperTransport()
        device = HarmonyDevice(transport)
        self.assertEqual(transport.calls, [])
        device.type_text("abc")
        device.type_text("你好", mode="uitest")
        self.assertEqual([c[0] for c in transport.calls], ["uitest", "uitest"])
        transport.calls.clear()
        device.type_text("huabc123中文", mode="paste")
        self.assertTrue(transport.readonly)
        query, before, launch, receipt, after, keys = transport.calls
        self.assertEqual(before, after)
        self.assertIn("PasteboardService", before)
        self.assertIn("set_confirmed", launch)
        self.assertIn("HUClipboard", receipt)
        self.assertNotIn(transport.request, receipt)
        self.assertEqual(query, DUMP)
        self.assertEqual(
            launch[:6], ["aa", "start", "-b", HELPER, "-a", "ClipboardAbility"]
        )
        self.assertEqual(base64.b64decode(launch[-1]).decode(), "huabc123中文")
        self.assertIn("2072", keys)
        self.assertIsNone(device.clipboard)
        transport.calls.clear()
        device.type_text("abc")
        self.assertEqual(transport.calls, [["uitest", "uiInput", "text", "abc", "0"]])
        transport.bundle = {}
        with self.assertRaisesRegex(HarmonyUseError, "ClipboardAbility"):
            device.type_text("hello", mode="paste")
        self.assertEqual(transport.calls[1:], [DUMP])

    def test_paste_rejects_unavailable_or_unverified_helper_before_input(self):
        invalid_abilities = [
            {"name": "ClipboardAbility"},
            dict(WRITER, name="EntryAbility"),
            dict(WRITER, visible=False),
            dict(WRITER, enabled=False),
            dict(WRITER, bundleName="other"),
        ]
        for bundle in (
            {},
            {"name": HELPER, "hapModuleInfos": [None, {"abilityInfos": None}]},
            {"name": "other", "abilityInfos": [WRITER]},
            {
                "name": HELPER,
                "applicationInfo": {"enabled": False},
                "abilityInfos": [WRITER],
            },
            {"name": HELPER, "abilityInfos": invalid_abilities},
        ):
            with self.subTest(bundle=bundle):
                transport = HelperTransport()
                transport.bundle = bundle
                with self.assertRaisesRegex(
                    HarmonyUseError, "HARMONY_CLIPBOARD_HELPER"
                ):
                    HarmonyDevice(transport).type_text(
                        "abc", 1, 2, mode="paste", submit=True
                    )
                self.assertEqual(transport.calls, [DUMP])

    def test_paste_rejects_missing_or_invalid_bm_json(self):
        for output in ("error: failed to get information", "bundle:\n{"):
            with self.subTest(output=output):
                transport = MockTransport()
                transport.shell = mock.Mock(return_value=CommandResult(0, output, ""))
                with self.assertRaisesRegex(
                    HarmonyUseError, "HARMONY_CLIPBOARD_HELPER"
                ):
                    HarmonyDevice(transport).type_text("abc", mode="paste")
                transport.shell.assert_called_once()

    def test_launch_error_with_zero_status_does_not_paste_or_submit(self):
        transport = HelperTransport()
        transport.launch_result = CommandResult(
            0, "error: failed to start ability.", ""
        )
        with self.assertRaisesRegex(HarmonyUseError, "launch"):
            HarmonyDevice(transport).type_text("abc", 1, 2, mode="paste", submit=True)
        self.assertEqual([c[0] for c in transport.calls], ["bm", "hidumper", "aa"])

    def test_failed_write_receipt_blocks_click_paste_and_submit(self):
        transport = HelperTransport()
        transport.event = "failed"
        with self.assertRaisesRegex(HarmonyUseError, "failed to write"):
            HarmonyDevice(transport).type_text("abc", 1, 2, mode="paste", submit=True)
        self.assertEqual(
            [c[0] for c in transport.calls], ["bm", "hidumper", "aa", "hilog"]
        )

    def test_missing_stale_or_wrong_writer_receipt_blocks_configured_auto(self):
        os.environ["HARMONY_CLIPBOARD_HELPER"] = HELPER
        for output in (
            "",
            f"/{HELPER}/HUClipboard: written stale",
            "/other/HUClipboard: written " + "a" * 32,
        ):
            with self.subTest(output=output):
                t = HelperTransport()
                with (
                    mock.patch(
                        "harmony_use.clipboard.base.shell_readonly",
                        return_value=CommandResult(0, output, ""),
                    ),
                    mock.patch("time.monotonic", side_effect=[0, 1, 4]),
                    mock.patch("time.sleep"),
                    mock.patch("uuid.uuid4") as uid,
                ):
                    uid.return_value.hex = "a" * 32
                    with self.assertRaisesRegex(HarmonyUseError, "not confirmed"):
                        HarmonyDevice(t).type_text("abc", submit=True)
                self.assertEqual([c[0] for c in t.calls], ["aa"])

    def test_delayed_write_waits_without_relaunching(self):
        t = HelperTransport()
        original = t.shell
        polls = 0

        def delayed(argv, **kwargs):
            nonlocal polls
            result = original(argv, **kwargs)
            if argv[0] == "hilog":
                polls += 1
                if polls == 1:
                    return CommandResult(0, "", "")
            return result

        t.shell = delayed
        with mock.patch("time.sleep"):
            HarmonyDevice(t).type_text("abc", mode="paste", submit=True)
        self.assertEqual(t.writes, 1)
        self.assertEqual(polls, 2)
        self.assertEqual(
            [c[0] for c in t.calls][-4:], ["hilog", "hidumper", "uinput", "uinput"]
        )

    def test_custom_writer_needs_a_baseline_and_a_fresh_timestamp(self):
        os.environ["HARMONY_CLIPBOARD_HELPER"] = "com.custom/Writer"
        stale = ClipboardInfo("com.custom", "old", ["text/plain"], 1, "local")
        for before in (ClipboardInfo("", "", [], 0), stale):
            t = HelperTransport()
            with (
                mock.patch(
                    "harmony_use.clipboard.base.get_clipboard_info",
                    side_effect=[before, stale],
                ),
                mock.patch("time.sleep"),
                self.assertRaises(HarmonyUseError),
            ):
                HarmonyDevice(t).type_text("abc", submit=True)
            self.assertEqual(t.writes, int(bool(before.timestamp)))
            self.assertNotIn("uinput", [c[0] for c in t.calls])

    def test_even_with_receipt_rejects_stale_changed_or_missing_metadata(self):
        old = ClipboardInfo(HELPER, "first", ["text/plain"], 1, "local")
        changed = ClipboardInfo("other", "next", ["text/plain"], 1, "local")
        for after in (old, changed, ClipboardInfo("", "", [], 0)):
            t = HelperTransport()
            with (
                mock.patch(
                    "harmony_use.clipboard.base.get_clipboard_info",
                    side_effect=[old, after],
                ),
                mock.patch("time.sleep"),
                self.assertRaisesRegex(HarmonyUseError, "fresh"),
            ):
                HarmonyDevice(t).type_text("abc", mode="paste", submit=True)
            self.assertNotIn("uinput", [c[0] for c in t.calls])

    def test_copy_during_click_prevents_paste_and_enter(self):
        t = HelperTransport()
        d = HarmonyDevice(t)
        with (
            mock.patch.object(d, "clipboard_info", return_value=None),
            mock.patch.object(d, "_primary_input_is_mouse", return_value=True),
            self.assertRaisesRegex(HarmonyUseError, "changed before paste"),
        ):
            d.type_text("abc", 1, 2, mode="paste", submit=True)
        self.assertFalse(any("-K" in c for c in t.calls))

    def test_paste_dry_run_skips_discovery(self):
        transport = HelperTransport()
        device = HarmonyDevice(transport, SafetyConfig(dry_run=True))
        self.assertTrue(device.type_text("abc", mode="paste").detail["dry_run"])
        self.assertEqual(transport.calls, [])

    def test_off_disables_discovery_and_auto_but_allows_sdk_backend(self):
        os.environ["HARMONY_CLIPBOARD_HELPER"] = " OFF "
        transport = HelperTransport()
        self.assertIsNone(clipboard_from_env(transport))
        device = HarmonyDevice(transport)
        self.assertIsNone(device.clipboard)
        with self.assertRaisesRegex(HarmonyUseError, "HARMONY_CLIPBOARD_HELPER=off"):
            device.type_text("abc", mode="paste")
        device.type_text("abc")
        device.type_text("abc", mode="uitest")
        self.assertEqual([c[0] for c in transport.calls], ["uitest", "uitest"])
        backend = mock.Mock()
        HarmonyDevice(transport, clipboard=backend).type_text("abc", mode="paste")
        backend.set_text.assert_called_once_with("abc")

    def test_configured_backend_keeps_auto_policy_and_bypasses_discovery(self):
        os.environ["HARMONY_CLIPBOARD_HELPER"] = "com.custom/Writer"
        transport = HelperTransport()
        device = HarmonyDevice(transport)
        device.type_text("")
        self.assertEqual(transport.calls, [])
        device.type_text("abc", mode="uitest")
        device.type_text("abc", mode="auto")
        device.type_text("你好", mode="paste")
        self.assertEqual(
            [c[0] for c in transport.calls],
            ["uitest"] + ["hidumper", "aa", "hidumper", "uinput"] * 2,
        )
        for launch in transport.calls[2::4]:
            self.assertIn("set", launch)
            self.assertEqual(launch[3:6], ["com.custom", "-a", "Writer"])

    def test_type_text_auto_uses_paste_for_ascii_when_clipboard_configured(self):
        # Regression for GH#5: Chinese IME mangles ASCII via uitest inputText,
        # so auto mode must prefer paste whenever a clipboard helper exists.
        class MemoryClipboard:
            def __init__(self):
                self.text = None

            def set_text(self, text):
                self.text = text

        transport = MockTransport()
        clipboard = MemoryClipboard()
        device = HarmonyDevice(transport, clipboard=clipboard)
        device.type_text("huabc123", x=10, y=20, mode="auto")
        self.assertEqual(clipboard.text, "huabc123")
        self.assertFalse(
            any(
                command[:3] == ["uitest", "uiInput", "inputText"]
                for command in transport.calls
            )
        )
        self.assertTrue(any("2072" in command for command in transport.calls))


if __name__ == "__main__":
    unittest.main()
