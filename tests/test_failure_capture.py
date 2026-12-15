"""Unit tests for local FailureCapture and zero-leakage privacy audit."""

import base64
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harmony_use import FailureCapture, HarmonyDevice
from harmony_use.errors import (
    ActionError,
    AssertionFailedError,
    CommandExecutionError,
    DeviceNotFoundError,
    redact_error_summary,
)
from tests.mock_transport import MockTransport


def _layout(*children):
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
                    "bundleName": "CANARY_BUNDLE_APP",
                    "hostWindowId": "72",
                    "displayId": "0",
                    "bounds": "[0,0][1000,1000]",
                },
                "children": list(children),
            }
        ],
    }


class FailureCaptureAndPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport(target="CANARY_TARGET_DEVICE")
        self.device = HarmonyDevice(self.transport)

    def test_canary_zero_leakage_across_sdk_errors_and_manifest(self):
        canary_text = "CANARY_QUERY_TEXT_88"
        canary_val = "CANARY_FILL_VALUE_99"
        b64_val = base64.b64encode(canary_val.encode()).decode()

        # 1. CommandExecutionError on uitest uiInput text & inputText & text_b64
        for cmd in (
            f"uitest uiInput text {canary_val} 0",
            f"uitest uiInput inputText 10 20 {canary_val} 0",
            f"aa start --ps text_b64 {b64_val}",
        ):
            err = CommandExecutionError(
                f"failed: {cmd}", cmd, 1, canary_val, canary_val
            )
            self.assertNotIn(canary_val, err.diagnostic())
            self.assertNotIn(b64_val, err.diagnostic())
            self.assertNotIn(canary_val, redact_error_summary(err))

        self.assertNotIn(
            "CANARY_TARGET_DEVICE",
            redact_error_summary(DeviceNotFoundError("CANARY_TARGET_DEVICE offline")),
        )

        # 2. Expect failure with FailureCapture saves manifest + layout without leaking canary values
        with tempfile.TemporaryDirectory() as tmp:
            cap_dir = Path(tmp) / "cap"
            failure = FailureCapture(cap_dir, save_layout=True, save_screenshot=True)
            with mock.patch("tests.mock_transport.LAYOUT", _layout()):
                with self.assertRaises(AssertionFailedError) as ctx:
                    self.device.locator(
                        text=canary_text,
                        resource_id="CANARY_RES_ID",
                        bundle_name="CANARY_BUNDLE_APP",
                    ).expect(state="present", timeout_s=0.0, failure=failure)

            exc_text = str(ctx.exception)
            self.assertNotIn(canary_text, exc_text)
            self.assertNotIn("CANARY_RES_ID", exc_text)
            self.assertNotIn("CANARY_BUNDLE_APP", exc_text)
            self.assertNotIn("CANARY_TARGET_DEVICE", exc_text)

            manifest_files = list(cap_dir.glob("*_manifest.json"))
            self.assertEqual(len(manifest_files), 1)
            manifest_text = manifest_files[0].read_text(encoding="utf-8")
            self.assertNotIn(canary_text, manifest_text)
            self.assertNotIn("CANARY_RES_ID", manifest_text)
            self.assertNotIn("CANARY_BUNDLE_APP", manifest_text)
            self.assertNotIn("CANARY_TARGET_DEVICE", manifest_text)

            manifest = json.loads(manifest_text)
            self.assertEqual(manifest["layout_status"], "saved")
            self.assertEqual(manifest["screenshot_status"], "saved")
            self.assertEqual(len(list(cap_dir.glob("*_layout.json"))), 1)
            self.assertEqual(len(list(cap_dir.glob("*_screenshot.jpeg"))), 1)

            # Directory and files are created/chmodded with user-only permissions (0o700 / 0o600)
            self.assertTrue(manifest_files[0].exists())

    def test_permissions_passed_as_user_only_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap_dir = Path(tmp) / "cap_perm"
            failure = FailureCapture(cap_dir, save_layout=True, save_screenshot=False)
            with mock.patch("os.makedirs", wraps=os.makedirs) as m_mkdir, mock.patch(
                "os.open", wraps=os.open
            ) as m_open:
                with mock.patch("tests.mock_transport.LAYOUT", _layout()):
                    with self.assertRaises(AssertionFailedError):
                        self.device.locator(text="X", bundle_name="CANARY_BUNDLE_APP").expect(
                            state="present", timeout_s=0.0, failure=failure
                        )
            m_mkdir.assert_called_with(cap_dir, mode=0o700, exist_ok=True)
            self.assertTrue(any(call.args[2] == 0o600 for call in m_open.call_args_list if len(call.args) >= 3))

    def test_no_extra_dumplayout_and_success_writes_nothing_and_preserves_refs(self):
        self.device.ui_tree()
        self.device.screenshot()
        orig_tree = self.device._last_ui_tree
        orig_mapper = self.device._last_mappers[0]
        self.transport.calls.clear()

        with tempfile.TemporaryDirectory() as tmp:
            cap_dir = Path(tmp) / "cap"
            failure = FailureCapture(cap_dir, save_layout=True, save_screenshot=False)

            # Success writes nothing
            btn = {
                "attributes": {
                    "type": "Button",
                    "text": "OK",
                    "bounds": "[10,10][100,50]",
                    "visible": "true",
                    "enabled": "true",
                },
                "children": [],
            }
            with mock.patch("tests.mock_transport.LAYOUT", _layout(btn)):
                self.device.locator(text="OK", bundle_name="CANARY_BUNDLE_APP").expect(
                    state="present", timeout_s=0.0, failure=failure
                )
            self.assertFalse(cap_dir.exists())

            # Failure uses cached last_tree with ZERO extra dumpLayout calls
            self.transport.calls.clear()
            with mock.patch("tests.mock_transport.LAYOUT", _layout()):
                with self.assertRaises(AssertionFailedError):
                    self.device.locator(text="Missing", bundle_name="CANARY_BUNDLE_APP").expect(
                        state="present", timeout_s=0.0, failure=failure
                    )
            dumps = [c for c in self.transport.calls if "dumpLayout" in c]
            self.assertEqual(len(dumps), 1)
            self.assertEqual(len(list(cap_dir.glob("*_layout.json"))), 1)
            self.assertIs(self.device._last_ui_tree, orig_tree)
            self.assertIs(self.device._last_mappers[0], orig_mapper)

    def test_capture_error_does_not_mask_primary_error_and_works_without_pillow(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap_dir = Path(tmp) / "ro"
            cap_dir.mkdir()
            # Trigger OSError on screenshot capture while primary error is AssertionFailedError
            failure = FailureCapture(cap_dir, save_layout=False, save_screenshot=True)
            with mock.patch("tests.mock_transport.LAYOUT", _layout()):
                with mock.patch.object(self.device, "screenshot", side_effect=RuntimeError("shot fail")):
                    with mock.patch.dict(sys.modules, {"PIL": None}):
                        with self.assertRaises(AssertionFailedError) as ctx:
                            self.device.locator(text="Nope", bundle_name="CANARY_BUNDLE_APP").expect(
                                state="present", timeout_s=0.0, failure=failure
                            )
            self.assertEqual(ctx.exception.result.reason, "element_not_found")
            self.assertIn("failed:", ctx.exception.result.failure_capture["screenshot_status"])

    def test_capture_does_not_chmod_existing_directory(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch(
            "tests.mock_transport.LAYOUT", _layout()
        ):
            root = Path(temp) / "shared"
            root.mkdir()
            root.chmod(0o755)
            before_mode = stat.S_IMODE(root.stat().st_mode)
            with mock.patch("os.chmod", wraps=os.chmod) as m_chmod:
                with self.assertRaises(AssertionFailedError):
                    self.device.locator(text="missing", bundle_name="CANARY_BUNDLE_APP").expect(
                        state="present", timeout_s=0.0, failure=FailureCapture(root)
                    )
                self.assertFalse(any(call.args[0] == root for call in m_chmod.call_args_list))
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), before_mode)
            subdirs = [p for p in root.iterdir() if p.is_dir()]
            self.assertEqual(len(subdirs), 1)
            self.assertTrue(list(subdirs[0].glob("*_manifest.json")))
