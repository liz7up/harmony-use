import unittest
from unittest import mock

from harmony_use.device import HarmonyDevice
from harmony_use.errors import BlockedActionError, HarmonyUseError, ValidationError
from harmony_use.models import SafetyConfig
from harmony_use.transport.base import CommandResult

from tests.mock_transport import MockTransport


class ManagementTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()
        self.device = HarmonyDevice(
            self.transport, SafetyConfig(allow_device_admin=True)
        )
        self.safe_device = HarmonyDevice(
            self.transport, SafetyConfig(allow_device_admin=False)
        )

    def test_safety_config_positional_backward_compat(self):
        cfg = SafetyConfig(frozenset({18}), True, True, True)
        self.assertEqual(cfg.blocked_keycodes, frozenset({18}))
        self.assertTrue(cfg.allow_blocked_keys)
        self.assertTrue(cfg.hitl_guard)
        self.assertTrue(cfg.dry_run)
        self.assertFalse(cfg.allow_device_admin)

    def test_admin_gating_blocks_all_admin_actions(self):
        admin_calls = [
            lambda: self.safe_device.connect_wireless("192.0.2.2:5555"),
            lambda: self.safe_device.disconnect_wireless("192.0.2.2:5555"),
            lambda: self.safe_device.install_app("app.hap"),
            lambda: self.safe_device.uninstall_app("com.example.demo"),
            lambda: self.safe_device.push_file("local.txt", "/data/local/tmp/a.txt"),
            lambda: self.safe_device.pull_file("/data/local/tmp/a.txt", "local.txt"),
            lambda: self.safe_device.forward_port("tcp:8080", "tcp:8080"),
            lambda: self.safe_device.remove_port_forward("tcp:8080", "tcp:8080"),
        ]
        for fn in admin_calls:
            with self.assertRaises(BlockedActionError) as ctx:
                fn()
            self.assertIsInstance(ctx.exception, HarmonyUseError)
            self.assertIn("--allow-device-admin", str(ctx.exception))

    def test_wireless_connect_and_disconnect_with_hitl_and_dry_run(self):
        hitl_device = HarmonyDevice(
            self.transport,
            SafetyConfig(hitl_guard=True, allow_device_admin=True),
        )
        res_conn = hitl_device.connect_wireless("192.0.2.10:5555")
        self.assertTrue(res_conn.ok)
        self.assertEqual(self.transport.calls[-1], ["host", "tconn", "192.0.2.10:5555"])

        res_disconn = hitl_device.disconnect_wireless("192.0.2.10:5555")
        self.assertTrue(res_disconn.ok)
        self.assertEqual(
            self.transport.calls[-1], ["host", "tconn", "192.0.2.10:5555", "-remove"]
        )
        # Neither connect nor disconnect should have polled MultimodalInput for HITL
        self.assertFalse(
            any("MultimodalInput" in call for call in self.transport.calls)
        )

        dry_device = HarmonyDevice(
            self.transport,
            SafetyConfig(dry_run=True, allow_device_admin=True),
        )
        before = len(self.transport.calls)
        dry_res = dry_device.connect_wireless("192.0.2.10:5555")
        self.assertTrue(dry_res.detail["dry_run"])
        self.assertEqual(len(self.transport.calls), before)

    def test_install_and_uninstall_cli_and_server_transport(self):
        self.device.install_app("entry.hap", replace=True)
        self.assertEqual(self.transport.calls[-1], ["host", "install", "-r", "entry.hap"])

        self.device.install_app("entry.hap", replace=False)
        self.assertEqual(self.transport.calls[-1], ["host", "install", "entry.hap"])

        self.device.uninstall_app("com.example.demo")
        self.assertEqual(self.transport.calls[-1], ["host", "uninstall", "com.example.demo"])

        # Server transport must upload via send_file + bm install -p + rm -f cleanup
        server_transport = MockTransport()
        server_transport.transport_kind = "server"
        srv_device = HarmonyDevice(
            server_transport, SafetyConfig(allow_device_admin=True)
        )
        srv_device.install_app("entry.hap", replace=True)
        self.assertEqual(server_transport.calls[0][0:3], ["file", "send", "entry.hap"])
        remote_tmp = server_transport.calls[0][3]
        self.assertTrue(remote_tmp.startswith("/data/local/tmp/hu_install_"))
        self.assertEqual(server_transport.calls[1], ["bm", "install", "-r", "-p", remote_tmp])
        self.assertEqual(server_transport.calls[2], ["rm", "-f", remote_tmp])

    def test_top_app_parses_focused_window_name_and_app_info(self):
        self.assertEqual(self.safe_device.top_app(), "hishell0")
        info = self.safe_device.app_info("com.example.demo")
        self.assertIn("MainAbility", info)

    def test_push_pull_and_port_forwards(self):
        self.device.push_file("local.bin", "/data/local/tmp/local.bin")
        self.assertEqual(
            self.transport.calls[-1], ["file", "send", "local.bin", "/data/local/tmp/local.bin"]
        )
        self.device.pull_file("/data/local/tmp/local.bin", "out.bin")
        self.assertEqual(
            self.transport.calls[-1], ["file", "recv", "/data/local/tmp/local.bin", "out.bin"]
        )

        self.device.forward_port("tcp:8080", "tcp:9090")
        self.assertEqual(self.transport.calls[-1], ["host", "fport", "tcp:8080", "tcp:9090"])

        self.device.forward_port("tcp:8080", "tcp:9090", reverse=True)
        self.assertEqual(self.transport.calls[-1], ["host", "rport", "tcp:9090", "tcp:8080"])

        self.device.remove_port_forward("tcp:8080", "tcp:9090")
        self.assertEqual(
            self.transport.calls[-1], ["host", "fport", "rm", "tcp:8080", "tcp:9090"]
        )

        self.transport.host_command = mock.Mock(
            return_value=CommandResult(0, "[Empty]\n", "")
        )
        self.assertEqual(self.safe_device.list_port_forwards(), [])
        self.transport.host_command = mock.Mock(
            return_value=CommandResult(0, "1001 tcp:8080 tcp:9090 [Forward]\n", "")
        )
        self.assertEqual(
            self.safe_device.list_port_forwards(),
            ["1001 tcp:8080 tcp:9090 [Forward]"],
        )

    def test_system_status_uses_named_services(self):
        self.transport.shell = mock.Mock(return_value=CommandResult(0, "up 1 day\n", ""))
        out = self.safe_device.system_status()
        self.assertEqual(out, "up 1 day\n")
        cmd = self.transport.shell.call_args[0][0]
        self.assertEqual(cmd[:2], ["sh", "-c"])
        self.assertIn("BatteryService", cmd[2])
        self.assertIn("ThermalService", cmd[2])
        self.assertNotIn("3299", cmd[2])

    def test_hilog_privacy_filter_and_validation(self):
        with self.assertRaises(ValidationError):
            self.device.hilog(lines=100)
        with self.assertRaises(ValidationError):
            self.device.hilog(lines=100, tag="   ", domain="")
        with self.assertRaises(ValidationError):
            self.device.hilog(lines=True, tag="MyApp")
        with self.assertRaises(ValidationError):
            self.device.hilog(lines="abc", tag="MyApp")
        with self.assertRaises(ValidationError):
            self.device.hilog(tag="MyApp", level="INVALID")
        with self.assertRaises(ValidationError):
            self.device.hilog(tag="-x")

        self.transport.shell = mock.Mock(
            return_value=CommandResult(0, "\n".join(f"line {i}" for i in range(500)), "")
        )
        out = self.device.hilog(lines=999, level="error", tag="MyApp", regex="boom")
        self.assertEqual(len(out.splitlines()), 200)
        self.assertEqual(out.splitlines()[-1], "line 499")
        cmd = self.transport.shell.call_args[0][0]
        self.assertEqual(cmd[:2], ["sh", "-c"])
        self.assertIn("hilog -x -L E -T MyApp -e boom | tail -n 200", cmd[2])

    def test_flag_injection_rejected(self):
        with self.assertRaises(ValidationError):
            self.device.install_app("-bad.hap")
        with self.assertRaises(ValidationError):
            self.device.uninstall_app("-k")
        with self.assertRaises(ValidationError):
            self.device.connect_wireless("-remove")
        with self.assertRaises(ValidationError):
            self.device.push_file("-local", "/data/local/tmp/x")
        with self.assertRaises(ValidationError):
            self.device.forward_port("-rev", "tcp:8080")


    def test_run_global_host_command_cli_and_auto_fallback(self):
        from harmony_use.errors import TransportError
        from harmony_use.transport import run_global_host_command

        with mock.patch(
            "harmony_use.transport.run_hdc_global_command",
            return_value=CommandResult(0, "Connect OK", ""),
        ) as cli_mock:
            res = run_global_host_command(["tconn", "192.0.2.5:5555"], transport="cli")
            self.assertEqual(res.stdout, "Connect OK")
            cli_mock.assert_called_once()

        with (
            mock.patch(
                "harmony_use.transport.run_server_global_command",
                side_effect=TransportError("no server"),
            ),
            mock.patch(
                "harmony_use.transport.run_hdc_global_command",
                return_value=CommandResult(0, "Connect OK", ""),
            ) as cli_mock,
        ):
            res = run_global_host_command(["tconn", "192.0.2.5:5555"], transport="auto")
            self.assertEqual(res.stdout, "Connect OK")
            cli_mock.assert_called_once()

    def test_low_level_actions_fail_closed_without_enabled_guard(self):
        from harmony_use.actions import apps as app_actions
        from harmony_use.actions import management as mgmt_actions
        from harmony_use.safety.guard import SafetyGuard

        blocked_calls = [
            lambda g: app_actions.install_app(self.transport, "app.hap", guard=g),
            lambda g: app_actions.uninstall_app(self.transport, "com.example.demo", guard=g),
            lambda g: mgmt_actions.connect_wireless(self.transport, "192.0.2.2:5555", guard=g),
            lambda g: mgmt_actions.disconnect_wireless(self.transport, "192.0.2.2:5555", guard=g),
            lambda g: mgmt_actions.push_file(self.transport, "a.bin", "/data/local/tmp/a.bin", guard=g),
            lambda g: mgmt_actions.pull_file(self.transport, "/data/local/tmp/a.bin", "a.bin", guard=g),
            lambda g: mgmt_actions.forward_port(self.transport, "tcp:8080", "tcp:8080", guard=g),
            lambda g: mgmt_actions.remove_port_forward(self.transport, "tcp:8080", "tcp:8080", guard=g),
        ]
        for fn in blocked_calls:
            for disabled_guard in (None, SafetyConfig(allow_device_admin=False)):
                with self.assertRaises(BlockedActionError):
                    fn(disabled_guard)
        self.assertEqual(self.transport.calls, [])

        for enabled_guard in (
            SafetyConfig(allow_device_admin=True),
            SafetyGuard(SafetyConfig(allow_device_admin=True)),
        ):
            for fn in blocked_calls:
                fn(enabled_guard)
        self.assertEqual(len(self.transport.calls), 16)


if __name__ == "__main__":
    unittest.main()
