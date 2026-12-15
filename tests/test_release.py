"""Check the public CLI surface without invoking HDC."""

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from harmony_use import __version__, cli
from harmony_use.mcp import server
from harmony_use.probe import ProbeReport, ProbeResult
from harmony_use.transport.trace import emit_trace


class ReleaseTests(unittest.TestCase):
    def test_version_without_connecting(self):
        for module, command in ((cli, "harmony-use"), (server, "harmony-use-mcp")):
            with self.subTest(command=command), redirect_stdout(io.StringIO()) as out:
                with self.assertRaises(SystemExit) as rc:
                    module.main(["--version"])
                self.assertEqual(rc.exception.code, 0)
                self.assertEqual(out.getvalue().strip(), f"{command} {__version__}")

    def test_trace_allows_only_timing_metadata(self):
        with (
            patch.dict(os.environ, {"HARMONY_TRACE": "1"}, clear=True),
            redirect_stderr(io.StringIO()) as out,
        ):
            for kind in ("cli", "server"):
                emit_trace(
                    kind,
                    "shell",
                    12,
                    target="private-device",
                    cmd="echo private",
                    error="private failure",
                    extra={"reconnected": "1", "path": "private"},
                )
        self.assertNotIn("private", out.getvalue())
        self.assertEqual(out.getvalue().count("error=1 reconnected=1"), 2)

    def test_community_output_excludes_local_details(self):
        report = ProbeReport(
            fingerprint={"target": "private-device", "model": "Example"},
            results=[ProbeResult("shell-exec", "test", "L0", "no", "private output")],
        )
        with (
            patch("harmony_use.cli.connect"),
            patch("harmony_use.probe.run_probes", return_value=report),
            patch("harmony_use.probe.save_report", return_value="/private/report.json"),
            redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(cli.main(["probe", "--report", "--save"]), 0)
        self.assertIn("| shell-exec | L0 | no |", out.getvalue())
        self.assertIn("Example", out.getvalue())
        self.assertNotIn("private", out.getvalue())
        self.assertEqual(report.results[0].evidence, "private output")

    def test_mixing_public_and_private_output_stops_before_connect(self):
        for extra in (["--json"], ["--diff", "old.json"]):
            with (
                patch("harmony_use.cli.connect") as connect,
                redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as rc:
                    cli.main(["probe", "--report", *extra])
                self.assertEqual(rc.exception.code, 2)
                connect.assert_not_called()

    def test_mcp_tool_counts_and_version_match_release(self):
        self.assertEqual(__version__, "0.4.0")
        self.assertEqual(len(server.MCPServer().tool_list()), 34)
        self.assertEqual(len(server.MCPServer(allow_device_admin=True).tool_list()), 42)

    def test_examples_dry_run_offline_without_subprocesses(self):
        import pathlib
        import runpy
        import subprocess
        import sys

        examples_dir = pathlib.Path(__file__).resolve().parents[1] / "examples"
        scripts = sorted(
            p for p in examples_dir.glob("[a-z]*.py") if p.is_file()
        )
        self.assertEqual(len(scripts), 12)
        for script in scripts:
            with (
                self.subTest(example=script.name),
                patch.object(sys, "argv", [str(script), "--dry-run"]),
                patch.object(subprocess, "run", side_effect=AssertionError("unexpected subprocess")),
                patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected Popen")),
                patch("sys.path", [str(examples_dir), *sys.path]),
                redirect_stdout(io.StringIO()),
            ):
                try:
                    runpy.run_path(str(script), run_name="__main__")
                except SystemExit as exc:
                    self.assertIn(exc.code, (0, None))
