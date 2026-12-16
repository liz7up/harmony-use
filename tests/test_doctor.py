"""Offline onboarding tests. Never discover a real target or run HDC."""

import io
import json
import os
import shlex
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import mock_open, patch

from harmony_use.cli import main
from harmony_use.device import HarmonyDevice
from harmony_use.doctor import diagnose
from harmony_use.errors import CommandExecutionError, HarmonyUseError
from harmony_use.transport import CommandResult
from tests.mock_transport import MockTransport


def check(report, name):
    return next(item for item in report["checks"] if item["name"] == name)


class DoctorTests(unittest.TestCase):
    def setUp(self):
        def start(patcher):
            self.addCleanup(patcher.stop)
            return patcher.start()

        start(patch.dict(os.environ, clear=True))
        self.transport = MockTransport("phone")
        self.transport.transport_kind = "cli"
        self.device = HarmonyDevice(self.transport)

        def mock(name, result):
            return start(patch("harmony_use.doctor." + name, return_value=result))

        self.hdc = mock("discover_hdc", "/tools/hdc")
        self.version = mock("run_hdc_global_command", CommandResult(0, "3.2.0f", ""))
        self.targets = mock("list_targets", ["phone"])
        self.verbose = mock("run_global_host_command", CommandResult(0, "", ""))
        self.connect = mock("connect", self.device)
        self.probe_tcp = mock("_probe_tcp_server", None)

    def cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(list(args))
        return code, out.getvalue()

    def test_first_run_without_extras(self):
        with patch.dict(sys.modules, {"PIL": None}):
            code, output = self.cli("doctor", "--json")
        self.assertEqual(code, 0)
        report = json.loads(output)
        self.assertTrue(report["ok"])
        self.assertEqual(report["target"], "phone")
        self.assertTrue(self.connect.call_args.kwargs["safety"].dry_run)
        for name in ("vision", "helper"):
            self.assertEqual(check(report, name)["status"], "warn")
        for name in ("shell", "device", "display", "screenshot", "ui_tree"):
            self.assertEqual(check(report, name)["status"], "pass")
        self.assertEqual(
            report["next_steps"],
            ["harmony-use screenshot --target phone --out shot.jpeg"],
        )
        for text in (
            "com.example.demo",
            "你好",
            "PasteboardService",
            "hu_layout_",
            "hu_shot_",
        ):
            self.assertNotIn(text, json.dumps(report, ensure_ascii=False))
        for args in self.transport.calls:
            self.assertIn(
                args[0],
                {
                    "echo",
                    "sh",
                    "hidumper",
                    "snapshot_display",
                    "uitest",
                    "rm",
                    "file",
                    "bm",
                },
            )
            if args[0] == "uitest":
                self.assertEqual(args[1], "dumpLayout")
            if args[0] == "file":
                self.assertEqual(args[1], "recv")

    def test_plain_output_with_installed_helper(self):
        with patch.object(
            self.device, "list_apps", return_value=["org.harmonyuse.helper"]
        ):
            code, output = self.cli("doctor")
        self.assertEqual(code, 0)
        self.assertIn("[PASS] helper", output)
        self.assertIn("Ready for read-only capture", output)
        self.assertIn("harmony-use screenshot", output)

    def test_missing_hdc(self):
        self.hdc.side_effect = HarmonyUseError("missing")
        code, output = self.cli("--json", "--transport", "cli", "doctor")
        self.assertEqual(code, 1)
        report = json.loads(output)
        self.assertFalse(report["ok"])
        self.assertIn("HARMONY_HDC_PATH", check(report, "hdc")["hint"])
        self.targets.assert_not_called()
        self.connect.assert_not_called()

    def test_auto_mode_missing_hdc_and_unreachable_server_fails(self):
        self.hdc.side_effect = HarmonyUseError("missing")
        self.targets.side_effect = HarmonyUseError("no server")
        report = diagnose(transport="auto")
        self.assertFalse(report["ok"])
        self.assertEqual(check(report, "hdc")["status"], "warn")
        self.assertEqual(check(report, "targets")["status"], "fail")

    def test_sandbox_and_cli_tcp_server_hints(self):
        self.targets.return_value = []
        with (
            patch("harmony_use.doctor._probe_tcp_server", return_value=None),
            patch("harmony_use.doctor._is_sandboxed_env", return_value=True),
        ):
            sb_report = diagnose(transport="auto")
        self.assertFalse(sb_report["ok"])
        self.assertIn("harmony-use bridge", check(sb_report, "targets")["hint"])

        with patch("harmony_use.doctor._probe_tcp_server", return_value=18710):
            cli_report = diagnose(transport="cli")
        self.assertFalse(cli_report["ok"])
        self.assertIn("18710", check(cli_report, "targets")["hint"])
        self.assertIn("--transport server", check(cli_report, "targets")["hint"])

    def test_uds_failure_surfaces_sandbox_hint_and_hishell_is_not_sandboxed(self):
        from harmony_use.doctor import _is_sandboxed_env

        error = CommandExecutionError(
            "hdc list targets failed",
            "hdc list targets",
            1,
            "[Fail]Bind uds addr fail! ret:-13",
            "",
        )
        self.targets.side_effect = error
        report = diagnose(transport="auto")
        self.assertFalse(report["ok"])
        self.assertIn("harmony-use bridge", check(report, "targets")["hint"])

        with patch("builtins.open", mock_open(read_data="u:r:hishell_hap:s0")):
            self.assertFalse(_is_sandboxed_env())
        with patch("builtins.open", mock_open(read_data="u:r:develop_tools_hap:s0")):
            self.assertTrue(_is_sandboxed_env())

        # Generic list_targets error in sandbox without TCP server surfaces bridge hint
        self.targets.side_effect = HarmonyUseError("missing")
        with (
            patch("harmony_use.doctor._is_sandboxed_env", return_value=True),
            patch("harmony_use.doctor._probe_tcp_server", return_value=None),
        ):
            sb_err = diagnose(transport="auto")
        self.assertFalse(sb_err["ok"])
        self.assertIn("harmony-use bridge", check(sb_err, "targets")["hint"])

        with (
            patch("harmony_use.doctor._is_sandboxed_env", return_value=True),
            patch("harmony_use.doctor._probe_tcp_server", return_value=18710),
        ):
            non_sb_err = diagnose(transport="auto")
        self.assertFalse(non_sb_err["ok"])
        self.assertIn("Check hdc list targets -v", check(non_sb_err, "targets")["hint"])

        # CLAUDE_SESSION_ID alone must not trigger sandbox detection; WORKBUDDY/CODEBUDDY do
        with patch("builtins.open", side_effect=OSError("no proc")):
            with patch.dict(os.environ, {"CLAUDE_SESSION_ID": "1"}, clear=True):
                self.assertFalse(_is_sandboxed_env())
            with patch.dict(os.environ, {"WORKBUDDY_SESSION_ID": "1"}, clear=True):
                self.assertTrue(_is_sandboxed_env())
            with patch.dict(os.environ, {"CODEBUDDY_SESSION_ID": "1"}, clear=True):
                self.assertTrue(_is_sandboxed_env())

    def test_wrong_hdc_path_reports_actual_binary(self):
        os.environ["HARMONY_HDC_PATH"] = "/missing/hdc"
        report = diagnose()
        self.assertTrue(report["ok"])
        self.assertEqual(check(report, "hdc_path")["status"], "warn")
        self.assertIn("/tools/hdc", check(report, "hdc_path")["detail"])
        report = diagnose(hdc_path="/tools")
        self.assertNotIn("hdc_path", [c["name"] for c in report["checks"]])

    def test_invalid_server_port_stops_before_discovery(self):
        report = diagnose(transport="auto", server_port=65536)
        self.assertFalse(report["ok"])
        self.assertIn("--server-port", check(report, "transport")["hint"])
        self.targets.assert_not_called()

    def test_auto_can_use_server_without_hdc_binary(self):
        self.hdc.side_effect = HarmonyUseError("missing")
        self.transport.transport_kind = "server"
        report = diagnose(transport="auto")
        self.assertTrue(report["ok"])
        self.assertEqual(report["transport"], "server")
        self.assertEqual(check(report, "hdc")["status"], "warn")
        self.version.assert_not_called()

    def test_missing_version_is_nonblocking(self):
        self.version.return_value = CommandResult(0, "", "")
        report = diagnose()
        self.assertTrue(report["ok"])
        self.assertEqual(check(report, "hdc")["status"], "warn")

    def test_no_targets(self):
        self.targets.return_value = []
        for state in ("Offline", "Unauthorized", ""):
            with self.subTest(state=state):
                self.verbose.return_value = CommandResult(0, f"phone TCP {state}", "")
                report = diagnose()
                self.assertFalse(report["ok"])
                self.assertIn(
                    state.lower() or "authorization", check(report, "targets")["hint"]
                )
        self.connect.assert_not_called()

    def test_server_failure_never_starts_cli(self):
        self.targets.side_effect = HarmonyUseError("unavailable")
        report = diagnose(transport="server")
        self.assertEqual(check(report, "hdc")["status"], "skip")
        self.assertIn("--server-port", check(report, "targets")["hint"])
        self.hdc.assert_not_called()
        self.version.assert_not_called()
        self.connect.assert_not_called()

    def test_auto_fallback_is_visible(self):
        os.environ["HARMONY_TRANSPORT"] = "auto"
        self.transport.fallback_reason = "no server"
        report = diagnose()
        self.assertEqual(report["requested_transport"], "auto")
        self.assertEqual(report["transport"], "cli")
        self.assertEqual(report["fallback_reason"], "no server")

    def test_ambiguous_targets_offer_reruns_with_original_options(self):
        self.targets.return_value = ["a", "b"]
        report = diagnose(
            transport="auto", hdc_path="/My Tools/hdc", server_port=9020, display_id=1
        )
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["next_steps"]), 2)
        for cmd, target in zip(report["next_steps"], ("a", "b")):
            self.assertEqual(
                shlex.split(cmd),
                [
                    "harmony-use",
                    "doctor",
                    "--target",
                    target,
                    "--hdc",
                    "/My Tools/hdc",
                    "--transport",
                    "auto",
                    "--server-port",
                    "9020",
                    "--display",
                    "1",
                ],
            )
        self.connect.assert_not_called()

    def test_stale_target_never_falls_back_to_other_device(self):
        os.environ["HARMONY_TARGET"] = "missing"
        report = diagnose()
        self.assertFalse(report["ok"])
        self.assertEqual(report["next_steps"], ["harmony-use doctor --target phone"])
        self.connect.assert_not_called()

    def test_target_precedence_matches_connect(self):
        self.targets.return_value = ["phone", "127.0.0.1:5555"]
        self.assertEqual(diagnose()["target"], "127.0.0.1:5555")
        os.environ["HARMONY_TARGET"] = "phone"
        self.assertEqual(diagnose()["target"], "phone")
        self.assertEqual(diagnose(target="127.0.0.1:5555")["target"], "127.0.0.1:5555")

    def test_echo_must_match_before_capture(self):
        with patch.object(
            self.transport, "shell", return_value=CommandResult(0, "private", "")
        ) as shell:
            report = diagnose()
        self.assertEqual(check(report, "shell")["status"], "fail")
        self.assertNotIn("private", json.dumps(report))
        self.assertFalse(report["next_steps"])
        shell.assert_called_once()

    def test_invalid_display_skips_capture(self):
        with patch.object(self.device, "screenshot") as shot:
            report = diagnose(display_id=7)
        self.assertEqual(check(report, "display")["status"], "fail")
        self.assertIn("[0, 1]", check(report, "display")["hint"])
        shot.assert_not_called()

    def test_truncated_screenshot_does_not_mask_layout(self):
        with patch.object(
            self.device,
            "screenshot",
            return_value=SimpleNamespace(data=b"\xff\xd8broken"),
        ):
            report = diagnose()
        self.assertEqual(check(report, "screenshot")["status"], "fail")
        self.assertEqual(check(report, "ui_tree")["status"], "pass")
        self.assertFalse(report["next_steps"])

    def test_layout_error_omits_raw_details(self):
        with patch.object(
            self.device, "ui_tree", side_effect=HarmonyUseError("private layout")
        ):
            report = diagnose()
        self.assertEqual(check(report, "ui_tree")["status"], "fail")
        self.assertNotIn("private layout", json.dumps(report))

    def test_empty_tree_and_helper_unavailable_are_warnings(self):
        with (
            patch.object(
                self.device, "ui_tree", return_value=SimpleNamespace(elements=[])
            ),
            patch.object(self.device, "list_apps", side_effect=OSError()),
        ):
            report = diagnose()
        self.assertTrue(report["ok"])
        for name in ("ui_tree", "helper"):
            self.assertEqual(check(report, name)["status"], "warn")

    def test_server_mode_distinguishes_unreachable_vs_zero_targets(self):
        self.targets.side_effect = HarmonyUseError("no running hdc server")
        unreachable = diagnose(transport="server")
        self.assertFalse(unreachable["ok"])
        self.assertEqual(check(unreachable, "hdc")["status"], "skip")
        self.assertIn("unreachable", check(unreachable, "targets")["detail"].lower())
        self.assertIn("--server-port", check(unreachable, "targets")["hint"])

        self.targets.side_effect = None
        self.targets.return_value = []
        self.verbose.return_value = CommandResult(0, "[Empty]\n", "")
        empty = diagnose(transport="server")
        self.assertFalse(empty["ok"])
        self.assertEqual(check(empty, "hdc")["status"], "skip")
        self.assertIn("0 connected targets", check(empty, "targets")["detail"])
        self.assertIn("connect", check(empty, "targets")["hint"])
