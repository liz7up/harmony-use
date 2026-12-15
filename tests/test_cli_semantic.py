"""Unit tests for semantic CLI commands, stdin, display resolution, and exit codes."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harmony_use.cli import main
from harmony_use.device import HarmonyDevice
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
                    "bundleName": "test.app",
                    "hostWindowId": "72",
                    "displayId": "0",
                    "bounds": "[0,0][1000,1000]",
                },
                "children": list(children),
            }
        ],
    }


def _run_cli(argv, transport, *, stdin_bytes=b""):
    stdout = io.StringIO()
    stderr = io.StringIO()
    fake_stdin = io.TextIOWrapper(io.BytesIO(stdin_bytes), encoding="utf-8", errors="surrogateescape")

    def fake_connect(target=None, hdc_path=None, safety=None, **kw):
        return HarmonyDevice(transport, safety=safety)

    with (
        mock.patch("harmony_use.cli.connect", side_effect=fake_connect),
        mock.patch.object(sys, "stdin", fake_stdin),
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
    ):
        rc = main(argv)
    return rc, stdout.getvalue(), stderr.getvalue()


class CliSemanticTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()

    def test_explicit_display_zero_vs_locator_display_conflict(self):
        # Unspecified --display inherits locator's display_id=1 (no conflict)
        # Explicit --display 0 conflicts with locator display_id=1 -> exit 2 on stderr
        rc, out, err = _run_cli(
            [
                "find",
                "--display",
                "0",
                "--locator",
                '{"text":"OK","display_id":1}',
                "--json",
            ],
            self.transport,
        )
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertEqual(self.transport.calls, [])
        payload = json.loads(err)
        self.assertEqual(payload["type"], "ValidationError")

    def test_find_zero_match_exits_zero_and_expect_failure_exits_one_on_stdout(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout()):
            rc, out, err = _run_cli(
                ["find", "--locator", '{"text":"CANARY_NONE","bundle_name":"test.app"}', "--json"],
                self.transport,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(err, "")
            data = json.loads(out)
            self.assertTrue(data["ok"])
            self.assertEqual(data["total_count"], 0)

            rc2, out2, err2 = _run_cli(
                [
                    "expect",
                    "--locator",
                    '{"text":"CANARY_NONE","bundle_name":"test.app"}',
                    "--state",
                    "present",
                    "--timeout",
                    "0",
                    "--json",
                ],
                self.transport,
            )
            self.assertEqual(rc2, 1)
            self.assertEqual(err2, "")
            data2 = json.loads(out2)
            self.assertFalse(data2["ok"])
            self.assertEqual(data2["reason"], "element_not_found")
            self.assertNotIn("CANARY_NONE", out2)

    def test_click_element_locator_mutex_and_dry_run(self):
        # --locator + --exact -> exit 2
        rc, out, err = _run_cli(
            ["click-element", "--locator", '{"text":"OK"}', "--exact", "--json"],
            self.transport,
        )
        self.assertEqual(rc, 2)
        self.assertEqual(self.transport.calls, [])

        # --ref + --timeout -> exit 2
        rc2, out2, err2 = _run_cli(
            ["click-element", "--ref", "1", "--timeout", "5", "--json"],
            self.transport,
        )
        self.assertEqual(rc2, 2)

        btn = {
            "attributes": {
                "type": "Button",
                "text": "OK",
                "bounds": "[10,10][110,60]",
                "visible": "true",
                "enabled": "true",
                "clickable": "true",
            },
            "children": [],
        }
        with mock.patch("tests.mock_transport.LAYOUT", _layout(btn)):
            rc3, out3, err3 = _run_cli(
                [
                    "click-element",
                    "--locator",
                    '{"text":"OK","bundle_name":"test.app"}',
                    "--timeout",
                    "0",
                    "--dry-run",
                    "--json",
                ],
                self.transport,
            )
        self.assertEqual(rc3, 0)
        self.assertEqual(json.loads(out3)["dispatch"], "dry_run")

    def test_fill_stdin_exact_utf8_and_rejects_trailing_newline(self):
        ti = {
            "attributes": {
                "type": "TextInput",
                "text": "方案A12",
                "hint": "PROBE_INPUT",
                "bounds": "[10,10][210,60]",
                "visible": "true",
                "enabled": "true",
                "accessibilityId": "11",
            },
            "children": [],
        }
        # Exact UTF-8 without trailing newline succeeds (already_matched)
        with mock.patch("tests.mock_transport.LAYOUT", _layout(ti)):
            rc, out, err = _run_cli(
                [
                    "fill",
                    "--locator",
                    '{"element_type":"TextInput","bundle_name":"test.app"}',
                    "--value-stdin",
                    "--json",
                ],
                self.transport,
                stdin_bytes="方案A12".encode("utf-8"),
            )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["reason"], "already_matched")

        # Trailing newline is NOT stripped -> rejected with exit 2
        rc2, out2, err2 = _run_cli(
            [
                "fill",
                "--locator",
                '{"element_type":"TextInput","bundle_name":"test.app"}',
                "--value-stdin",
                "--json",
            ],
            self.transport,
            stdin_bytes="方案A12\n".encode("utf-8"),
        )
        self.assertEqual(rc2, 2)
        self.assertNotIn("方案A12", err2)

    def test_cli_post_dispatch_fill_and_scroll_errors_preserve_dispatch_and_redact(self):
        from harmony_use.errors import CommandExecutionError

        ti = {
            "attributes": {
                "type": "TextInput",
                "text": "",
                "hint": "PROBE_INPUT",
                "bounds": "[10,10][210,60]",
                "visible": "true",
                "enabled": "true",
                "focused": "true",
                "accessibilityId": "11",
            },
            "children": [],
        }
        secret = "CANARY_CLI_FILL_99"
        real_recv = self.transport.recv_file
        attempts = 0

        def flaky_recv(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise CommandExecutionError("lost", returncode=1)
            return real_recv(*args, **kwargs)

        with mock.patch("tests.mock_transport.LAYOUT", _layout(ti)), mock.patch.object(
            self.transport, "recv_file", side_effect=flaky_recv
        ):
            rc, out, err = _run_cli(
                [
                    "fill",
                    "--locator",
                    '{"element_type":"TextInput","bundle_name":"test.app"}',
                    "--value",
                    secret,
                    "--mode",
                    "uitest",
                    "--json",
                ],
                self.transport,
            )
        self.assertEqual(rc, 1)
        payload = json.loads(out)
        self.assertEqual(payload["dispatch"], "dispatched")
        self.assertNotIn(secret, out + err)

        # Scroll post-dispatch disconnect -> exit 1 + steps=1 + dispatch="dispatched"
        row = {
            "attributes": {
                "type": "List",
                "resourceId": "rows",
                "scrollable": "true",
                "enabled": "true",
                "visible": "true",
                "bounds": "[10,10][400,500]",
            },
            "children": [
                {
                    "attributes": {
                        "type": "ListItem",
                        "accessibilityId": "row0",
                        "bounds": "[10,20][400,100]",
                        "visible": "true",
                        "enabled": "true",
                    },
                    "children": [
                        {
                            "attributes": {
                                "type": "Text",
                                "text": "a",
                                "bounds": "[20,25][200,90]",
                                "visible": "true",
                                "enabled": "true",
                            },
                            "children": [],
                        }
                    ],
                }
            ],
        }
        attempts = 0
        with mock.patch("tests.mock_transport.LAYOUT", _layout(row)), mock.patch.object(
            self.transport, "recv_file", side_effect=flaky_recv
        ):
            rc2, out2, err2 = _run_cli(
                [
                    "scroll-into-view",
                    "--locator",
                    '{"text":"b","bundle_name":"test.app"}',
                    "--container",
                    '{"resource_id":"rows","bundle_name":"test.app"}',
                    "--json",
                ],
                self.transport,
            )
        self.assertEqual(rc2, 1)
        payload2 = json.loads(out2)
        self.assertEqual((payload2["steps"], payload2["dispatch"]), (1, "dispatched"))

        # Second scroll pre-dispatch disconnect -> exit 1 + steps=1 + dispatch="dispatched"
        shell = self.transport.shell

        def broken(argv, **kw):
            if argv[0] == "uinput" and any(c[0] == "uinput" for c in self.transport.calls[:-1]):
                raise CommandExecutionError("gone", returncode=1, stdout="[Fail]target not found")
            return shell(argv, **kw)

        self.transport.calls.clear()
        with mock.patch("tests.mock_transport.LAYOUT", _layout(row)), mock.patch.object(
            self.transport, "shell", side_effect=broken
        ):
            rc3, out3, err3 = _run_cli(
                [
                    "scroll-into-view",
                    "--locator",
                    '{"text":"b","bundle_name":"test.app"}',
                    "--container",
                    '{"resource_id":"rows","bundle_name":"test.app"}',
                    "--json",
                ],
                self.transport,
            )
        self.assertEqual(rc3, 1, (out3, err3))
        payload3 = json.loads(out3)
        self.assertEqual((payload3["steps"], payload3["dispatch"]), (1, "dispatched"))

    def test_count_vs_text_equals_value_parsing_and_failure_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = Path(tmp) / "f"
            with mock.patch("tests.mock_transport.LAYOUT", _layout()):
                rc, out, err = _run_cli(
                    [
                        "expect",
                        "--locator",
                        '{"text":"Missing","bundle_name":"test.app"}',
                        "--state",
                        "count",
                        "--value",
                        "0",
                        "--timeout",
                        "0",
                        "--failure-dir",
                        str(cap),
                        "--save-failure-layout",
                        "--json",
                    ],
                    self.transport,
                )
            self.assertEqual(rc, 0)
            self.assertFalse(cap.exists())

            # --save-failure-layout without --failure-dir -> exit 2
            rc2, _, _ = _run_cli(
                [
                    "find",
                    "--locator",
                    '{"text":"Missing"}',
                    "--save-failure-layout",
                    "--json",
                ],
                self.transport,
            )
            self.assertEqual(rc2, 2)
