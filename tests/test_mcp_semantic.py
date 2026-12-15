"""Unit tests for semantic MCP tools, validation priority, and stdio roundtrip."""

import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from harmony_use.device import HarmonyDevice
from harmony_use.mcp.server import MCPServer
from harmony_use.models import SafetyConfig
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


class McpSemanticTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()
        self.device = HarmonyDevice(self.transport)
        self.server = MCPServer(self.device)

    def _call(self, name, **arguments):
        return self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )["result"]

    def test_validation_rejects_bad_nested_args_without_device_io(self):
        factory = mock.Mock()
        server = MCPServer(device_factory=factory)
        bad_calls = [
            ("click_element", {"locator": {"text": "OK"}, "exact": True}),
            ("click_element", {"locator": {"text": "OK"}, "display_id": 0}),
            ("click_element", {"text": "OK", "timeout_s": 5}),
            ("find_elements", {"locator": {"element_type": "Button", "exact": True}}),
            ("wait_for_element", {"locator": {"text": "OK"}, "state": "count", "value": True}),
            ("fill_element", {"locator": {"text": "OK"}, "value": "line1\nline2"}),
            (
                "scroll_into_view",
                {
                    "locator": {"text": "A", "bundle_name": "a"},
                    "container": {"text": "B", "bundle_name": "b"},
                },
            ),
        ]
        for name, args in bad_calls:
            res = server.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": args},
                }
            )["result"]
            self.assertTrue(res["isError"], msg=f"{name} {args}")
        factory.assert_not_called()

    def test_semantic_results_and_redaction_and_post_error_ping(self):
        with mock.patch("tests.mock_transport.LAYOUT", _layout()):
            ok_find = self._call(
                "find_elements", locator={"text": "CANARY_ABSENT", "bundle_name": "test.app"}
            )
            self.assertFalse(ok_find["isError"])
            self.assertEqual(json.loads(ok_find["content"][0]["text"])["total_count"], 0)

            fail_expect = self._call(
                "expect_element",
                locator={"text": "CANARY_ABSENT", "bundle_name": "test.app"},
                timeout_s=0,
            )
            self.assertTrue(fail_expect["isError"])
            txt = fail_expect["content"][0]["text"]
            self.assertNotIn("CANARY_ABSENT", txt)
            self.assertEqual(json.loads(txt)["reason"], "element_not_found")

        ping = self.server.handle({"jsonrpc": "2.0", "id": 99, "method": "ping"})
        self.assertEqual(ping["result"], {})

    def test_stdio_subprocess_roundtrip_with_clean_stdout(self):
        env = dict(os.environ, PYTHONPATH="src")
        proc = subprocess.Popen(
            [sys.executable, "-m", "harmony_use.mcp.server", "--dry-run"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "expect_element", "arguments": {"locator": {"element_type": "Button", "exact": True}}},
            },
            {"jsonrpc": "2.0", "id": 4, "method": "ping", "params": {}},
        ]
        stdout, stderr = proc.communicate("\n".join(json.dumps(r) for r in requests) + "\n", timeout=10)
        self.assertEqual(proc.returncode, 0, msg=stderr)
        lines = [json.loads(line) for line in stdout.strip().splitlines()]
        self.assertEqual([l["id"] for l in lines], [1, 2, 3, 4])
        self.assertTrue(lines[2]["result"]["isError"])
        self.assertEqual(lines[3]["result"], {})

    def test_mcp_tools_list_exposes_nested_locator_and_container_schemas(self):
        listed = self.server.handle({"id": 10, "method": "tools/list", "params": {}})["result"]["tools"]
        by_name = {t["name"]: t["inputSchema"] for t in listed}
        for name in (
            "click_element",
            "find_elements",
            "wait_for_element",
            "expect_element",
            "fill_element",
            "scroll_into_view",
        ):
            loc_props = by_name[name]["properties"]["locator"]["properties"]
            for key in ("text", "resource_id", "element_type", "display_id", "bundle_name", "window_id"):
                self.assertIn(key, loc_props, f"{name}.locator missing {key}")
        self.assertIn("resource_id", by_name["scroll_into_view"]["properties"]["container"]["properties"])

    def test_mcp_post_dispatch_fill_and_scroll_preserve_dispatched_and_redact(self):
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
        secret = "CANARY_MCP_FILL_88"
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
            res = self.server.handle(
                {
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "fill_element",
                        "arguments": {
                            "locator": {"element_type": "TextInput", "bundle_name": "test.app"},
                            "value": secret,
                            "mode": "uitest",
                        },
                    },
                }
            )["result"]
        self.assertTrue(res["isError"])
        text = res["content"][0]["text"]
        self.assertNotIn(secret, text)
        self.assertEqual(json.loads(text)["dispatch"], "dispatched")

    def test_mcp_second_scroll_disconnect_keeps_first_step(self):
        from harmony_use.errors import CommandExecutionError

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
        shell = self.transport.shell

        def broken(argv, **kw):
            if argv[0] == "uinput" and any(c[0] == "uinput" for c in self.transport.calls[:-1]):
                raise CommandExecutionError("gone", returncode=1, stdout="[Fail]target not found")
            return shell(argv, **kw)

        with mock.patch("tests.mock_transport.LAYOUT", _layout(row)), mock.patch.object(
            self.transport, "shell", side_effect=broken
        ):
            res = self.server.handle(
                {
                    "id": 12,
                    "method": "tools/call",
                    "params": {
                        "name": "scroll_into_view",
                        "arguments": {
                            "locator": {"text": "b"},
                            "container": {"resource_id": "rows"},
                        },
                    },
                }
            )["result"]
        self.assertTrue(res["isError"])
        self.assertEqual(self.server.handle({"id": 13, "method": "ping"})["result"], {})
        payload = json.loads(res["content"][0]["text"])
        self.assertEqual((payload["steps"], payload["dispatch"]), (1, "dispatched"), payload)
