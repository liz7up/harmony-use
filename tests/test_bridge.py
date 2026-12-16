import unittest
from unittest import mock

from harmony_use.bridge import bridge_status, default_bridge_port, ensure_bridge
from harmony_use.errors import BlockedActionError, TransportError, ValidationError
from harmony_use.transport.base import CommandResult


class BridgeTests(unittest.TestCase):
    def test_status_running_and_stopped(self):
        with (
            mock.patch("harmony_use.bridge.discover_hdc_server", return_value=("127.0.0.1", 18710, b"OHOS HDC")),
            mock.patch("harmony_use.bridge.list_server_targets", return_value=["192.0.2.1:5555"]),
        ):
            st = bridge_status()
        self.assertTrue(st["running"])
        self.assertEqual(st["port"], 18710)
        self.assertEqual(st["targets"], ["192.0.2.1:5555"])

        with mock.patch("harmony_use.bridge.discover_hdc_server", side_effect=TransportError("none")):
            st_off = bridge_status(port=8710)
        self.assertFalse(st_off["running"])
        self.assertEqual(st_off["targets"], [])

        with self.assertRaises(ValidationError):
            bridge_status(port=70000)

    def test_ensure_bridge_reuses_healthy_server_without_spawning(self):
        with (
            mock.patch(
                "harmony_use.bridge.bridge_status",
                return_value={"running": True, "host": "127.0.0.1", "port": 8710, "targets": ["pc:1"], "error": None},
            ),
            mock.patch("harmony_use.bridge.subprocess.Popen") as popen_mock,
            mock.patch("harmony_use.bridge.run_server_global_command", return_value=CommandResult(0, "Connect OK", "")) as gcmd,
            mock.patch("harmony_use.bridge.list_server_targets", return_value=["pc:1", "192.0.2.9:5555"]),
        ):
            from harmony_use.models import SafetyConfig
            from harmony_use.safety.guard import SafetyGuard

            res = ensure_bridge(
                connect_addrs=["192.0.2.9:5555"],
                guard=SafetyGuard(SafetyConfig(allow_device_admin=True)),
            )
        popen_mock.assert_not_called()
        gcmd.assert_called_once_with(["tconn", "192.0.2.9:5555"], host="127.0.0.1", port=8710, check=True)
        self.assertTrue(res["ok"])
        self.assertFalse(res["started"])
        self.assertEqual(res["connected"], ["192.0.2.9:5555"])

    def test_ensure_bridge_dry_run_and_sandbox_error(self):
        with (
            mock.patch(
                "harmony_use.bridge.bridge_status",
                return_value={"running": False, "host": "127.0.0.1", "port": None, "targets": [], "error": "down"},
            ),
            mock.patch("harmony_use.bridge.discover_hdc", return_value="/tools/hdc"),
            mock.patch("harmony_use.bridge.default_bridge_port", return_value=18710),
            mock.patch("harmony_use.bridge.subprocess.Popen") as popen_mock,
        ):
            dry = ensure_bridge(dry_run=True)
        popen_mock.assert_not_called()
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["command"], ["/tools/hdc", "-m", "-s", "127.0.0.1:18710"])

        fake_proc = mock.Mock()
        fake_proc.poll.return_value = 1
        with (
            mock.patch(
                "harmony_use.bridge.bridge_status",
                return_value={"running": False, "host": "127.0.0.1", "port": None, "targets": [], "error": "down"},
            ),
            mock.patch("harmony_use.bridge.discover_hdc", return_value="/tools/hdc"),
            mock.patch("harmony_use.bridge.probe_hdc_banner", return_value=None),
            mock.patch("harmony_use.bridge.subprocess.Popen", return_value=fake_proc),
            mock.patch("harmony_use.bridge._read_log_excerpt", return_value="[E001105] Unsupport option [s]"),
        ):
            with self.assertRaisesRegex(TransportError, "HiShell"):
                ensure_bridge(port=18710, timeout_s=1.0)

    def test_ensure_bridge_detached_spawn_succeeds(self):
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        with (
            mock.patch(
                "harmony_use.bridge.bridge_status",
                return_value={"running": False, "host": "127.0.0.1", "port": None, "targets": [], "error": "down"},
            ),
            mock.patch("harmony_use.bridge.discover_hdc", return_value="/tools/hdc"),
            mock.patch("harmony_use.bridge.probe_hdc_banner", side_effect=[None, b"OHOS HDC"]),
            mock.patch("harmony_use.bridge.subprocess.Popen", return_value=fake_proc) as popen_mock,
            mock.patch("harmony_use.bridge.list_server_targets", return_value=[]),
            mock.patch("harmony_use.bridge.time.sleep"),
        ):
            res = ensure_bridge(port=18710, timeout_s=2.0)
        self.assertTrue(res["ok"])
        self.assertTrue(res["started"])
        self.assertEqual(res["port"], 18710)
        self.assertTrue(popen_mock.call_args.kwargs["start_new_session"])

    def test_connect_requires_device_admin_and_report_handles_missing_port(self):
        with mock.patch(
            "harmony_use.bridge.bridge_status",
            return_value={"running": False, "host": "127.0.0.1", "port": None, "targets": [], "error": "down"},
        ):
            with self.assertRaises(BlockedActionError):
                ensure_bridge(connect_addrs=["192.0.2.9:5555"])
            with self.assertRaises(BlockedActionError):
                ensure_bridge(connect_addrs=["192.0.2.9:5555"], dry_run=True)
        from harmony_use.bridge import format_bridge_report

        text = format_bridge_report({"running": False, "port": None, "targets": [], "next_steps": []})
        self.assertIn("(127.0.0.1)", text)
        self.assertNotIn("None", text)

        with mock.patch(
            "harmony_use.bridge.bridge_status",
            return_value={"running": True, "host": "127.0.0.1", "port": 18710, "targets": ["pc:1"], "error": None},
        ):
            status_res = ensure_bridge(connect_addrs=["192.0.2.9:5555"], status_only=True)
        self.assertTrue(status_res["ok"])
        self.assertEqual(status_res["connected"], [])


if __name__ == "__main__":
    unittest.main()
