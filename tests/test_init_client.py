import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harmony_use.errors import ValidationError
from harmony_use.init_client import (
    _default_python_executable,
    build_workbuddy_mcp_entry,
    init_workbuddy,
)


class InitWorkBuddyTests(unittest.TestCase):
    def test_dry_run_performs_zero_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "harmony_use.init_client.bridge_status",
                return_value={"running": False, "host": "127.0.0.1", "port": None, "targets": [], "error": "down"},
            ):
                res = init_workbuddy(workbuddy_dir=tmp, dry_run=True)
            self.assertTrue(res["ok"])
            self.assertTrue(res["dry_run"])
            self.assertEqual(os.listdir(tmp), [])
            self.assertIn("harmony-use bridge", res["next_steps"][0])

    def test_atomic_merge_preserves_existing_servers_without_secret_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            mcp_path = Path(tmp) / "mcp.json"
            mcp_path.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "other-server": {
                                "command": "python3",
                                "args": ["other.py"],
                                "env": {"SECRET_COOKIE": "CANARY_COOKIE_SECRET"},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch(
                "harmony_use.init_client.bridge_status",
                return_value={"running": True, "host": "127.0.0.1", "port": 8710, "targets": ["pc:1"], "error": None},
            ):
                res = init_workbuddy(
                    workbuddy_dir=tmp,
                    mode="both",
                    transport="server",
                    profile="compact",
                    allow_device_admin=True,
                )
            self.assertTrue(res["ok"])
            self.assertNotIn("CANARY_COOKIE_SECRET", json.dumps(res))
            self.assertTrue((Path(tmp) / "skills" / "harmony-use" / "SKILL.md").is_file())
            merged = json.loads(mcp_path.read_text(encoding="utf-8"))
            self.assertEqual(merged["mcpServers"]["other-server"]["env"]["SECRET_COOKIE"], "CANARY_COOKIE_SECRET")
            hu = merged["mcpServers"]["harmony-use"]
            self.assertEqual(
                hu["args"],
                ["-m", "harmony_use.mcp.server", "--transport", "server", "--profile", "compact", "--allow-device-admin"],
            )

    def test_dry_run_matches_persisted_entry_and_skill_has_pythonpath(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "harmony_use.init_client.bridge_status",
                return_value={"running": True, "host": "127.0.0.1", "port": 18710, "targets": ["pc:1"], "error": None},
            ) as bs:
                dry = init_workbuddy(
                    workbuddy_dir=tmp,
                    dry_run=True,
                    server_port=18710,
                    hdc_path="/opt/hdc",
                    pythonpath="/real/src",
                )
                self.assertNotIn("--dry-run", dry["mcp_entry"]["args"])
                real = init_workbuddy(
                    workbuddy_dir=tmp,
                    server_port=18710,
                    hdc_path="/opt/hdc",
                    pythonpath="/real/src",
                )
            self.assertEqual(bs.call_args_list, [mock.call(port=18710), mock.call(port=18710)])
            merged = json.loads((Path(tmp) / "mcp.json").read_text(encoding="utf-8"))
            self.assertEqual(merged["mcpServers"]["harmony-use"], dry["mcp_entry"])
            self.assertEqual(real["mcp_entry"], dry["mcp_entry"])
            self.assertIn("--server-port", dry["mcp_entry"]["args"])
            self.assertIn("18710", dry["mcp_entry"]["args"])
            self.assertIn("--hdc", dry["mcp_entry"]["args"])
            skill = (Path(tmp) / "skills" / "harmony-use" / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("PYTHONPATH=/real/src", skill)
            self.assertIn("--server-port 18710 --hdc /opt/hdc", skill)
            self.assertIn("harmony-use bridge --port 18710", skill)

    def test_next_steps_preserve_port_hdc_pythonpath_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            mcp_path = Path(tmp) / "mcp.json"
            mcp_path.write_text("{}", encoding="utf-8")
            os.chmod(mcp_path, 0o640)
            before_mode = mcp_path.stat().st_mode & 0o777

            with mock.patch(
                "harmony_use.init_client.bridge_status",
                return_value={"running": False, "host": "127.0.0.1", "port": 18710, "targets": [], "error": "down"},
            ) as bs_down:
                stopped = init_workbuddy(
                    workbuddy_dir=tmp,
                    dry_run=True,
                    server_port=18710,
                    hdc_path="/opt/hdc",
                    pythonpath="/real/src",
                )
            bs_down.assert_called_once_with(port=18710)
            self.assertIn("harmony-use bridge --port 18710", stopped["next_steps"][0])

            for mode in ("both", "mcp"):
                with (
                    mock.patch(
                        "harmony_use.init_client.bridge_status",
                        return_value={"running": True, "host": "127.0.0.1", "port": 18710, "targets": [], "error": None},
                    ),
                    mock.patch("harmony_use.init_client.os.chmod", wraps=os.chmod) as chmod_mock,
                ):
                    res = init_workbuddy(
                        workbuddy_dir=tmp,
                        mode=mode,
                        server_port=18710,
                        hdc_path="/opt/hdc",
                        pythonpath="/real/src",
                    )
                self.assertIn("PYTHONPATH=/real/src", res["next_steps"][0])
                self.assertIn("--server-port 18710", res["next_steps"][0])
                self.assertIn("--hdc /opt/hdc", res["next_steps"][0])
                self.assertIn("--allow-device-admin connect <ip:port>", res["next_steps"][0])
                chmod_mock.assert_any_call(mock.ANY, before_mode)
                self.assertEqual(mcp_path.stat().st_mode & 0o777, before_mode)

    def test_python_selection_and_server_port_validation(self):
        with (
            mock.patch("harmony_use.init_client.sys.executable", "/tmp/myvenv/bin/python3"),
            mock.patch("harmony_use.init_client.os.path.exists", return_value=True),
            mock.patch("harmony_use.init_client.os.access", return_value=True),
        ):
            self.assertEqual(_default_python_executable(), "/tmp/myvenv/bin/python3")

        with (
            mock.patch(
                "harmony_use.init_client.sys.executable",
                "/data/service/hnp/python.org/python_3.12/bin/python3.12",
            ),
            mock.patch("harmony_use.init_client.os.path.exists", return_value=True),
            mock.patch("harmony_use.init_client.os.access", return_value=True),
        ):
            self.assertEqual(_default_python_executable(), "/data/service/hnp/bin/python3")

        for bad_port in (0, 65536, True, "8710"):
            with self.assertRaises(ValidationError):
                build_workbuddy_mcp_entry(server_port=bad_port)

    def test_malformed_mcp_does_not_write_skill_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "mcp.json").write_text("{bad", encoding="utf-8")
            with mock.patch(
                "harmony_use.init_client.bridge_status",
                return_value={"running": True, "host": "127.0.0.1", "port": 8710, "targets": [], "error": None},
            ):
                with self.assertRaises(ValidationError):
                    init_workbuddy(workbuddy_dir=tmp, mode="both")
            self.assertFalse((Path(tmp) / "skills" / "harmony-use" / "SKILL.md").exists())

    def test_modes_and_malformed_mcp_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "harmony_use.init_client.bridge_status",
                return_value={"running": True, "host": "127.0.0.1", "port": 8710, "targets": [], "error": None},
            ):
                skill_only = init_workbuddy(workbuddy_dir=tmp, mode="skill")
                self.assertIsNone(skill_only["mcp_path"])
                self.assertFalse((Path(tmp) / "mcp.json").exists())

                (Path(tmp) / "mcp.json").write_text("{bad json", encoding="utf-8")
                with self.assertRaises(ValidationError):
                    init_workbuddy(workbuddy_dir=tmp, mode="mcp")

        with self.assertRaises(ValidationError):
            init_workbuddy(mode="invalid")
        with self.assertRaises(ValidationError):
            init_workbuddy(profile="invalid")


if __name__ == "__main__":
    unittest.main()
