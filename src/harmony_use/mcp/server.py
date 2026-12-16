"""Pure-stdlib newline-delimited JSON-RPC MCP server."""

from __future__ import annotations

import argparse
import inspect
import json
import math
import os
import sys
import time

from harmony_use import __version__
from harmony_use.actions.management import (
    connect_wireless_argv,
    disconnect_wireless_argv,
)
from harmony_use.device import connect
from harmony_use.errors import (
    BlockedActionError,
    CommandExecutionError,
    DeviceNotFoundError,
    HumanInterventionError,
    SemanticError,
    ValidationError,
    redact_error_summary,
)
from harmony_use.models import ActionResult, SafetyConfig
from harmony_use.semantic.locator import Locator, LocatorSpec
from harmony_use.semantic.results import (
    VALID_WAIT_STATES,
    validate_finite_number,
    validate_state_and_value,
    validate_wait_args,
)
from harmony_use.transport import list_targets, run_global_host_command
from harmony_use.transport.base import resolve_target_from_list, validate_target

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = {
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
}


def _locator_schema(*, description: str = "Semantic LocatorSpec object"):
    return {
        "type": "object",
        "description": description,
        "properties": {
            "text": {"type": "string", "description": "Non-empty text substring (or exact match when exact=true)"},
            "resource_id": {"type": "string", "description": "Non-empty element resourceId"},
            "element_type": {"type": "string", "description": "Non-empty ArkUI element type (e.g. Button, TextInput, List)"},
            "description": {"type": "string", "description": "Non-empty accessibility description"},
            "hint": {"type": "string", "description": "Non-empty input hint text"},
            "clickable": {"type": "boolean", "description": "Filter by clickable attribute"},
            "scrollable": {"type": "boolean", "description": "Filter by scrollable attribute"},
            "exact": {"type": "boolean", "default": False, "description": "Require exact text equality (requires text)"},
            "display_id": {"type": "integer", "minimum": 0, "default": 0, "description": "Target display ID (>= 0)"},
            "bundle_name": {"type": "string", "description": "Restrict scope to application bundle name"},
            "window_id": {"type": "integer", "minimum": 1, "description": "Restrict scope to positive WMS window ID"},
            "merge_windows": {"type": "boolean", "description": "Whether dumpLayout merges multi-window trees (defaults false when bundle_name or window_id is set)"},
        },
        "additionalProperties": False,
    }


_LOCATOR_SCHEMA = _locator_schema()
_CONTAINER_SCHEMA = _locator_schema(description="Scrollable container LocatorSpec object")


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
        "list_targets",
        "List connected HDC device targets and the current session default target",
        _schema(
            {
                "include_info": {
                    "type": "boolean",
                    "default": False,
                    "description": "Also query device model/type/API info per target",
                }
            }
        ),
    ),
    (
        "select_target",
        "Set the session default HDC target for subsequent device-scoped tool calls",
        _schema(
            {
                "target": {
                    "type": "string",
                    "description": "HDC target serial or wireless <host:port> from list_targets",
                }
            },
            ["target"],
        ),
    ),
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
                "max_elements": {
                    "type": "integer",
                    "default": 200,
                    "description": "Max compact elements to return (0 for unlimited; default 200)",
                },
                "bundle_name": {"type": "string"},
                "window_id": {"type": "integer"},
                "merge_windows": {
                    "type": "boolean",
                    "default": True,
                    "description": "Whether dumpLayout merges multi-window trees (default true)",
                },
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
            "Click one element in a fresh layout. Supply locator, text, or a ref from the "
            "latest get_ui_tree, observe, or annotated_screenshot on the same display."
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
                "locator": _LOCATOR_SCHEMA,
                "timeout_s": {"type": "number", "default": 5.0},
                "interval_s": {"type": "number", "default": 0.4},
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
                "submit": {
                    "type": "boolean",
                    "default": False,
                    "description": "Wait briefly after typing/pasting and dispatch Enter best-effort without verifying navigation (submit_verified: false); use fill_element + expect_element/wait_for_change when verification is required.",
                },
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
            "Set activate=true to launch/raise an occluded window's app bundle."
        ),
        _schema(
            {
                "window": {"type": ["string", "integer"]},
                "activate": {
                    "type": "boolean",
                    "default": False,
                    "description": "If occluded, resolve the window's app bundle and launch/raise it",
                },
            },
            ["window"],
        ),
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
    (
        "find_elements",
        "Query matching elements in a fresh layout without mutating refs",
        _schema(
            {
                "locator": _LOCATOR_SCHEMA,
                "limit": {"type": "integer", "default": 20},
            },
            ["locator"],
        ),
    ),
    (
        "wait_for_element",
        "Wait until a locator satisfies a state condition",
        _schema(
            {
                "locator": _LOCATOR_SCHEMA,
                "state": {
                    "type": "string",
                    "enum": sorted(VALID_WAIT_STATES),
                    "default": "present",
                },
                "value": {"type": ["string", "integer"]},
                "timeout_s": {"type": "number", "default": 5.0},
                "interval_s": {"type": "number", "default": 0.4},
            },
            ["locator"],
        ),
    ),
    (
        "expect_element",
        "Assert that a locator satisfies a state condition within timeout",
        _schema(
            {
                "locator": _LOCATOR_SCHEMA,
                "state": {
                    "type": "string",
                    "enum": sorted(VALID_WAIT_STATES),
                    "default": "present",
                },
                "value": {"type": ["string", "integer"]},
                "timeout_s": {"type": "number", "default": 5.0},
                "interval_s": {"type": "number", "default": 0.4},
            },
            ["locator"],
        ),
    ),
    (
        "fill_element",
        "Fill a single-line plaintext input by locator and verify whole-value echo",
        _schema(
            {
                "locator": _LOCATOR_SCHEMA,
                "value": {"type": "string"},
                "mode": {
                    "type": "string",
                    "enum": ["auto", "uitest", "paste", "paste_restore"],
                    "default": "auto",
                },
                "timeout_s": {"type": "number", "default": 10.0},
                "interval_s": {"type": "number", "default": 0.4},
            },
            ["locator", "value"],
        ),
    ),
    (
        "scroll_into_view",
        "Scroll a container locator until the target locator is centered in view",
        _schema(
            {
                "locator": _LOCATOR_SCHEMA,
                "container": _CONTAINER_SCHEMA,
                "direction": {
                    "type": "string",
                    "enum": ["up", "down"],
                    "default": "down",
                },
                "method": {
                    "type": "string",
                    "enum": ["auto", "wheel", "swipe"],
                    "default": "auto",
                },
                "max_steps": {"type": "integer", "default": 8},
                "timeout_s": {"type": "number", "default": 45.0},
                "wheel_amount": {"type": "integer"},
                "swipe_ratio": {"type": "number"},
            },
            ["locator", "container"],
        ),
    ),
    (
        "observe",
        (
            "Capture same-display windows, UI tree, and optional screenshot consistently, "
            "publishing refs and mapper atomically only on success."
        ),
        _schema(
            {
                "display_id": {"type": "integer", "default": 0},
                "bundle_name": {"type": "string"},
                "window_id": {"type": "integer"},
                "merge_windows": {"type": "boolean"},
                "max_elements": {"type": "integer", "default": 150},
                "include_screenshot": {"type": "boolean", "default": False},
                "max_width": {"type": "integer", "default": 1280},
                "timeout_s": {"type": "number", "default": 15.0},
                "format": {
                    "type": "string",
                    "enum": ["compact", "json"],
                    "default": "compact",
                },
            }
        ),
    ),
]


NON_TARGETED_TOOLS = frozenset(
    {
        "list_targets",
        "select_target",
        "connect_device",
        "disconnect_device",
        "wait",
    }
)

for _tool_name, _, _tool_schema in TOOLS:
    if _tool_name not in NON_TARGETED_TOOLS:
        _tool_schema["properties"]["target"] = {
            "type": "string",
            "description": "Optional HDC target serial/address (overrides session default target)",
        }


_SCHEMAS = {name: schema for name, _, schema in TOOLS}


def _validate_arguments(name, arguments):
    schema = _SCHEMAS.get(name)
    if schema is None:
        raise ValueError(f"unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise TypeError(f"arguments for tool {name!r} must be an object")
    for key in schema["required"]:
        if key not in arguments or arguments[key] is None:
            raise ValueError(f"missing required argument {key!r} for tool {name!r}")
    for key in arguments:
        if key not in schema["properties"]:
            raise ValueError(f"unexpected argument {key!r} for tool {name!r}")

    if "target" in arguments and arguments["target"] is not None:
        raw_target = arguments["target"]
        if isinstance(raw_target, bool) or not isinstance(raw_target, str):
            raise ValidationError("target must be a non-empty string")
        validate_target(raw_target)

    if name == "list_targets":
        include_info = arguments.get("include_info", False)
        if not isinstance(include_info, bool):
            raise ValidationError("include_info must be a boolean")
    elif name == "get_ui_tree":
        raw_limit = arguments.get("max_elements", 200)
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit < 0:
            raise ValidationError(
                "max_elements must be a non-negative integer (0 for unlimited)"
            )
        merge_windows = arguments.get("merge_windows", True)
        if not isinstance(merge_windows, bool):
            raise ValidationError("merge_windows must be a boolean")
    elif name == "focus_window":
        activate = arguments.get("activate", False)
        if not isinstance(activate, bool):
            raise ValidationError("activate must be a boolean")
    elif name == "wait":
        seconds = arguments.get("seconds", 1.0)
        validate_finite_number(
            seconds, "seconds", minimum=0.0, maximum=30.0, allow_zero=True
        )
    elif name == "click_element":
        selectors = [k for k in ("ref", "text", "locator") if arguments.get(k) is not None]
        if len(selectors) != 1:
            raise ValidationError("click_element requires exactly one of ref, text, or locator")
        if "locator" in arguments and arguments["locator"] is not None:
            if "exact" in arguments:
                raise ValidationError("exact cannot be used with locator")
            if "display_id" in arguments:
                raise ValidationError("display_id cannot be used with locator")
            LocatorSpec.from_dict(arguments["locator"])
            validate_wait_args(
                arguments.get("timeout_s", 5.0), arguments.get("interval_s", 0.4)
            )
        else:
            if "timeout_s" in arguments or "interval_s" in arguments:
                raise ValidationError("timeout_s and interval_s require locator")
    elif name == "find_elements":
        LocatorSpec.from_dict(arguments["locator"])
        limit = arguments.get("limit", 20)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValidationError("limit must be a positive integer")
    elif name in {"wait_for_element", "expect_element"}:
        LocatorSpec.from_dict(arguments["locator"])
        validate_state_and_value(arguments.get("state", "present"), arguments.get("value"))
        validate_wait_args(
            arguments.get("timeout_s", 5.0), arguments.get("interval_s", 0.4)
        )
    elif name == "fill_element":
        LocatorSpec.from_dict(arguments["locator"])
        val = arguments["value"]
        if not isinstance(val, str):
            raise ValidationError("value must be a string")
        if "\n" in val or "\r" in val:
            raise ValidationError("fill does not support multiline values (CR/LF)")
        mode = arguments.get("mode", "auto")
        if mode not in {"auto", "uitest", "paste", "paste_restore"}:
            raise ValidationError("mode must be auto, uitest, paste, or paste_restore")
        validate_wait_args(
            arguments.get("timeout_s", 10.0), arguments.get("interval_s", 0.4)
        )
    elif name == "scroll_into_view":
        target_spec = LocatorSpec.from_dict(arguments["locator"])
        cont_spec = LocatorSpec.from_dict(arguments["container"])
        if (
            cont_spec.display_id != target_spec.display_id
            or cont_spec.bundle_name != target_spec.bundle_name
            or cont_spec.window_id != target_spec.window_id
            or cont_spec.merge_windows != target_spec.merge_windows
        ):
            raise ValidationError("container and locator must share the same scope")
        direction = arguments.get("direction", "down")
        if direction not in {"up", "down"}:
            raise ValidationError("direction must be up or down")
        method = arguments.get("method", "auto")
        if method not in {"auto", "wheel", "swipe"}:
            raise ValidationError("method must be auto, wheel, or swipe")
        max_steps = arguments.get("max_steps", 8)
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or not (1 <= max_steps <= 50):
            raise ValidationError("max_steps must be an integer between 1 and 50")
        validate_finite_number(
            arguments.get("timeout_s", 45.0),
            "timeout_s",
            minimum=0.0,
            maximum=120.0,
            allow_zero=False,
        )
        wheel_amount = arguments.get("wheel_amount")
        swipe_ratio = arguments.get("swipe_ratio")
        if wheel_amount is not None and swipe_ratio is not None:
            raise ValidationError("wheel_amount and swipe_ratio are mutually exclusive")
        if wheel_amount is not None:
            if isinstance(wheel_amount, bool) or not isinstance(wheel_amount, int) or wheel_amount <= 0:
                raise ValidationError("wheel_amount must be a positive integer")
            if method == "swipe":
                raise ValidationError("wheel_amount cannot be used with method='swipe'")
        if swipe_ratio is not None:
            sr = validate_finite_number(
                swipe_ratio, "swipe_ratio", minimum=0.0, maximum=1.0, allow_zero=False
            )
            if sr >= 1.0:
                raise ValidationError("swipe_ratio must be strictly less than 1.0")
            if method == "wheel":
                raise ValidationError("swipe_ratio cannot be used with method='wheel'")
    elif name == "observe":
        display_id = arguments.get("display_id", 0)
        if isinstance(display_id, bool) or not isinstance(display_id, int) or display_id < 0:
            raise ValidationError("display_id must be a non-negative integer")
        window_id = arguments.get("window_id")
        if window_id is not None and (
            isinstance(window_id, bool) or not isinstance(window_id, int) or window_id <= 0
        ):
            raise ValidationError("window_id must be a positive integer")
        max_elements = arguments.get("max_elements", 150)
        if isinstance(max_elements, bool) or not isinstance(max_elements, int) or max_elements <= 0:
            raise ValidationError("max_elements must be a positive integer")
        max_width = arguments.get("max_width", 1280)
        if isinstance(max_width, bool) or not isinstance(max_width, int) or max_width <= 0:
            raise ValidationError("max_width must be a positive integer")
        include_screenshot = arguments.get("include_screenshot", False)
        if not isinstance(include_screenshot, bool):
            raise ValidationError("include_screenshot must be a boolean")
        fmt = arguments.get("format", "compact")
        if fmt not in {"compact", "json"}:
            raise ValidationError("format must be compact or json")
        validate_finite_number(
            arguments.get("timeout_s", 15.0),
            "timeout_s",
            minimum=0.0,
            maximum=120.0,
            allow_zero=False,
        )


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

COMPACT_TOOLS = frozenset(
    {
        "list_targets",
        "select_target",
        "get_device_info",
        "observe",
        "screenshot",
        "click",
        "click_element",
        "fill_element",
        "scroll_into_view",
        "press_key",
        "type_text",
        "focus_window",
        "launch_app",
        "wait_for_element",
    }
)

VALID_MCP_PROFILES = ("full", "compact")


def _factory_accepts_target(factory) -> bool:
    try:
        sig = inspect.signature(factory)
    except (TypeError, ValueError):
        return False
    return any(
        p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.VAR_POSITIONAL)
        for p in sig.parameters.values()
    )


class MCPServer:
    """MCP stdio server managing per-target HarmonyDevice sessions."""

    def __init__(
        self,
        device=None,
        device_factory=None,
        allow_device_admin=None,
        dry_run=False,
        global_command_runner=None,
        default_target=None,
        list_targets_fn=None,
        profile="full",
    ):
        if profile not in VALID_MCP_PROFILES:
            raise ValidationError(
                f"MCP profile must be one of {VALID_MCP_PROFILES} (got {profile!r})"
            )
        self._profile = profile
        self._device = device
        self._device_factory = device_factory
        self._factory_accepts_target = (
            _factory_accepts_target(device_factory) if device_factory is not None else False
        )
        if allow_device_admin is not None:
            self._allow_device_admin = bool(allow_device_admin)
        elif device is not None:
            self._allow_device_admin = bool(device.guard.config.allow_device_admin)
        else:
            self._allow_device_admin = False
        self._dry_run = bool(dry_run)
        self._global_command_runner = global_command_runner
        self._selected_target = validate_target(default_target) if default_target else None
        self._devices = {}
        self._list_targets_fn = list_targets_fn
        self._fixed_target = None
        if device is not None:
            fixed = getattr(getattr(device, "transport", None), "target", None)
            if isinstance(fixed, str) and fixed:
                self._fixed_target = fixed
                self._devices[fixed] = device

    def _create_device(self, target=None):
        if self._device_factory is None:
            raise RuntimeError("no HarmonyOS device or device factory configured")
        if target is None:
            return self._device_factory()
        if not self._factory_accepts_target:
            raise ValidationError(
                "this MCP server was configured with a single-device factory and cannot switch targets"
            )
        return self._device_factory(target)

    def _get_device(self, target=None):
        effective = target if target is not None else self._selected_target
        if self._device is not None:
            if (
                effective is not None
                and self._fixed_target is not None
                and effective != self._fixed_target
            ):
                raise DeviceNotFoundError(
                    f"target {effective!r} does not match this server's fixed device {self._fixed_target!r}"
                )
            return self._device

        if effective is not None:
            dev = self._devices.get(effective)
            if dev is None:
                dev = self._create_device(effective)
                self._devices[effective] = dev
            return dev

        if self._list_targets_fn is not None:
            targets = list(self._list_targets_fn())
            if not targets:
                raise DeviceNotFoundError(
                    "no hdc target connected; connect a device and retry list_targets"
                )
            try:
                chosen = resolve_target_from_list(targets)
            except DeviceNotFoundError:
                raise DeviceNotFoundError(
                    f"multiple hdc targets available ({', '.join(targets)}); "
                    "call list_targets / select_target, pass target=<id> on the tool call, "
                    "or configure --target / HARMONY_TARGET"
                ) from None
            dev = self._devices.get(chosen)
            if dev is None:
                dev = self._create_device(chosen)
                self._devices[chosen] = dev
            return dev

        if self._device is None:
            self._device = self._create_device()
        return self._device

    @property
    def device(self):
        return self._get_device()

    def tool_list(self):
        return [
            {"name": name, "description": description, "inputSchema": schema}
            for name, description, schema in TOOLS
            if (self._allow_device_admin or name not in ADMIN_TOOLS)
            and (
                self._profile == "full"
                or name in COMPACT_TOOLS
                or name in ADMIN_TOOLS
            )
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
        if (
            self._profile == "compact"
            and name not in COMPACT_TOOLS
            and name not in ADMIN_TOOLS
            and name in _SCHEMAS
        ):
            raise ValueError(
                f"tool {name!r} is not enabled in MCP profile 'compact' (restart with --profile full)"
            )
        arguments = {} if args is None else args
        _validate_arguments(name, arguments)
        if name == "list_targets":
            if self._list_targets_fn is not None:
                targets = list(self._list_targets_fn())
            elif self._fixed_target is not None:
                targets = [self._fixed_target]
            else:
                targets = sorted(self._devices.keys())
            payload = {
                "targets": targets,
                "selected_target": self._selected_target,
            }
            if arguments.get("include_info", False):
                devices = []
                for t in targets:
                    try:
                        dev = self._get_device(target=t)
                        info = dev.info(refresh=False)
                        devices.append(
                            {
                                "target": t,
                                "model": info.model,
                                "device_type": info.device_type.value,
                                "os_name": info.os_name,
                                "api_version": info.api_version,
                            }
                        )
                    except Exception as exc:
                        devices.append({"target": t, "error": str(exc)})
                payload["devices"] = devices
            return [_text(payload)]
        if name == "select_target":
            chosen = validate_target(arguments["target"])
            if (
                self._device is not None
                and self._fixed_target is not None
                and chosen != self._fixed_target
            ):
                raise DeviceNotFoundError(
                    f"target {chosen!r} does not match this server's fixed device {self._fixed_target!r}"
                )
            if self._list_targets_fn is not None:
                available = list(self._list_targets_fn())
                if chosen not in available:
                    raise DeviceNotFoundError(
                        f"target {chosen!r} is not connected; available targets: {available}"
                    )
            self._selected_target = chosen
            return [_text({"selected_target": chosen})]
        if name == "wait":
            seconds = arguments.get("seconds", 1.0)
            if self._device is not None:
                return [_text(self._device.wait(seconds, max_seconds=30.0))]
            if self._dry_run:
                return [_text(ActionResult(True, "wait", {"seconds": seconds, "dry_run": True}))]
            time.sleep(seconds)
            return [_text(ActionResult(True, "wait", {"seconds": seconds}))]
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
        device = self._get_device(target=arguments.get("target"))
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
            raw_limit = arguments.get("max_elements", 200)
            if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit < 0:
                raise ValidationError(
                    "max_elements must be a non-negative integer (0 for unlimited)"
                )
            limit = None if raw_limit == 0 else raw_limit
            merge_windows = arguments.get("merge_windows", True)
            if not isinstance(merge_windows, bool):
                raise ValidationError("merge_windows must be a boolean")
            tree = device.ui_tree(
                display_id=arguments.get("display_id", 0),
                bundle_name=arguments.get("bundle_name"),
                window_id=arguments.get("window_id"),
                merge_windows=merge_windows,
                max_elements=limit,
            )
            if arguments.get("format", "compact") == "compact":
                return [
                    {
                        "type": "text",
                        "text": tree.to_compact_text(limit),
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
            if arguments.get("locator") is not None:
                loc = Locator(device, LocatorSpec.from_dict(arguments["locator"]))
                res = loc.click(
                    timeout_s=arguments.get("timeout_s", 5.0),
                    interval_s=arguments.get("interval_s", 0.4),
                )
                return [_text(res)]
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
            activate = arguments.get("activate", False)
            if not isinstance(activate, bool):
                raise ValidationError("activate must be a boolean")
            return [_text(device.focus_window(arguments["window"], activate=activate))]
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
        if name == "find_elements":
            loc = Locator(device, LocatorSpec.from_dict(arguments["locator"]))
            return [_text(loc.find(limit=arguments.get("limit", 20)))]
        if name == "wait_for_element":
            loc = Locator(device, LocatorSpec.from_dict(arguments["locator"]))
            res = loc.wait_for(
                state=arguments.get("state", "present"),
                value=arguments.get("value"),
                timeout_s=arguments.get("timeout_s", 5.0),
                interval_s=arguments.get("interval_s", 0.4),
            )
            if not res.ok:
                raise SemanticError(res)
            return [_text(res)]
        if name == "expect_element":
            loc = Locator(device, LocatorSpec.from_dict(arguments["locator"]))
            res = loc.expect(
                state=arguments.get("state", "present"),
                value=arguments.get("value"),
                timeout_s=arguments.get("timeout_s", 5.0),
                interval_s=arguments.get("interval_s", 0.4),
            )
            return [_text(res)]
        if name == "fill_element":
            loc = Locator(device, LocatorSpec.from_dict(arguments["locator"]))
            res = loc.fill(
                arguments["value"],
                mode=arguments.get("mode", "auto"),
                timeout_s=arguments.get("timeout_s", 10.0),
                interval_s=arguments.get("interval_s", 0.4),
            )
            if not res.ok:
                raise SemanticError(res)
            return [_text(res)]
        if name == "scroll_into_view":
            target_loc = Locator(device, LocatorSpec.from_dict(arguments["locator"]))
            cont_loc = Locator(device, LocatorSpec.from_dict(arguments["container"]))
            res = target_loc.scroll_into_view(
                container=cont_loc,
                direction=arguments.get("direction", "down"),
                method=arguments.get("method", "auto"),
                max_steps=arguments.get("max_steps", 8),
                timeout_s=arguments.get("timeout_s", 45.0),
                wheel_amount=arguments.get("wheel_amount"),
                swipe_ratio=arguments.get("swipe_ratio"),
            )
            if not res.ok:
                raise SemanticError(res)
            return [_text(res)]
        if name == "observe":
            fmt = arguments.get("format", "compact")
            obs_res = device.observe(
                display_id=arguments.get("display_id", 0),
                bundle_name=arguments.get("bundle_name"),
                window_id=arguments.get("window_id"),
                merge_windows=arguments.get("merge_windows"),
                max_elements=arguments.get("max_elements", 150),
                include_screenshot=arguments.get("include_screenshot", False),
                max_width=arguments.get("max_width", 1280),
                timeout_s=arguments.get("timeout_s", 15.0),
            )
            payload = obs_res.to_dict(include_elements=(fmt == "json"))
            content = [_text(payload)]
            if obs_res.screenshot is not None:
                content.insert(0, _image(obs_res.screenshot))
            return content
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
            except SemanticError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "content": [_text(exc.result)],
                        "isError": True,
                    },
                }
            except Exception as exc:
                tool_name = params.get("name")
                if isinstance(exc, (ValueError, TypeError)):
                    message = str(exc)
                elif tool_name in {
                    "find_elements",
                    "wait_for_element",
                    "expect_element",
                    "fill_element",
                    "scroll_into_view",
                } or (
                    tool_name == "click_element"
                    and isinstance(params.get("arguments"), dict)
                    and params["arguments"].get("locator") is not None
                ):
                    message = json.dumps(
                        {
                            "error": redact_error_summary(exc),
                            "type": type(exc).__name__,
                        },
                        ensure_ascii=False,
                    )
                else:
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
    parser.add_argument(
        "--target",
        help="HDC device target serial or wireless <host:port>",
    )
    parser.add_argument("--hdc")
    parser.add_argument("--transport", choices=["cli", "auto", "server"])
    parser.add_argument(
        "--server-port",
        type=int,
        help="Local HDC server TCP port (e.g. 8710 or 18710 on HarmonyOS PC; not the device --target port)",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-blocked-keys", action="store_true")
    parser.add_argument("--allow-device-admin", action="store_true")
    parser.add_argument("--hitl-guard", action="store_true")
    parser.add_argument(
        "--profile",
        choices=["full", "compact"],
        default=None,
        help="Tool profile: 'full' (34/42 tools) or 'compact' (14/22 core tools)",
    )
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
    default_target = (args.target or os.environ.get("HARMONY_TARGET") or "").strip() or None
    profile = args.profile or os.environ.get("HARMONY_MCP_PROFILE", "").strip().lower() or "full"
    MCPServer(
        device_factory=lambda target=None: connect(
            args.target if target is None else target, args.hdc, safety, **connect_kwargs
        ),
        allow_device_admin=safety.allow_device_admin,
        dry_run=safety.dry_run,
        global_command_runner=lambda cmd_argv: run_global_host_command(
            cmd_argv, hdc_path=args.hdc, **connect_kwargs
        ),
        default_target=default_target,
        list_targets_fn=lambda: list_targets(args.hdc, **connect_kwargs),
        profile=profile,
    ).serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
