"""Phone and tablet L1 probes must observe delivery in the focused helper."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from harmony_use.device import HarmonyDevice
from harmony_use.models import DeviceType, Rect, SafetyConfig, UITree
from harmony_use.probe.models import NO, SKIP, UNKNOWN, YES
from harmony_use.probe.probes import REGISTRY
from harmony_use.probe.runner import run_probes
from tests.mock_transport import MockTransport

BUNDLE = "org.harmonyuse.helper"
PROBES = {p.meta[0]: p for p in REGISTRY}


def frame(*texts, bundle=BUNDLE, window=72):
    return UITree(
        [
            SimpleNamespace(
                text=text,
                hint="",
                window_id=window,
                bundle_name=bundle,
                bounds=Rect(20, 100 + i * 90, 200, 80),
            )
            for i, text in enumerate(texts)
        ]
    )


class MobileProbeTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()
        self.device = HarmonyDevice(self.transport)
        self.device.info().device_type = DeviceType.PHONE
        self.ctx = {"helper_ready": True}
        sleep = patch("harmony_use.probe.probes.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def run_probe(self, name, *frames):
        self.device.ui_tree = Mock(side_effect=frames)
        return PROBES[name](self.device, self.ctx)

    def inputs(self):
        return [c for c in self.transport.calls if c[0] == "uinput" or "uiInput" in c]

    def test_touch_delivery_uses_real_tap_and_checks_counter_delta(self):
        for kind in (DeviceType.PHONE, DeviceType.TABLET):
            self.device.info().device_type = kind
            for delta, expected in [(0, NO), (1, YES), (2, UNKNOWN)]:
                result = self.run_probe(
                    "tap-delivery",
                    frame("PROBE_CLICK_COUNT:0"),
                    frame(f"PROBE_CLICK_COUNT:{delta}"),
                )
                self.assertEqual(result.status, expected, result)
                self.assertEqual(
                    self.inputs()[-1], ["uitest", "uiInput", "click", "120", "140", "0"]
                )
            for name in (
                "click-paired-delivery",
                "click-single-c-delivery",
                "hover-event",
                "right-click-event",
            ):
                self.assertEqual(self.run_probe(name).status, SKIP)
        self.assertEqual(len(self.inputs()), 6)
        self.device.info().device_type = DeviceType.PC
        self.assertEqual(self.run_probe("tap-delivery").status, SKIP)

    def test_rejects_background_and_other_apps(self):
        for options in ({"bundle": "other.app"}, {"window": 115}):
            result = self.run_probe(
                "tap-delivery", frame("PROBE_CLICK_COUNT:0", **options)
            )
            self.assertEqual(result.status, UNKNOWN)
        self.assertFalse(self.inputs())

    def test_swipe_stays_in_list_and_lost_observation_is_unknown(self):
        result = self.run_probe(
            "swipe-scroll",
            frame("PROBE_ITEM_00", "PROBE_ITEM_01", "PROBE_ITEM_02"),
            frame(),
        )
        self.assertEqual(result.status, UNKNOWN)
        self.assertEqual(self.inputs()[0][3:7], ["120", "320", "120", "140"])

    def test_key_delivery_requires_new_evidence_and_stable_focus(self):
        old = frame("PROBE_KEY:code=2017")
        self.assertEqual(self.run_probe("keyevent-delivery", old).status, UNKNOWN)
        self.assertFalse(self.inputs())
        pad = frame("PROBE_KEY:none")
        with patch.object(
            self.device, "windows", side_effect=[self.device.windows(), []]
        ):
            self.assertEqual(self.run_probe("keyevent-delivery", pad).status, UNKNOWN)
        self.assertEqual(len(self.inputs()), 1)
        self.assertNotIn("keyEvent", self.inputs()[0])
        self.assertEqual(self.run_probe("keyevent-delivery", pad, old).status, YES)
        self.assertEqual(self.inputs()[-1][2:], ["keyEvent", "2017", "0"])

    def test_text_delivery_accepts_append_but_not_prefilled_or_corrupted_text(self):
        before = frame("PROBE_TEXT:huabc123", "PROBE_INPUT")
        self.assertEqual(self.run_probe("inputtext-ascii", before).status, UNKNOWN)
        self.assertFalse(self.inputs())
        after = frame("PROBE_TEXT:huabc123探针中文")
        self.assertEqual(self.run_probe("inputtext-utf8", before, after).status, YES)
        bad = frame("PROBE_TEXT:unrelated探针中文")
        result = self.run_probe("inputtext-utf8", before, bad)
        self.assertEqual(result.status, NO)
        self.assertNotIn("unrelated", result.evidence)

    def test_dry_run_skips_helper_launch_and_all_l1_input(self):
        device = HarmonyDevice(self.transport, SafetyConfig(dry_run=True))
        device.launch_app = Mock()
        report = run_probes(device, "L1")
        self.assertTrue(
            all(r.status == SKIP for r in report.results if r.level == "L1")
        )
        device.launch_app.assert_not_called()
        self.assertFalse(self.inputs())
