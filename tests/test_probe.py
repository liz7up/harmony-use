import json
import os
import tempfile
import unittest

from harmony_use.device import HarmonyDevice
from harmony_use.probe.models import (
    NO,
    SKIP,
    UNKNOWN,
    YES,
    ProbeReport,
    ProbeResult,
    diff_reports,
    fingerprint_of,
)
from harmony_use.probe.probes import probes_for_level, REGISTRY
from harmony_use.probe.runner import (
    format_community_report,
    format_diff,
    format_table,
    run_probes,
    save_report,
)
from harmony_use.safety.guard import SafetyGuard
from harmony_use.models import SafetyConfig
from harmony_use.transport.base import CommandResult
from tests.mock_transport import MockTransport


def make_device(transport=None):
    transport = transport or MockTransport()
    return HarmonyDevice(transport, SafetyGuard(SafetyConfig())), transport


class ProbeModelTests(unittest.TestCase):
    def test_report_roundtrip(self):
        report = ProbeReport(
            fingerprint={"model": "X", "os_name": "OH-1"},
            results=[ProbeResult("a", "t", "L0", YES, "ev")],
            timestamp=1.5,
            harmony_use_version="0.0.1",
        )
        restored = ProbeReport.from_dict(json.loads(json.dumps(report.to_dict())))
        self.assertEqual(restored.results[0].status, YES)
        self.assertEqual(restored.fingerprint["model"], "X")

    def test_diff_categories(self):
        old = ProbeReport(
            {},
            [
                ProbeResult("unlock", "t", "L0", NO),
                ProbeResult("regress", "t", "L0", YES),
                ProbeResult("same", "t", "L0", YES),
                ProbeResult("other", "t", "L0", SKIP),
                ProbeResult("gone", "t", "L0", YES),
            ],
        )
        new = ProbeReport(
            {},
            [
                ProbeResult("unlock", "t", "L0", YES),
                ProbeResult("regress", "t", "L0", NO),
                ProbeResult("same", "t", "L0", YES),
                ProbeResult("other", "t", "L0", UNKNOWN),
                ProbeResult("fresh", "t", "L0", YES),
            ],
        )
        diff = diff_reports(old, new)
        self.assertEqual([e.probe_id for e in diff["unlocked"]], ["unlock"])
        self.assertEqual([e.probe_id for e in diff["regressed"]], ["regress"])
        self.assertEqual([e.probe_id for e in diff["changed_other"]], ["other"])
        self.assertEqual(diff["added"], ["fresh"])
        self.assertEqual(diff["removed"], ["gone"])
        self.assertEqual(diff["unchanged"], 1)


class ProbeRegistryTests(unittest.TestCase):
    def test_levels_filter(self):
        l0 = probes_for_level("L0")
        self.assertTrue(all(p.meta[2] == "L0" for p in l0))
        self.assertEqual(len(probes_for_level("L2")), len(REGISTRY))
        l1 = probes_for_level("L1")
        self.assertTrue(any(p.meta[2] == "L1" for p in l1))
        self.assertFalse(any(p.meta[2] == "L2" for p in l1))

    def test_l0_probes_pass_against_mock(self):
        device, _ = make_device()
        report = run_probes(device, max_level="L0")
        statuses = {r.probe_id: r.status for r in report.results}
        self.assertEqual(statuses.get("shell-exec"), YES)
        self.assertEqual(statuses.get("device-params"), YES)
        self.assertEqual(statuses.get("snapshot-display"), YES)
        self.assertEqual(statuses.get("pasteboard-read"), YES)
        self.assertIn("displays", report.fingerprint or {})

    def test_l1_probes_skip_without_helper(self):
        device, _ = make_device()
        report = run_probes(device, max_level="L1")
        l1 = [r for r in report.results if r.level == "L1"]
        self.assertTrue(l1)
        self.assertTrue(all(r.status == SKIP for r in l1))
        self.assertIn("not installed", l1[0].evidence)

    def test_key_xproc_no_when_rejected(self):
        class T(MockTransport):
            def shell(self, argv, timeout=30.0, check=True):
                argv = [str(p) for p in argv]
                if argv == ["uinput", "-K", "-u", "2047"]:
                    return CommandResult(1, "", "please press the 2047 key first")
                return super().shell(argv, timeout, check)

        device, _ = make_device(T())
        report = run_probes(device, max_level="L2")
        result = {r.probe_id: r for r in report.results}["key-release-cross-process"]
        self.assertEqual(result.status, NO)
        self.assertIn("per-process", result.evidence)

    def test_key_xproc_yes_when_accepted(self):
        class T(MockTransport):
            def shell(self, argv, timeout=30.0, check=True):
                argv = [str(p) for p in argv]
                if argv == ["uinput", "-K", "-u", "2047"]:
                    return CommandResult(0, "you raised the key 2047", "")
                return super().shell(argv, timeout, check)

        device, _ = make_device(T())
        report = run_probes(device, max_level="L2")
        result = {r.probe_id: r for r in report.results}["key-release-cross-process"]
        self.assertEqual(result.status, YES)

    def test_probe_never_raises(self):
        class T(MockTransport):
            def shell(self, argv, timeout=30.0, check=True):
                raise RuntimeError("boom")

        device, _ = make_device(T())
        report = run_probes(device, max_level="L0")
        self.assertTrue(report.results)
        for r in report.results:
            self.assertIn(r.status, (NO, UNKNOWN))



    def test_l2_single_c_never_injects_live_click(self):
        # Regression for GH#7: L2 must never run `uinput -M -c 0`.
        device, transport = make_device()
        run_probes(device, max_level="L2")
        self.assertFalse(
            any(cmd[:3] == ["uinput", "-M", "-c"] for cmd in transport.calls)
        )

    def test_pasteboard_probe_returns_no_on_empty_dump(self):
        class EmptyPb(MockTransport):
            def shell(self, argv, timeout=30.0, check=True):
                if "PasteboardService" in argv:
                    return CommandResult(0, "", "")
                return super().shell(argv, timeout, check)

        device, _ = make_device(EmptyPb())
        report = run_probes(device, max_level="L0")
        statuses = {r.probe_id: r.status for r in report.results}
        self.assertEqual(statuses["pasteboard-read"], NO)

    def test_dry_run_skips_raw_uinput_l2_probe(self):
        transport = MockTransport()
        device = HarmonyDevice(transport, SafetyConfig(dry_run=True))
        report = run_probes(device, max_level="L2")
        statuses = {r.probe_id: r.status for r in report.results}
        self.assertEqual(statuses["key-release-cross-process"], SKIP)
        self.assertFalse(
            any(cmd[:3] == ["uinput", "-K", "-u"] for cmd in transport.calls)
        )


class ProbeArchiveTests(unittest.TestCase):
    def test_save_and_diff_flow(self):
        device, _ = make_device()
        report = run_probes(device, max_level="L0")
        with tempfile.TemporaryDirectory() as tmp:
            path = save_report(report, tmp)
            self.assertTrue(os.path.exists(path))
            loaded = ProbeReport.load(path)
            diff = diff_reports(loaded, report)
            self.assertEqual(diff["unchanged"], len(report.results))

    def test_format_outputs(self):
        device, _ = make_device()
        report = run_probes(device, max_level="L0")
        table = format_table(report)
        self.assertIn("shell-exec", table)
        community = format_community_report(report)
        self.assertIn("| probe | level | status |", community)
        empty_diff = format_diff(
            {"unlocked": [], "regressed": [], "changed_other": [], "added": [], "removed": [], "unchanged": 5}
        )
        self.assertIn("no capability changes", empty_diff)


if __name__ == "__main__":
    unittest.main()
