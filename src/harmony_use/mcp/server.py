"""Pure-stdlib newline-delimited JSON-RPC MCP server."""

from __future__ import annotations

import argparse
import json
import os
import sys

from harmony_use import __version__
from harmony_use.actions.management import (
    connect_wireless_argv,
    disconnect_wireless_argv,
)
from harmony_use.device import connect
from harmony_use.errors import (
    BlockedActionError,
    CommandExecutionError,
    HumanInterventionError,
)
from harmony_use.models import ActionResult, SafetyConfig
from harmony_use.transport import run_global_host_command

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = {
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
}


def _schema(props=None, required=None):
    return {
        "type": "object",
        "properties": props or {},
        "required": required or [],
        "additionalProperties": False,
    }


XY = {
    "x": {"type": "integer"},
    "y": {"type": "integer"},
    "display_id": {"type": "integer", "default": 0},
}
BUTTON_SCHEMA = {"type": ["string", "integer"], "default": "left"}
CLICKS_SCHEMA = {"type": "integer", "enum": [1, 2, 3], "default": 1}

TOOLS = [
    (
        "get_device_info",
        "Get HarmonyOS device, display, focused-window, and cursor information",
        _schema(),
    ),
    (
        "screenshot",
        "Capture a scaled screenshot",
        _schema(
            {
                "display_id": {"type": "integer", "default": 0},
                "max_width": {"type": ["integer", "null"], "default": 1280},
            }
        ),
    ),
    (
        "get_ui_tree",
        "Dump a compact accessibility UI tree",
        _schema(
            {
                "display_id": {"type": "integer", "default": 0},
                "max_elements": {"type": "integer", "default": 200},
                "bundle_name": {"type": "string"},
                "window_id": {"type": "integer"},
                "format": {
                    "type": "string",
                    "enum": ["compact", "json"],
                    "default": "compact",
                },
            }
        ),
    ),
    (
        "click",
        "Click using coordinates from the latest screenshot by default",
        _schema(
            {
                **XY,
                "button": BUTTON_SCHEMA,
                "clicks": CLICKS_SCHEMA,
                "coord_space": {"type": "string", "default": "screenshot"},
            },
            ["x", "y"],
        ),
    ),
    (
        "click_element",
        (
            "Click one element in a fresh layout. Supply text or a ref from the "
            "latest get_ui_tree or annotated_screenshot on the same display."
        ),
        _schema(
            {
                "ref": {"type": "integer"},
                "text": {"type": "string"},
                "exact": {"type": "boolean", "default": False},
                "display_id": {
                    "type": "integer",
                    "description": "Defaults to the observed display",
                },
            }
        ),
    ),
    (
        "mouse_move",
        "Move pointer/hover",
        _schema(
            {**XY, "coord_space": {"type": "string", "default": "screenshot"}},
            ["x", "y"],
        ),
    ),
    (
        "drag",
        "Drag pointer or touch",
        _schema(
            {
                "x1": {"type": "integer"},
                "y1": {"type": "integer"},
                "x2": {"type": "integer"},
                "y2": {"type": "integer"},
                "duration_ms": {"type": "integer", "default": 500},
                "display_id": {"type": "integer", "default": 0},
                "coord_space": {"type": "string", "default": "screenshot"},
            },
            ["x1", "y1", "x2", "y2"],
        ),
    ),
    (
        "scroll",
        (
            "Scroll at a point. Wheel amount is device-dependent. For small ArkWeb "
            "steps, use press_key with pagedown or pageup in the focused view."
        ),
        _schema(
            {
                **XY,
                "direction": {
                    "type": "string",
                    "enum": ["up", "down", "left", "right"],
                    "default": "down",
                },
                "amount": {"type": "integer", "default": 3},
                "method": {
                    "type": "string",
                    "enum": ["auto", "swipe"],
                    "default": "auto",
                    "description": "Swipe requests 100 physical pixels per unit. "
                    "Keep the entire gesture inside the scrollable area.",
                },
                "coord_space": {"type": "string", "default": "screenshot"},
            },
            ["x", "y"],
        ),
    ),
    (
        "type_text",
        "Type text, preserving newlines",
        _schema(
            {
                "text": {"type": "string"},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "display_id": {"type": "integer", "default": 0},
                "coord_space": {"type": "string", "default": "screenshot"},
                "submit": {"type": "boolean", "default": False},
                "mode": {
                    "type": "string",
                    "enum": ["auto", "uitest", "paste", "paste_restore"],
                    "default": "auto",
                    "description": "Explicit paste discovers the helper and overwrites the clipboard. "
                    "Auto uses paste only with a configured backend. System uitest "
                    "input can also change the clipboard. paste_restore uses the foreground "
                    "PC helper for one local text record. If requires_user_action is true, "
                    "stop for manual recovery. Do not retry or submit.",
                },
            },
            ["text"],
        ),
    ),
    (
        "press_key",
        "Press a key or key combination",
        _schema(
            {
                "keys": {"type": ["string", "array"]},
                "display_id": {"type": "integer", "default": 0},
                "hold_ms": {"type": "integer", "default": 50},
            },
            ["keys"],
        ),
    ),
    (
        "list_windows",
        "List visible windows",
        _schema({"include_hidden": {"type": "boolean", "default": False}}),
    ),
    (
        "focus_window",
        (
            "Focus a window by ID, name or unique substring and verify focus. "
            "Expose an occluded window before retrying."
        ),
        _schema({"window": {"type": ["string", "integer"]}}, ["window"]),
    ),
    (
        "launch_app",
        "Launch an application bundle",
        _schema(
            {"bundle_name": {"type": "string"}, "ability_name": {"type": "string"}},
            ["bundle_name"],
        ),
    ),
    (
        "stop_app",
        "Force-stop an application bundle",
        _schema({"bundle_name": {"type": "string"}}, ["bundle_name"]),
    ),
    (
        "list_apps",
        "List installed application bundles",
        _schema({"keyword": {"type": "string"}}),
    ),

    (
        "connect_device",
        "Connect to a device wirelessly via TCP",
        _schema({"addr": {"type": "string"}}, ["addr"])
    ),
    (
        "disconnect_device",
        "Disconnect a wirelessly connected device",
        _schema({"addr": {"type": "string"}}, ["addr"])
    ),
    (
        "install_app",
        "Install a hap application package",
        _schema({
            "path": {"type": "string"},
            "replace": {"type": "boolean", "default": True},
        }, ["path"]),
    ),
    (
        "uninstall_app",
        "Uninstall an application bundle",
        _schema({"bundle_name": {"type": "string"}}, ["bundle_name"])
    ),
    (
        "get_top_app",
        "Get the name of the currently focused foreground application",
        _schema()
    ),
    (
        "get_app_info",
        "Get details of an installed application bundle",
        _schema({"bundle_name": {"type": "string"}}, ["bundle_name"])
    ),
    (
        "push_file",
        "Push a local file to the device",
        _schema({"local_path": {"type": "string"}, "remote_path": {"type": "string"}}, ["local_path", "remote_path"])
    ),
    (
        "pull_file",
        "Pull a remote file from the device",
        _schema({"remote_path": {"type": "string"}, "local_path": {"type": "string"}}, ["remote_path", "local_path"])
    ),
    (
        "list_port_forwards",
        "List active port forwards",
        _schema()
    ),
    (
        "forward_port",
        "Add a port forward",
        _schema({
            "local": {"type": "string"},
            "remote": {"type": "string"},
            "reverse": {"type": "boolean", "default": False}
        }, ["local", "remote"])
    ),
    (
        "remove_port_forward",
        "Remove a port forward",
        _schema({"local": {"type": "string"}, "remote": {"type": "string"}}, ["local", "remote"])
    ),
    (
        "get_system_status",
        "Get lightweight system status (uptime, memory, temperature)",
        _schema()
    ),
    (
        "get_hilog",
        "Get recent system log lines with mandatory tag/domain filtering",
        _schema({
            "lines": {"type": "integer", "default": 200},
            "level": {"type": "string"},
            "tag": {"type": "string"},
            "domain": {"type": "string"},
            "regex": {"type": "string"}
        })
    ),
    (
        "annotated_screenshot",
        "Capture a numbered set-of-mark screenshot with a compact legend",
        _schema(
            {
                "display_id": {"type": "integer", "default": 0},
                "max_width": {"type": "integer", "default": 1280},
                "max_elements": {"type": "integer", "default": 80},
                "only_interactive": {"type": "boolean", "default": False},
                "bundle_name": {"type": "string"},
                "window_id": {"type": "integer"},
            }
        ),
    ),
    (
        "zoom_screenshot",
        "Capture a high-resolution crop of a screen region",
        _schema(
            {
                **XY,
                "width": {"type": "integer"},
                "height": {"type": "integer"},
                "coord_space": {"type": "string", "default": "screenshot"},
                "max_width": {"type": ["integer", "null"], "default": 1280},
            },
            ["x", "y", "width", "height"],
        ),
    ),
    (
        "window_screenshot",
        "Capture a screenshot cropped to a matching window",
        _schema(
            {
                "window": {"type": ["string", "integer"]},
                "max_width": {"type": ["integer", "null"], "default": 1280},
            },
            ["window"],
        ),
    ),
    (
        "wait_for_change",
        "Poll the display until pixels change or timeout",
        _schema(
            {
                "timeout_s": {"type": "number", "default": 10.0},
                "interval_s": {"type": "number", "default": 0.5},
                "threshold": {"type": "number", "default": 0.01},
                "display_id": {"type": "integer", "default": 0},
                "include_screenshot": {"type": "boolean", "default": False},
            }
        ),
    ),
    (
        "resume_hitl",
        "Reset the human-in-the-loop input baseline",
        _schema({"display_id": {"type": "integer", "default": 0}}),
    ),
    (
        "wait",
        "Wait up to 30 seconds",
        _schema({"seconds": {"type": "number", "default": 1.0}}),
    ),
]


_SCHEMAS = {name: schema for name, _, schema in TOOLS}


def _validate_arguments(name, arguments):
    schema = _SCHEMAS.get(name)
    if schema is None:
        raise ValueError(f"unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise TypeError(f"arguments for tool {name!r} must be an object")
    if name == "click_element" and ("ref" in arguments) == ("text" in arguments):
        raise ValueError("click_element requires exactly one of ref or text")
    for key in schema["required"]:
        if key not in arguments or arguments[key] is None:
            raise ValueError(f"missing required argument {key!r} for tool {name!r}")
    for key in arguments:
        if key not in schema["properties"]:
            raise ValueError(f"unexpected argument {key!r} for tool {name!r}")


def _json_default(obj):
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return getattr(obj, "__dict__", str(obj))


def _text(value):
    return {
        "type": "text",
        "text": json.dumps(value, ensure_ascii=False, default=_json_default),
    }


def _image(shot):
    return {"type": "image", "data": shot.base64_data, "mimeType": shot.media_type}


def _shot_metadata(shot):
    return {
        "width": shot.width,
        "height": shot.height,
        "physical_width": shot.physical_width,
        "physical_height": shot.physical_height,
        "display_id": shot.display_id,
        "media_type": shot.media_type,
        "bytes": len(shot.data),
        "mapper": shot.mapper.to_dict(),
    }


ADMIN_TOOLS = frozenset(
    {
        "connect_device",
        "disconnect_device",
        "install_app",
        "uninstall_app",
        "push_file",
        "pull_file",
        "forward_port",
        "remove_port_forward",
    }
)


class MCPServer:
    """MCP stdio server wrapping a lazily connected HarmonyDevice instance."""

    def __init__(
        self,
        device=None,
        device_factory=None,
        allow_device_admin=None,
        dry_run=False,
        global_command_runner=None,
    ):
        self._device = device
        self._device_factory = device_factory
        if allow_device_admin is not None:
            self._allow_device_admin = bool(allow_device_admin)
        elif device is not None:
            self._allow_device_admin = bool(device.guard.config.allow_device_admin)
        else:
            self._allow_device_admin = False
        self._dry_run = bool(dry_run)
        self._global_command_runner = global_command_runner

    def _get_device(self):
        if self._device is None:
            if self._device_factory is None:
                raise RuntimeError("no HarmonyOS device or device factory configured")
            self._device = self._device_factory()
        return self._device

    @property
    def device(self):
        return self._get_device()

    def tool_list(self):
        return [
            {"name": name, "description": description, "inputSchema": schema}
            for name, description, schema in TOOLS
            if self._allow_device_admin or name not in ADMIN_TOOLS
        ]

    def _run_wireless_global(self, action_name, cmd_argv, addr):
        if self._dry_run:
            return [_text(ActionResult(True, action_name, {"dry_run": True, "addr": addr}))]
        res = self._global_command_runner(cmd_argv)
        detail = {"addr": addr}
        if res and getattr(res, "stdout", "").strip():
            detail["output"] = res.stdout.strip()
        return [_text(ActionResult(True, action_name, detail))]

    def call_tool(self, name, args):
        if name in ADMIN_TOOLS and not self._allow_device_admin:
            raise BlockedActionError(
                f"device admin tool '{name}' is disabled "
                "(pass --allow-device-admin or set HARMONY_ALLOW_DEVICE_ADMIN=1)"
            )
        arguments = {} if args is None else args
        _validate_arguments(name, arguments)
        if (
            name in {"connect_device", "disconnect_device"}
            and self._device is None
            and self._global_command_runner is not None
        ):
            addr = arguments["addr"]
            if name == "connect_device":
                return self._run_wireless_global(
                    "connect_wireless", connect_wireless_argv(addr), addr
                )
            return self._run_wireless_global(
                "disconnect_wireless", disconnect_wireless_argv(addr), addr
            )
        device = self._get_device()
        if name == "get_device_info":
            cursor = device.cursor()
            focused = device.focused_window()
            return [
                _text(
                    {
                        "device": device.info(refresh=True).to_dict(),
                        "focused_window": focused.to_dict() if focused else None,
                        "cursor": cursor.__dict__ if cursor else None,
                    }
                )
            ]
        if name == "screenshot":
            shot = device.screenshot(
                display_id=arguments.get("display_id", 0),
                max_width=arguments.get("max_width", 1280),
            )
            metadata = {
                "width": shot.width,
                "height": shot.height,
                "physical_width": shot.physical_width,
                "physical_height": shot.physical_height,
                "display_id": shot.display_id,
                "mapper": shot.mapper.to_dict(),
            }
            return [
                {
                    "type": "image",
                    "data": shot.base64_data,
                    "mimeType": shot.media_type,
                },
                {"type": "text", "text": json.dumps(metadata)},
            ]
        if name == "get_ui_tree":
            tree = device.ui_tree(
                display_id=arguments.get("display_id", 0),
                bundle_name=arguments.get("bundle_name"),
                window_id=arguments.get("window_id"),
                max_elements=arguments.get("max_elements", 200),
            )
            if arguments.get("format", "compact") == "compact":
                return [
                    {
                        "type": "text",
                        "text": tree.to_compact_text(
                            arguments.get("max_elements", 200)
                        ),
                    }
                ]
            return [_text(tree)]
        if name == "click":
            return [
                _text(
                    device.click(
                        arguments["x"],
                        arguments["y"],
                        button=arguments.get("button", "left"),
                        clicks=arguments.get("clicks", 1),
                        display_id=arguments.get("display_id", 0),
                        coord_space=arguments.get("coord_space", "screenshot"),
                    )
                )
            ]
        if name == "click_element":
            return [
                _text(
                    device.click_element(
                        arguments.get("ref"),
                        arguments.get("text"),
                        arguments.get("exact", False),
                        arguments.get("display_id"),
                    )
                )
            ]
        if name == "mouse_move":
            return [
                _text(
                    device.hover(
                        arguments["x"],
                        arguments["y"],
                        arguments.get("display_id", 0),
                        arguments.get("coord_space", "screenshot"),
                    )
                )
            ]
        if name == "drag":
            return [
                _text(
                    device.drag(
                        arguments["x1"],
                        arguments["y1"],
                        arguments["x2"],
                        arguments["y2"],
                        arguments.get("duration_ms", 500),
                        arguments.get("display_id", 0),
                        arguments.get("coord_space", "screenshot"),
                    )
                )
            ]
        if name == "scroll":
            return [
                _text(
                    device.scroll(
                        arguments["x"],
                        arguments["y"],
                        arguments.get("direction", "down"),
                        arguments.get("amount", 3),
                        arguments.get("display_id", 0),
                        arguments.get("coord_space", "screenshot"),
                        method=arguments.get("method", "auto"),
                    )
                )
            ]
        if name == "type_text":
            result = device.type_text(
                arguments["text"],
                arguments.get("x"),
                arguments.get("y"),
                arguments.get("display_id", 0),
                arguments.get("coord_space", "screenshot"),
                arguments.get("submit", False),
                arguments.get("mode", "auto"),
            )
            content = _text(result)
            if not result.ok:
                # Preserve the structured result in the MCP tool error.
                raise HumanInterventionError(content["text"])
            return [content]
        if name == "press_key":
            return [
                _text(
                    device.press_key(
                        arguments["keys"],
                        arguments.get("display_id", 0),
                        arguments.get("hold_ms", 50),
                    )
                )
            ]
        if name == "list_windows":
            return [
                _text(
                    [
                        window.to_dict()
                        for window in device.windows(
                            arguments.get("include_hidden", False)
                        )
                    ]
                )
            ]
        if name == "focus_window":
            return [_text(device.focus_window(arguments["window"]))]
        if name == "launch_app":
            return [
                _text(
                    device.launch_app(
                        arguments["bundle_name"], arguments.get("ability_name")
                    )
                )
            ]
        if name == "stop_app":
            return [_text(device.stop_app(arguments["bundle_name"]))]
        if name == "list_apps":
            return [_text(device.list_apps(arguments.get("keyword")))]
        if name == "connect_device":
            return [_text(device.connect_wireless(arguments["addr"]))]
        if name == "disconnect_device":
            return [_text(device.disconnect_wireless(arguments["addr"]))]
        if name == "install_app":
            return [
                _text(
                    device.install_app(
                        arguments["path"], arguments.get("replace", True)
                    )
                )
            ]
        if name == "uninstall_app":
            return [_text(device.uninstall_app(arguments["bundle_name"]))]
        if name == "get_top_app":
            return [{"type": "text", "text": device.top_app()}]
        if name == "get_app_info":
            return [{"type": "text", "text": device.app_info(arguments["bundle_name"])}]
        if name == "push_file":
            return [
                _text(
                    device.push_file(arguments["local_path"], arguments["remote_path"])
                )
            ]
        if name == "pull_file":
            return [
                _text(
                    device.pull_file(arguments["remote_path"], arguments["local_path"])
                )
            ]
        if name == "list_port_forwards":
            return [_text(device.list_port_forwards())]
        if name == "forward_port":
            return [
                _text(
                    device.forward_port(
                        arguments["local"],
                        arguments["remote"],
                        arguments.get("reverse", False),
                    )
                )
            ]
        if name == "remove_port_forward":
            return [
                _text(
                    device.remove_port_forward(arguments["local"], arguments["remote"])
                )
            ]
        if name == "get_system_status":
            return [{"type": "text", "text": device.system_status()}]
        if name == "get_hilog":
            return [
                {
                    "type": "text",
                    "text": device.hilog(
                        lines=arguments.get("lines", 200),
                        level=arguments.get("level"),
                        tag=arguments.get("tag"),
                        domain=arguments.get("domain"),
                        regex=arguments.get("regex"),
                    ),
                }
            ]
        if name == "annotated_screenshot":
            annotated = device.annotated_screenshot(
                display_id=arguments.get("display_id", 0),
                max_width=arguments.get("max_width", 1280),
                max_elements=arguments.get("max_elements", 80),
                only_interactive=arguments.get("only_interactive", False),
                bundle_name=arguments.get("bundle_name"),
                window_id=arguments.get("window_id"),
            )
            return [
                _image(annotated.screenshot),
                {
                    "type": "text",
                    "text": annotated.legend_text
                    + "\n"
                    + json.dumps(annotated.to_dict(), ensure_ascii=False),
                },
            ]
        if name == "zoom_screenshot":
            shot = device.zoom_screenshot(
                arguments["x"],
                arguments["y"],
                arguments["width"],
                arguments["height"],
                display_id=arguments.get("display_id", 0),
                coord_space=arguments.get("coord_space", "screenshot"),
                max_width=arguments.get("max_width", 1280),
            )
            return [
                _image(shot),
                {"type": "text", "text": json.dumps(_shot_metadata(shot))},
            ]
        if name == "window_screenshot":
            shot = device.window_screenshot(
                arguments["window"], max_width=arguments.get("max_width", 1280)
            )
            return [
                _image(shot),
                {"type": "text", "text": json.dumps(_shot_metadata(shot))},
            ]
        if name == "wait_for_change":
            result = device.wait_for_change(
                timeout_s=arguments.get("timeout_s", 10.0),
                interval_s=arguments.get("interval_s", 0.5),
                threshold=arguments.get("threshold", 0.01),
                display_id=arguments.get("display_id", 0),
            )
            content = [{"type": "text", "text": json.dumps(result.to_dict())}]
            if arguments.get("include_screenshot", False) and result.screenshot:
                content.insert(0, _image(result.screenshot))
            return content
        if name == "resume_hitl":
            return [_text(device.resume_hitl(arguments.get("display_id", 0)))]
        if name == "wait":
            return [_text(device.wait(arguments.get("seconds", 1.0), max_seconds=30.0))]
        raise ValueError(f"unknown tool: {name}")

    def handle(self, req):
        method = req.get("method")
        request_id = req.get("id")
        if "id" not in req:
            return None
        if method == "initialize":
            params = req.get("params") or {}
            requested = params.get("protocolVersion")
            version = (
                requested
                if requested in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "harmony-use", "version": __version__},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"tools": self.tool_list()},
            }
        if method == "tools/call":
            params = req.get("params") or {}
            try:
                content = self.call_tool(params.get("name"), params.get("arguments"))
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"content": content, "isError": False},
                }
            except Exception as exc:
                message = (
                    exc.diagnostic()
                    if isinstance(exc, CommandExecutionError)
                    else str(exc)
                )
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "content": [{"type": "text", "text": message}],
                        "isError": True,
                    },
                }
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        }

    def serve(self, stdin=None, stdout=None):
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
                if isinstance(request, dict):
                    response = self.handle(request)
                else:
                    response = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "invalid request"},
                    }
            except json.JSONDecodeError:
                response = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                }
            if response is not None:
                stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                stdout.flush()


def build_parser():
    parser = argparse.ArgumentParser(prog="harmony-use-mcp")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--target")
    parser.add_argument("--hdc")
    parser.add_argument("--transport", choices=["cli", "auto", "server"])
    parser.add_argument("--server-port", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-blocked-keys", action="store_true")
    parser.add_argument("--allow-device-admin", action="store_true")
    parser.add_argument("--hitl-guard", action="store_true")
    return parser


def _env_flag(name):
    return os.environ.get(name, "").lower() in {"1", "true", "yes", "on"}


def main(argv=None):
    args = build_parser().parse_args(argv)
    safety = SafetyConfig(
        dry_run=args.dry_run or _env_flag("HARMONY_DRY_RUN"),
        allow_blocked_keys=args.allow_blocked_keys
        or _env_flag("HARMONY_ALLOW_BLOCKED_KEYS"),
        allow_device_admin=args.allow_device_admin or _env_flag("HARMONY_ALLOW_DEVICE_ADMIN"),
        hitl_guard=args.hitl_guard or _env_flag("HARMONY_HITL_GUARD"),
    )
    connect_kwargs = {}
    if args.transport is not None:
        connect_kwargs["transport"] = args.transport
    if args.server_port is not None:
        connect_kwargs["server_port"] = args.server_port
    MCPServer(
        device_factory=lambda: connect(args.target, args.hdc, safety, **connect_kwargs),
        allow_device_admin=safety.allow_device_admin,
        dry_run=safety.dry_run,
        global_command_runner=lambda cmd_argv: run_global_host_command(
            cmd_argv, hdc_path=args.hdc, **connect_kwargs
        ),
    ).serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
