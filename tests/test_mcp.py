import contextlib
import io
import json
import unittest
from unittest import mock

from harmony_use import __version__
from harmony_use.device import HarmonyDevice
from harmony_use.errors import CommandExecutionError
from harmony_use.mcp.server import MCPServer, main
from harmony_use.models import ActionResult
from tests.mock_transport import MockTransport


class McpTests(unittest.TestCase):
    def setUp(self):
        self.server = MCPServer(HarmonyDevice(MockTransport()))

    def request(self, method, request_id=1, params=None):
        return self.server.handle(
            {
                "jsonrpc": "2.0",
                "method": method,
                "id": request_id,
                "params": params or {},
            }
        )

    def test_initialize_ping_tools(self):
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }
        )
        self.assertEqual(response["result"]["serverInfo"]["version"], __version__)
        self.assertEqual(response["result"]["protocolVersion"], "2025-03-26")
        response = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {"protocolVersion": "1999-01-01"},
            }
        )
        self.assertEqual(response["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(self.request("ping")["result"], {})
        tools = self.request("tools/list")["result"]["tools"]
        self.assertEqual(len(tools), 34)
        self.assertTrue(all("inputSchema" in tool for tool in tools))

    def test_notifications_return_none(self):
        for method in (
            "notifications/initialized",
            "notifications/cancelled",
            "unknown",
        ):
            response = self.server.handle({"jsonrpc": "2.0", "method": method})
            self.assertIsNone(response)

    def test_required_arguments_checked_before_device_or_global_command(self):
        factory, runner = mock.Mock(), mock.Mock()
        server = MCPServer(
            device_factory=factory,
            allow_device_admin=True,
            global_command_runner=runner,
        )
        for tool in server.tool_list():
            for key in tool["inputSchema"]["required"]:
                arguments = dict.fromkeys(tool["inputSchema"]["required"], 1)
                del arguments[key]
                if tool["name"] == "connect_device":
                    arguments["address"] = "wrong argument"
                result = server.handle(
                    {
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": tool["name"], "arguments": arguments},
                    }
                )["result"]
                self.assertTrue(result["isError"])
                self.assertIn(
                    f"missing required argument {key!r} for tool {tool['name']!r}",
                    result["content"][0]["text"],
                )
        factory.assert_not_called()
        runner.assert_not_called()

    def test_focus_blocked_and_swipe_override(self):
        result = self.request(
            "tools/call",
            params={
                "name": "focus_window",
                "arguments": {"window": 115},
            },
        )["result"]
        self.assertTrue(result["isError"])
        self.assertIn("occluded", result["content"][0]["text"])
        result = self.request(
            "tools/call",
            params={
                "name": "scroll",
                "arguments": {"x": 320, "y": 400, "method": "swipe"},
            },
        )["result"]
        self.assertFalse(result["isError"])
        self.assertIn("swipe", self.server.device.transport.calls[-1])

    def test_command_diagnostics_are_bounded_without_input_payloads(self):
        error = CommandExecutionError(
            "remote command failed",
            "uitest dumpLayout",
            1,
            "  no such file\n" + "x" * 2000,
            " permission denied\n",
        )
        with mock.patch.object(self.server.device, "ui_tree", side_effect=error):
            result = self.request("tools/call", params={"name": "get_ui_tree"})[
                "result"
            ]
        self.assertTrue(result["isError"])
        text = result["content"][0]["text"]
        self.assertIn("stderr: permission denied", text)
        self.assertIn("stdout: no such file", text)
        self.assertLess(len(text), 450)
        for command in ("uitest uiInput inputText", "aa start --ps text_b64", "hilog"):
            error = CommandExecutionError(
                f"failed: {command} hidden", command, 1, "hidden", "hidden"
            )
            with mock.patch.object(self.server.device, "type_text", side_effect=error):
                result = self.request(
                    "tools/call",
                    params={
                        "name": "type_text",
                        "arguments": {"text": "hidden"},
                    },
                )["result"]
            self.assertTrue(result["isError"])
            self.assertNotIn("hidden", result["content"][0]["text"])
        self.assertEqual(self.request("ping")["result"], {})

    def test_get_device_info_includes_focus_and_cursor(self):
        result = self.request(
            "tools/call", params={"name": "get_device_info", "arguments": {}}
        )["result"]
        payload = json.loads(result["content"][0]["text"])
        self.assertIn("device", payload)
        self.assertEqual(payload["focused_window"]["window_id"], 72)
        self.assertEqual(payload["cursor"]["x"], 1171)

    def test_screenshot_content(self):
        result = self.request(
            "tools/call", params={"name": "screenshot", "arguments": {}}
        )["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"][0]["type"], "image")
        self.assertEqual(result["content"][1]["type"], "text")

    def test_ui_tree_compact_default_and_json(self):
        result = self.request(
            "tools/call",
            params={"name": "get_ui_tree", "arguments": {"max_elements": 20}},
        )["result"]
        text = result["content"][0]["text"]
        self.assertTrue(text.startswith("Window: com.example.ui"))
        self.assertIn("[1] Button", text)
        result = self.request(
            "tools/call",
            params={"name": "get_ui_tree", "arguments": {"format": "json"}},
        )["result"]
        payload = json.loads(result["content"][0]["text"])
        self.assertIn("elements", payload)

    def test_click_right_double_mapping(self):
        self.request("tools/call", params={"name": "screenshot", "arguments": {}})
        result = self.request(
            "tools/call",
            params={
                "name": "click",
                "arguments": {"x": 640, "y": 426, "button": "right", "clicks": 2},
            },
        )["result"]
        self.assertFalse(result["isError"], result)
        command = self.server.device.transport.calls[-1]
        self.assertNotIn("-b", command)
        self.assertNotIn("-c", command)
        self.assertEqual(command.count("-d"), 2)
        self.assertEqual(command.count("-u"), 2)
        self.assertIn("1", command)

    def test_type_text_screenshot_coordinates_submit(self):
        device = self.server.device
        device.screenshot()
        result = self.request(
            "tools/call",
            params={
                "name": "type_text",
                "arguments": {"text": "hello", "x": 640, "y": 426, "submit": True},
            },
        )["result"]
        self.assertFalse(result["isError"], result)
        commands = device.transport.calls
        input_commands = [
            command
            for command in commands
            if command[:3] == ["uitest", "uiInput", "inputText"]
        ]
        self.assertEqual(input_commands[-1][3:5], ["1560", "1039"])
        self.assertTrue(any("2054" in command for command in commands if command))

    def test_blocked_key_error_unknown_and_wait_limit(self):
        result = self.request(
            "tools/call", params={"name": "press_key", "arguments": {"keys": "meta"}}
        )["result"]
        self.assertTrue(result["isError"])
        result = self.request("tools/call", params={"name": "nope", "arguments": {}})[
            "result"
        ]
        self.assertTrue(result["isError"])
        result = self.request(
            "tools/call", params={"name": "wait", "arguments": {"seconds": 31}}
        )["result"]
        self.assertTrue(result["isError"])

    def test_lazy_device_factory(self):
        calls = []

        def factory():
            calls.append(1)
            return HarmonyDevice(MockTransport())

        server = MCPServer(device_factory=factory)
        initialized = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )
        self.assertEqual(initialized["result"]["protocolVersion"], "2025-06-18")
        tools = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})[
            "result"
        ]["tools"]
        self.assertEqual(len(tools), 34)
        self.assertEqual(calls, [])
        server.handle(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_device_info", "arguments": {}},
            }
        )
        server.handle(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_device_info", "arguments": {}},
            }
        )
        self.assertEqual(calls, [1])

    def test_admin_gating_wireless_and_plain_text_tools(self):
        from harmony_use.models import SafetyConfig
        from harmony_use.transport.base import CommandResult

        # Disabled by default: direct call to admin tool fails without invoking device_factory
        factory_called = []
        lazy_server = MCPServer(
            device_factory=lambda: factory_called.append(1) or HarmonyDevice(MockTransport()),
            allow_device_admin=False,
        )
        res = lazy_server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "install_app", "arguments": {"path": "a.hap"}},
            }
        )["result"]
        self.assertTrue(res["isError"])
        self.assertIn("--allow-device-admin", res["content"][0]["text"])
        self.assertEqual(factory_called, [])

        # Enabled: 42 tools and wireless connect works via global_command_runner with 0 devices
        global_calls = []
        admin_lazy = MCPServer(
            device_factory=lambda: factory_called.append(1) or HarmonyDevice(MockTransport(), SafetyConfig(allow_device_admin=True)),
            allow_device_admin=True,
            global_command_runner=lambda argv: global_calls.append(argv) or CommandResult(0, "Connect OK\n", ""),
        )
        tools = admin_lazy.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertEqual(len(tools), 42)
        self.assertEqual(factory_called, [])

        conn_res = admin_lazy.handle(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "connect_device", "arguments": {"addr": "192.0.2.9:5555"}},
            }
        )["result"]
        self.assertFalse(conn_res["isError"])
        self.assertEqual(global_calls, [["tconn", "192.0.2.9:5555"]])
        self.assertEqual(factory_called, [])

        # Plain-text tools must not double-JSON-escape strings
        top_res = self.request("tools/call", params={"name": "get_top_app", "arguments": {}})["result"]
        self.assertFalse(top_res["isError"])
        self.assertEqual(top_res["content"][0]["text"], "hishell0")

    def test_serve_invalid_non_dict_then_continues(self):
        stream = io.StringIO('[]\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        stdout = io.StringIO()
        self.server.serve(stream, stdout)
        responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(responses[0]["error"]["code"], -32600)
        self.assertEqual(responses[1]["result"], {})

    def test_persistent_multi_message_stream(self):
        stream = io.StringIO(
            '{"jsonrpc":"2.0","id":1,"method":"server/discover"}\n'
            '{"jsonrpc":"2.0","id":2,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n'
            '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            '{"jsonrpc":"2.0","id":3,"method":"tools/list"}\n'
        )
        stdout = io.StringIO()
        self.server.serve(stream, stdout)
        responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(len(responses), 3)
        self.assertEqual(responses[0]["error"]["code"], -32601)
        self.assertEqual(responses[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(len(responses[2]["result"]["tools"]), 34)

    def test_manual_recovery_is_structured_tool_error(self):
        pending = ActionResult(False, "type_text", {"requires_user_action": True})
        with mock.patch.object(HarmonyDevice, "type_text", return_value=pending):
            result = self.request(
                "tools/call",
                params={
                    "name": "type_text",
                    "arguments": {"mode": "paste_restore", "text": "sample"},
                },
            )["result"]
        self.assertTrue(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), pending.to_dict())

    def test_new_v02_tools(self):
        tools = {tool["name"] for tool in self.request("tools/list")["result"]["tools"]}
        self.assertTrue(
            {
                "annotated_screenshot",
                "zoom_screenshot",
                "window_screenshot",
                "wait_for_change",
                "resume_hitl",
            }.issubset(tools)
        )
        scroll = next(
            tool
            for tool in self.request("tools/list")["result"]["tools"]
            if tool["name"] == "scroll"
        )
        self.assertIn("left", scroll["inputSchema"]["properties"]["direction"]["enum"])
        type_tool = next(
            tool
            for tool in self.request("tools/list")["result"]["tools"]
            if tool["name"] == "type_text"
        )
        modes = type_tool["inputSchema"]["properties"]["mode"]["enum"]
        self.assertIn("paste", modes)
        self.assertIn("paste_restore", modes)
        result = self.request(
            "tools/call",
            params={"name": "resume_hitl", "arguments": {"display_id": 0}},
        )["result"]
        self.assertFalse(result["isError"])

    def test_visual_mcp_tools_with_valid_images(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow unavailable")
        from tests.vision_helpers import ValidImageTransport

        server = MCPServer(HarmonyDevice(ValidImageTransport()))
        for name, arguments in (
            ("annotated_screenshot", {"max_elements": 3}),
            (
                "zoom_screenshot",
                {
                    "x": 0,
                    "y": 0,
                    "width": 100,
                    "height": 100,
                    "coord_space": "physical",
                },
            ),
            ("window_screenshot", {"window": "videoplayer", "max_width": 400}),
        ):
            result = server.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                }
            )["result"]
            self.assertFalse(result["isError"], result)
            self.assertEqual(result["content"][0]["type"], "image")
            self.assertEqual(result["content"][1]["type"], "text")

    def test_wait_for_change_tool(self):
        with mock.patch.object(
            self.server.device,
            "wait_for_change",
            return_value=__import__(
                "harmony_use.models", fromlist=["ChangeResult"]
            ).ChangeResult(False, 0.0, 0.1, 1),
        ) as wait_mock:
            result = self.request(
                "tools/call",
                params={"name": "wait_for_change", "arguments": {"timeout_s": 0.1}},
            )["result"]
        self.assertFalse(result["isError"])
        self.assertIn('"changed": false', result["content"][0]["text"])
        wait_mock.assert_called_once()

    def test_serve_no_stdout_noise(self):
        stdin = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        stdout = io.StringIO()
        self.server.serve(stdin, stdout)
        self.assertIn('"result": {}', stdout.getvalue())

    def test_main_help_and_env_flags(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        with (
            mock.patch.dict(
                "os.environ",
                {
                    "HARMONY_DRY_RUN": "1",
                    "HARMONY_HITL_GUARD": "1",
                    "HARMONY_ALLOW_DEVICE_ADMIN": "1",
                },
            ),
            mock.patch("harmony_use.mcp.server.connect") as connect_mock,
        ):
            connect_mock.return_value = object()
            created = {}

            class FakeServer:
                def __init__(self, device=None, device_factory=None, **kwargs):
                    created["factory"] = device_factory
                    created["kwargs"] = kwargs

                def serve(self):
                    created["factory"]()

            with mock.patch("harmony_use.mcp.server.MCPServer", FakeServer):
                self.assertEqual(main([]), 0)
            safety = connect_mock.call_args.args[2]
            self.assertTrue(safety.dry_run)
            self.assertTrue(safety.hitl_guard)
            self.assertTrue(safety.allow_device_admin)
            self.assertTrue(created["kwargs"]["allow_device_admin"])

    def test_multi_device_list_select_isolation_and_disconnect_safety(self):
        from harmony_use.models import SafetyConfig
        from harmony_use.transport.base import CommandResult

        pc_transport = MockTransport(target="pc:39609")
        phone_transport = MockTransport(target="phone:36797")
        orig_phone_shell = phone_transport.shell

        def phone_shell(argv, **kwargs):
            if argv[:2] == ["param", "get"] or (len(argv) >= 2 and "const.product.model" in " ".join(argv)):
                return CommandResult(
                    0,
                    "const.product.model=SGT-AL10\n"
                    "const.product.devicetype=phone\n"
                    "const.ohos.fullname=OpenHarmony-7.0.0.130\n"
                    "const.ohos.apiversion=26\n",
                    "",
                )
            return orig_phone_shell(argv, **kwargs)

        phone_transport.shell = phone_shell
        targets_online = ["pc:39609", "phone:36797"]
        created_devices = {}

        def factory(target):
            if target == "pc:39609":
                dev = HarmonyDevice(pc_transport, SafetyConfig(hitl_guard=True))
            elif target == "phone:36797":
                dev = HarmonyDevice(phone_transport, SafetyConfig(hitl_guard=True))
            else:
                raise AssertionError(f"unexpected target {target}")
            created_devices[target] = dev
            return dev

        multi = MCPServer(
            device_factory=factory,
            list_targets_fn=lambda: list(targets_online),
        )

        # 1. list_targets without and with include_info
        lt = multi.handle({"id": 1, "method": "tools/call", "params": {"name": "list_targets", "arguments": {}}})["result"]
        self.assertFalse(lt["isError"], lt)
        self.assertEqual(json.loads(lt["content"][0]["text"]), {"targets": ["pc:39609", "phone:36797"], "selected_target": None})

        # 2. Ambiguous multi-device call without target or select_target fails with actionable hint
        amb = multi.handle({"id": 2, "method": "tools/call", "params": {"name": "get_device_info", "arguments": {}}})["result"]
        self.assertTrue(amb["isError"])
        amb_msg = amb["content"][0]["text"]
        self.assertIn("list_targets", amb_msg)
        self.assertIn("select_target", amb_msg)
        self.assertIn("target=", amb_msg)

        # 3. Validation rejects bad target values before any factory/list_targets I/O
        for bad in ("-bad", "", "   ", 123, True):
            bad_res = multi.handle({"id": 3, "method": "tools/call", "params": {"name": "get_device_info", "arguments": {"target": bad}}})["result"]
            self.assertTrue(bad_res["isError"], bad)
        self.assertEqual(created_devices, {})

        # 4. select_target rejects unknown target, accepts valid target
        bad_sel = multi.handle({"id": 4, "method": "tools/call", "params": {"name": "select_target", "arguments": {"target": "missing:1"}}})["result"]
        self.assertTrue(bad_sel["isError"])
        sel = multi.handle({"id": 5, "method": "tools/call", "params": {"name": "select_target", "arguments": {"target": "pc:39609"}}})["result"]
        self.assertFalse(sel["isError"], sel)
        self.assertEqual(json.loads(sel["content"][0]["text"])["selected_target"], "pc:39609")

        # 5. Session default goes to PC; explicit target="phone:36797" goes to phone without changing default
        pc_info = multi.handle({"id": 6, "method": "tools/call", "params": {"name": "get_device_info", "arguments": {}}})["result"]
        self.assertEqual(json.loads(pc_info["content"][0]["text"])["device"]["model"], "HAD-W32")

        ph_info = multi.handle({"id": 7, "method": "tools/call", "params": {"name": "get_device_info", "arguments": {"target": "phone:36797"}}})["result"]
        self.assertEqual(json.loads(ph_info["content"][0]["text"])["device"]["model"], "SGT-AL10")

        # Session default is still pc:39609
        lt_info = multi.handle({"id": 8, "method": "tools/call", "params": {"name": "list_targets", "arguments": {"include_info": True}}})["result"]
        lt_payload = json.loads(lt_info["content"][0]["text"])
        self.assertEqual(lt_payload["selected_target"], "pc:39609")
        self.assertEqual([d["model"] for d in lt_payload["devices"]], ["HAD-W32", "SGT-AL10"])

        # 6. Alternating get_ui_tree / screenshot keeps _last_ui_tree, _last_mappers, and guard baselines isolated
        multi.handle({"id": 9, "method": "tools/call", "params": {"name": "get_ui_tree", "arguments": {"max_elements": 0, "merge_windows": False}}})
        multi.handle({"id": 10, "method": "tools/call", "params": {"name": "get_ui_tree", "arguments": {"target": "phone:36797", "max_elements": 5}}})
        self.assertIsNot(created_devices["pc:39609"]._last_ui_tree, created_devices["phone:36797"]._last_ui_tree)
        self.assertIsNot(created_devices["pc:39609"].guard, created_devices["phone:36797"].guard)

        # 7. Disconnected cached target fails explicitly and never replays onto the other device
        pc_calls_before = len(pc_transport.calls)
        with mock.patch.object(phone_transport, "shell", side_effect=CommandExecutionError("target not found", "cmd", 1)):
            disc_res = multi.handle({"id": 11, "method": "tools/call", "params": {"name": "get_top_app", "arguments": {"target": "phone:36797"}}})["result"]
        self.assertTrue(disc_res["isError"])
        self.assertEqual(len(pc_transport.calls), pc_calls_before)

        # 8. Fixed single-device MCPServer rejects mismatched explicit target
        mismatch = self.request("tools/call", params={"name": "get_device_info", "arguments": {"target": "other:9999"}})["result"]
        self.assertTrue(mismatch["isError"])

    def test_mcp_compact_profile_filtering_and_rejection_before_device_io(self):
        factory = mock.Mock()
        compact = MCPServer(device_factory=factory, profile="compact")
        names = [t["name"] for t in compact.tool_list()]
        self.assertEqual(len(names), 14)
        self.assertIn("observe", names)
        self.assertNotIn("zoom_screenshot", names)

        compact_admin = MCPServer(
            device_factory=factory, allow_device_admin=True, profile="compact"
        )
        self.assertEqual(len(compact_admin.tool_list()), 22)

        res = compact.handle(
            {"id": 1, "method": "tools/call", "params": {"name": "zoom_screenshot", "arguments": {"x": 0, "y": 0, "width": 10, "height": 10}}}
        )["result"]
        self.assertTrue(res["isError"])
        self.assertIn("compact", res["content"][0]["text"])
        factory.assert_not_called()

        from harmony_use.errors import ValidationError

        with self.assertRaises(ValidationError):
            MCPServer(profile="bogus")


if __name__ == "__main__":
    unittest.main()
