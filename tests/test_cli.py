import contextlib
import io
import json
import runpy
import unittest
from unittest import mock

import harmony_use.cli as cli_module
from harmony_use.cli import main
from harmony_use.device import HarmonyDevice
from harmony_use.errors import CommandExecutionError
from harmony_use.models import ActionResult
from tests.mock_transport import MockTransport


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = main(argv)
        return code, stdout.getvalue()

    def connect_mock(self, device=None):
        device = device or HarmonyDevice(MockTransport())
        return mock.patch(
            "harmony_use.cli.connect",
            side_effect=lambda target, hdc, safety: device,
        )

    def test_devices_without_target_resolution(self):
        from harmony_use.errors import TransportError

        with (
            mock.patch(
                "harmony_use.transport.list_server_targets",
                side_effect=TransportError("no server"),
            ),
            mock.patch(
                "harmony_use.transport.hdc.list_hdc_targets", return_value=["a", "b"]
            ),
        ):
            code, out = self.run_cli(["devices"])
        self.assertEqual(code, 0)
        self.assertIn('"a"', out)

    def test_json_commands(self):
        with self.connect_mock():
            for command, expected in (
                (["info", "--json"], "HAD-W32"),
                (["windows", "--json"], "hishell0"),
                (["keys", "--json"], "ctrl"),
                (["selftest", "--json"], '"ok": true'),
            ):
                code, out = self.run_cli(command)
                self.assertEqual(code, 0)
                self.assertIn(expected, out)

    def test_ui_tree_compact_default_and_json(self):
        with self.connect_mock():
            code, out = self.run_cli(["ui-tree", "--max-elements", "20"])
            self.assertEqual(code, 0)
            self.assertTrue(out.startswith("Window: com.example.ui"))
            self.assertIn("[1] Button", out)
            code, out = self.run_cli(["ui-tree", "--json"])
            self.assertIn('"elements"', out)

    def test_windows_all_focus_and_cursor(self):
        transport = MockTransport()
        device = HarmonyDevice(transport)
        with mock.patch("harmony_use.cli.connect", return_value=device):
            code, out = self.run_cli(["windows", "--all", "--json"])
            self.assertIn("hiddenwin", out)
            code, out = self.run_cli(["focus", "--json"])
            self.assertIn('"window_id": 72', out)
            before = len(
                [
                    command
                    for command in transport.calls
                    if "MultimodalInput" in command and "-c" in command
                ]
            )
            code, out = self.run_cli(["cursor", "--json"])
            after = len(
                [
                    command
                    for command in transport.calls
                    if "MultimodalInput" in command and "-c" in command
                ]
            )
            self.assertIn('"x": 1171', out)
            self.assertEqual(after - before, 1)

    def test_screenshot_full_res_omits_scale_arguments(self):
        transport = MockTransport()
        device = HarmonyDevice(transport)
        with mock.patch("harmony_use.cli.connect", return_value=device):
            code, out = self.run_cli(["screenshot", "--full-res", "--json"])
        self.assertEqual(code, 0)
        snapshot = next(
            command for command in transport.calls if command[0] == "snapshot_display"
        )
        self.assertNotIn("-w", snapshot)
        self.assertIn('"width": 3120', out)

    def test_focus_and_command_failure_exit_status(self):
        device = HarmonyDevice(MockTransport())
        with (
            self.connect_mock(device),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code, _ = self.run_cli(["focus", "115", "--json"])
            self.assertNotEqual(code, 0)
            self.assertEqual(json.loads(err.getvalue())["type"], "WindowFocusError")
        error = CommandExecutionError(
            "hdc file recv failed", "recv", 1, "[Fail] no such file"
        )
        with (
            self.connect_mock(device),
            mock.patch.object(device, "pull_file", side_effect=error),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code, _ = self.run_cli(
                ["--allow-device-admin", "pull", "/missing", "out", "--json"]
            )
        self.assertNotEqual(code, 0)
        self.assertIn("no such file", json.loads(err.getvalue())["error"])

    def test_cli_element_and_swipe_dry_run(self):
        transport = MockTransport()
        with mock.patch(
            "harmony_use.cli.connect",
            side_effect=lambda target, hdc, safety: HarmonyDevice(transport, safety),
        ):
            for selector in (["--ref", "1"], ["--text", "OK", "--exact"]):
                code, out = self.run_cli(
                    ["click-element", *selector, "--dry-run", "--json"]
                )
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out)["detail"]["x"], 200)
            code, out = self.run_cli(
                ["scroll", "320", "400", "--method", "swipe", "--dry-run", "--json"]
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["detail"]["method"], "swipe")
        self.assertFalse(
            any(c[0] == "uinput" or "uiInput" in c for c in transport.calls)
        )

    def test_click_key_type_and_dry_run(self):
        transport = MockTransport()
        device = HarmonyDevice(transport)
        with mock.patch(
            "harmony_use.cli.connect",
            side_effect=lambda target, hdc, safety: HarmonyDevice(transport, safety),
        ):
            code, out = self.run_cli(
                [
                    "--dry-run",
                    "click",
                    "10",
                    "20",
                    "--button",
                    "right",
                    "--clicks",
                    "2",
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            self.assertIn('"dry_run": true', out)
            code, out = self.run_cli(["key", "shift", "tab", "--json"])
            self.assertEqual(code, 0)
            self.assertIn("2047", out)
            code, out = self.run_cli(
                ["type", "hello", "--at", "10", "20", "--submit", "--json"]
            )
            self.assertEqual(code, 0)
            self.assertTrue(any("inputText" in command for command in transport.calls))

    def test_manual_recovery_returns_nonzero_with_json(self):
        device = HarmonyDevice(MockTransport())
        pending = ActionResult(False, "type_text", {"requires_user_action": True})
        with self.connect_mock(device), mock.patch.object(
            device, "type_text", return_value=pending
        ):
            code, output = self.run_cli(
                ["type", "sample", "--mode", "paste_restore", "--json"]
            )
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output), pending.to_dict())

    def test_paste_restore_dry_run(self):
        transport = MockTransport()
        with mock.patch(
            "harmony_use.cli.connect",
            side_effect=lambda target, hdc, safety: HarmonyDevice(transport, safety),
        ):
            code, output = self.run_cli(
                ["type", "sample", "--mode", "paste_restore", "--dry-run", "--json"]
            )
        self.assertEqual(code, 0)
        detail = json.loads(output)["detail"]
        self.assertEqual(detail["mode"], "paste_restore")
        self.assertTrue(detail["dry_run"])
        self.assertEqual(transport.calls, [])

    def test_v02_cli_commands(self):
        transport = MockTransport()
        device = HarmonyDevice(transport)
        with mock.patch("harmony_use.cli.connect", return_value=device):
            code, out = self.run_cli(["clipboard-info", "--json"])
            self.assertEqual(code, 0)
            self.assertIn("com.example.app", out)
            code, out = self.run_cli(
                ["hold-key", "shift", "--duration-ms", "100", "--json"]
            )
            self.assertEqual(code, 0)
            self.assertIn('"hold_key"', out)
            code, out = self.run_cli(
                ["scroll", "10", "20", "--direction", "left", "--json"]
            )
            self.assertEqual(code, 0)
            code, out = self.run_cli(["type", "hello", "--mode", "uitest", "--json"])
            self.assertEqual(code, 0)
        for argv in (
            ["som", "--help"],
            ["zoom", "--help"],
            ["window-shot", "--help"],
            ["wait-change", "--help"],
        ):
            with self.assertRaises(SystemExit) as ctx:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.run_cli(argv)
            self.assertEqual(ctx.exception.code, 0)

    def test_visual_cli_commands_with_valid_images(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow unavailable")
        import os
        import tempfile

        from tests.vision_helpers import ValidImageTransport

        device = HarmonyDevice(ValidImageTransport())
        with tempfile.TemporaryDirectory() as directory:
            som_path = os.path.join(directory, "som.jpeg")
            zoom_path = os.path.join(directory, "zoom.jpeg")
            window_path = os.path.join(directory, "window.jpeg")
            with mock.patch("harmony_use.cli.connect", return_value=device):
                for argv, path in (
                    (
                        ["som", "--out", som_path, "--max-elements", "3", "--json"],
                        som_path,
                    ),
                    (
                        [
                            "zoom",
                            "0",
                            "0",
                            "100",
                            "100",
                            "--coord-space",
                            "physical",
                            "--out",
                            zoom_path,
                            "--json",
                        ],
                        zoom_path,
                    ),
                    (
                        ["window-shot", "videoplayer", "--out", window_path, "--json"],
                        window_path,
                    ),
                ):
                    code, out = self.run_cli(argv)
                    self.assertEqual(code, 0, out)
                    self.assertTrue(os.path.getsize(path) > 100)

    def test_selftest_nonzero_on_failure(self):
        device = HarmonyDevice(MockTransport())
        device.selftest = lambda: {"ok": False, "checks": []}
        with mock.patch("harmony_use.cli.connect", return_value=device):
            code, _out = self.run_cli(["selftest", "--json"])
        self.assertEqual(code, 1)

    def test_main_module_exit_code(self):
        with mock.patch.object(cli_module, "main", return_value=7):
            with self.assertRaises(SystemExit) as ctx:
                runpy.run_module("harmony_use.__main__", run_name="__main__")
        self.assertEqual(ctx.exception.code, 7)



    def test_keys_does_not_require_connected_device(self):
        # Regression for GH#8: static keycode listing must not call connect().
        with mock.patch(
            "harmony_use.cli.connect", side_effect=AssertionError("must not connect")
        ):
            code, out = self.run_cli(["keys", "--json"])
        self.assertEqual(code, 0)
        self.assertIn('"ctrl"', out)

    def test_trailing_value_global_flags_and_double_dash_positional(self):
        # Regression for GH#8: trailing --target/--display/--hdc work, and
        # `--` preserves flag-like positional text such as `--json`.
        seen = {}
        transport = MockTransport()

        def fake_connect(target, hdc, safety):
            seen["target"] = target
            seen["hdc"] = hdc
            seen["dry_run"] = safety.dry_run
            return HarmonyDevice(transport, safety)

        with mock.patch("harmony_use.cli.connect", side_effect=fake_connect):
            code, out = self.run_cli(
                ["info", "--target", "192.0.2.42:5555", "--hdc", "/bin/hdc", "--json"]
            )
            self.assertEqual(code, 0, out)
            self.assertEqual(seen["target"], "192.0.2.42:5555")
            self.assertEqual(seen["hdc"], "/bin/hdc")

            code, out = self.run_cli(
                ["--target", "192.0.2.42:5555", "--dry-run", "type", "--", "--json"]
            )
            self.assertEqual(code, 0, out)
            self.assertIn('"dry_run": true', out)
            self.assertIn('"length": 6', out)


    def test_transport_flags_and_selftest_fallback_metadata(self):
        seen = {}
        transport = MockTransport()
        transport.transport_kind = "cli"
        transport.fallback_reason = "no running hdc server found (tried: 127.0.0.1:59999)"

        def fake_connect(target, hdc, safety, **kwargs):
            seen.update(kwargs)
            return HarmonyDevice(transport, safety)

        with mock.patch("harmony_use.cli.connect", side_effect=fake_connect):
            code, out = self.run_cli(
                ["selftest", "--transport", "auto", "--server-port", "59999", "--json"]
            )
            self.assertEqual(code, 0, out)
            self.assertEqual(seen["transport"], "auto")
            self.assertEqual(seen["server_port"], 59999)
            data = json.loads(out)
            self.assertEqual(data["transport"], "cli")
            self.assertIn("59999", data["fallback_reason"])


    def test_management_cli_readonly_and_admin_gating(self):
        from harmony_use.transport.base import CommandResult

        transport = MockTransport()

        def fake_connect(target, hdc, safety, **kwargs):
            return HarmonyDevice(transport, safety)

        # Read-only management commands work without --allow-device-admin
        with mock.patch("harmony_use.cli.connect", side_effect=fake_connect):
            code, out = self.run_cli(["top-app"])
            self.assertEqual(code, 0, out)
            self.assertEqual(out.strip(), "hishell0")

            code, out = self.run_cli(["app-info", "com.example.demo"])
            self.assertEqual(code, 0, out)
            self.assertIn("MainAbility", out)

            code, out = self.run_cli(["fport-ls", "--json"])
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(out), [])

            code, out = self.run_cli(["status"])
            self.assertEqual(code, 0, out)

            code, out = self.run_cli(["hilog", "--tag", "MyApp", "--lines", "10"])
            self.assertEqual(code, 0, out)

            # Admin commands fail when --allow-device-admin is not passed
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code, _out = self.run_cli(["install", "demo.hap"])
            self.assertEqual(code, 2)
            self.assertIn("--allow-device-admin", stderr.getvalue())

            # Admin commands succeed with --allow-device-admin
            code, out = self.run_cli(["--allow-device-admin", "install", "demo.hap", "--json"])
            self.assertEqual(code, 0, out)
            self.assertEqual(transport.calls[-1], ["host", "install", "-r", "demo.hap"])

            code, out = self.run_cli(["--allow-device-admin", "uninstall", "com.example.demo", "--json"])
            self.assertEqual(code, 0, out)

            code, out = self.run_cli(["--allow-device-admin", "push", "a.txt", "/data/local/tmp/a.txt", "--json"])
            self.assertEqual(code, 0, out)

            code, out = self.run_cli(["--allow-device-admin", "pull", "/data/local/tmp/a.txt", "b.txt", "--json"])
            self.assertEqual(code, 0, out)

            code, out = self.run_cli(["--allow-device-admin", "fport", "tcp:8080", "tcp:9090", "--reverse", "--json"])
            self.assertEqual(code, 0, out)
            self.assertEqual(transport.calls[-1], ["host", "rport", "tcp:9090", "tcp:8080"])

            code, out = self.run_cli(["--allow-device-admin", "fport-rm", "tcp:8080", "tcp:9090", "--json"])
            self.assertEqual(code, 0, out)

        # connect/disconnect must work without calling connect() (zero-device bootstrap)
        with (
            mock.patch("harmony_use.cli.connect", side_effect=AssertionError("must not resolve existing target")),
            mock.patch(
                "harmony_use.transport.run_global_host_command",
                return_value=CommandResult(0, "Connect OK\n", ""),
            ) as global_mock,
        ):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code, _out = self.run_cli(["connect", "192.0.2.5:5555"])
            self.assertEqual(code, 2)

            code, out = self.run_cli(["--allow-device-admin", "connect", "192.0.2.5:5555", "--json"])
            self.assertEqual(code, 0, out)
            self.assertEqual(global_mock.call_args.args[0], ["tconn", "192.0.2.5:5555"])

            with mock.patch.dict("os.environ", {"HARMONY_ALLOW_DEVICE_ADMIN": "1"}):
                code, out = self.run_cli(["disconnect", "192.0.2.5:5555", "--json"])
            self.assertEqual(code, 0, out)
            self.assertEqual(global_mock.call_args.args[0], ["tconn", "192.0.2.5:5555", "-remove"])

    def test_bridge_connect_requires_admin_and_init_passes_port_and_hdc(self):
        import os
        import tempfile

        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            code, _ = self.run_cli(["bridge", "--connect", "192.0.2.9:5555"])
        self.assertEqual(code, 2)
        self.assertIn("--allow-device-admin", stderr.getvalue())

        with mock.patch(
            "harmony_use.bridge.bridge_status",
            return_value={"running": False, "host": "127.0.0.1", "port": None, "targets": [], "error": "down"},
        ):
            code, out = self.run_cli(["bridge", "--status", "--connect", "192.0.2.9:5555", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["connected"], [])

        with (
            mock.patch("harmony_use.bridge.ensure_bridge", return_value={"ok": True, "running": True, "port": 8710, "targets": [], "connected": []}) as ensure,
            mock.patch("harmony_use.bridge.format_bridge_report", return_value="ok"),
        ):
            code, out = self.run_cli(
                ["--allow-device-admin", "bridge", "--connect", "192.0.2.9:5555", "--json"]
            )
            self.assertEqual(code, 0, out)
            self.assertEqual(ensure.call_args.kwargs["connect_addrs"], ["192.0.2.9:5555"])
            self.assertIsNotNone(ensure.call_args.kwargs["guard"])

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch(
                    "harmony_use.init_client.bridge_status",
                    return_value={"running": True, "host": "127.0.0.1", "port": 18710, "targets": ["pc:1"], "error": None},
                ),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                code = main(
                    [
                        "--server-port",
                        "18710",
                        "--hdc",
                        "/opt/hdc",
                        "init",
                        "workbuddy",
                        "--workbuddy-dir",
                        tmp,
                        "--json",
                    ]
                )
            self.assertEqual(code, 0)
            report = json.loads(stdout.getvalue())
            self.assertIn("--server-port", report["mcp_entry"]["args"])
            self.assertIn("18710", report["mcp_entry"]["args"])
            self.assertIn("--hdc", report["mcp_entry"]["args"])

        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                code, _ = self.run_cli(
                    ["init", "workbuddy", "--server-port", "70000", "--workbuddy-dir", tmp]
                )
            self.assertEqual(code, 2)
            self.assertIn("server_port", stderr.getvalue())
            self.assertEqual(os.listdir(tmp), [])

    def test_screenshot_path_alias_matches_out(self):
        import os
        import tempfile

        device = HarmonyDevice(MockTransport())
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "shot_alias.jpg")
            with self.connect_mock(device):
                code, out = self.run_cli(["screenshot", "--path", out_path, "--json"])
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertEqual(payload["path"], out_path)
            self.assertTrue(os.path.isfile(out_path))

    def test_ui_tree_window_name_max_elements_zero_and_launch_hint(self):
        transport = MockTransport()
        device = HarmonyDevice(transport)
        with self.connect_mock(device):
            code, out = self.run_cli(["ui-tree", "--window", "videoplayer0", "--max-elements", "0", "--no-merge-windows"])
            self.assertEqual(code, 0, out)
            dump_cmd = next(c for c in transport.calls if c[:2] == ["uitest", "dumpLayout"])
            self.assertIn("-w", dump_cmd)
            self.assertEqual(dump_cmd[dump_cmd.index("-w") + 1], "115")
            self.assertEqual(dump_cmd[dump_cmd.index("-m") + 1], "false")

            with contextlib.redirect_stderr(io.StringIO()) as err:
                code, _ = self.run_cli(["ui-tree", "--max-elements", "-1"])
            self.assertEqual(code, 2)
            self.assertIn("max_elements", err.getvalue())

            with (
                mock.patch.object(
                    device,
                    "launch_app",
                    side_effect=CommandExecutionError("bm dump failed", "bm dump -n videoplayer0", 1),
                ),
                mock.patch(
                    "harmony_use.perception.windows.resolve_window_bundle",
                    return_value="com.example.video",
                ),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                code, _ = self.run_cli(["launch", "videoplayer0"])
            self.assertEqual(code, 2)
            self.assertIn("com.example.video", err.getvalue())


if __name__ == "__main__":
    unittest.main()
