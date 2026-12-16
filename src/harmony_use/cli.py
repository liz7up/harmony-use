"""Command-line interface for harmony-use."""

from __future__ import annotations

import argparse
import json
import os
import sys

from harmony_use import __version__
from harmony_use.device import connect
from harmony_use.errors import (
    CommandExecutionError,
    SemanticError,
    ValidationError,
    redact_error_summary,
)
from harmony_use.models import ActionResult, SafetyConfig
from harmony_use.safety.guard import SafetyGuard
from harmony_use.semantic.locator import Locator, LocatorSpec
from harmony_use.semantic.results import FailureCapture, SemanticReason


def emit(obj, as_json=False):
    if as_json:
        print(
            json.dumps(
                obj,
                ensure_ascii=False,
                indent=2,
                default=lambda item: (
                    item.to_dict()
                    if hasattr(item, "to_dict")
                    else getattr(item, "__dict__", str(item))
                ),
            )
        )
    elif isinstance(obj, str):
        print(obj)
    else:
        print(
            json.dumps(
                obj,
                ensure_ascii=False,
                default=lambda item: (
                    item.to_dict()
                    if hasattr(item, "to_dict")
                    else getattr(item, "__dict__", str(item))
                ),
            )
        )


def _add_global_args(target_parser, suppress_defaults=False):
    default_none = argparse.SUPPRESS if suppress_defaults else None
    default_false = argparse.SUPPRESS if suppress_defaults else False
    target_parser.add_argument(
        "--target",
        default=default_none,
        help="HDC device target serial or wireless <host:port>",
    )
    target_parser.add_argument("--display", type=int, default=default_none)
    target_parser.add_argument("--hdc", default=default_none)
    target_parser.add_argument(
        "--transport", choices=["cli", "auto", "server"], default=default_none
    )
    target_parser.add_argument(
        "--server-port",
        type=int,
        default=default_none,
        help="Local HDC server TCP port (e.g. 8710 or 18710 on HarmonyOS PC; not the device --target port)",
    )
    target_parser.add_argument("--json", action="store_true", default=default_false)
    target_parser.add_argument("--dry-run", action="store_true", default=default_false)
    target_parser.add_argument(
        "--allow-blocked-keys", action="store_true", default=default_false
    )
    target_parser.add_argument(
        "--hitl-guard", action="store_true", default=default_false
    )
    target_parser.add_argument(
        "--allow-device-admin", action="store_true", default=default_false
    )


def _add_failure_args(parser):
    parser.add_argument("--failure-dir")
    parser.add_argument("--save-failure-layout", action="store_true")
    parser.add_argument("--save-failure-screenshot", action="store_true")


def _parse_failure_capture(args):
    failure_dir = getattr(args, "failure_dir", None)
    save_layout = bool(getattr(args, "save_failure_layout", False))
    save_screenshot = bool(getattr(args, "save_failure_screenshot", False))
    if (save_layout or save_screenshot) and not failure_dir:
        raise ValidationError(
            "--save-failure-layout and --save-failure-screenshot require --failure-dir"
        )
    if failure_dir is not None:
        return FailureCapture(
            directory=failure_dir,
            save_layout=save_layout,
            save_screenshot=save_screenshot,
        )
    return None


def _parse_locator_json(raw_json: str, cli_display: int | None) -> LocatorSpec:
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValidationError("invalid locator JSON") from exc
    if not isinstance(data, dict):
        raise ValidationError("locator must be a JSON object")
    if cli_display is not None:
        if "display_id" in data and data["display_id"] != cli_display:
            raise ValidationError("conflicting --display and locator display_id")
        data = {**data, "display_id": cli_display}
    return LocatorSpec.from_dict(data)


def _parse_condition_value(state: str, raw_value: str | None):
    if raw_value is None:
        return None
    if state == "count":
        if not raw_value.isascii() or not raw_value.isdecimal():
            raise ValidationError("count value must be a non-negative integer")
        return int(raw_value)
    if state == "text_equals":
        return raw_value
    raise ValidationError(f"state {state!r} does not accept --value")


def _resolve_window_arg(device, raw_window):
    if raw_window is None:
        return None
    if isinstance(raw_window, int) and not isinstance(raw_window, bool):
        return raw_window
    text = str(raw_window).strip()
    if text.lstrip("+-").isdigit():
        return int(text)
    return device._find_window(text).window_id


def _read_stdin_fill_value() -> str:
    raw_bytes = sys.stdin.buffer.read()
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValidationError("invalid UTF-8 on stdin") from exc
    if "\n" in text or "\r" in text:
        raise ValidationError("fill does not support multiline values (CR/LF)")
    return text


def build_parser():
    parser = argparse.ArgumentParser(
        prog="harmony-use",
        description="Computer-use toolkit for HarmonyOS devices",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    _add_global_args(parser, suppress_defaults=False)
    sub_globals = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    _add_global_args(sub_globals, suppress_defaults=True)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_sub(name, **kwargs):
        parents = list(kwargs.pop("parents", []))
        parents.append(sub_globals)
        kwargs.setdefault("allow_abbrev", False)
        return sub.add_parser(name, parents=parents, **kwargs)

    add_sub("devices")
    add_sub("info")
    windows = add_sub("windows")
    windows.add_argument("--all", action="store_true")
    add_sub("cursor")
    add_sub("selftest")
    add_sub(
        "doctor",
        help="Diagnose HDC, device access and optional features without injecting input",
    )
    mcp_cmd = add_sub("mcp")
    mcp_cmd.add_argument(
        "--profile",
        choices=["full", "compact"],
        default=None,
        help="Tool profile: 'full' (34/42 tools) or 'compact' (14/22 core tools)",
    )

    bridge_cmd = add_sub(
        "bridge",
        help="Start or inspect the local TCP HDC server for sandboxed clients (run in HiShell)",
    )
    bridge_cmd.add_argument("--port", type=int, default=None, help="TCP port (default 18710 on PC, 8710 otherwise)")
    bridge_cmd.add_argument("--connect", action="append", default=[], metavar="ADDR", help="Wireless target <host:port> to tconn after bridge starts (repeatable)")
    bridge_cmd.add_argument("--status", action="store_true", help="Only inspect whether a TCP HDC server is running")

    init_cmd = add_sub(
        "init",
        help="Configure harmony-use skill/MCP for supported agent clients",
    )
    init_sub = init_cmd.add_subparsers(dest="init_client", required=True)
    wb_init = init_sub.add_parser(
        "workbuddy",
        parents=[sub_globals],
        allow_abbrev=False,
        help="Install WorkBuddy skill and/or merge harmony-use into ~/.workbuddy/mcp.json",
    )
    wb_init.add_argument("--mode", choices=["both", "skill", "mcp"], default="both")
    wb_init.add_argument("--profile", choices=["compact", "full"], default="compact")
    wb_init.add_argument("--workbuddy-dir", default=None, help="Override ~/.workbuddy directory")

    probe = add_sub("probe")
    probe.add_argument("--level", choices=["L0", "L1", "L2"], default="L0")
    probe.add_argument("--helper", help="probe helper target, e.g. bundle/ability")
    probe.add_argument("--save", action="store_true", help="archive the report JSON")
    probe.add_argument("--diff", metavar="OLD_JSON", help="diff a fresh run against an archived report")
    probe.add_argument("--report", action="store_true", help="print a paste-ready community report")

    shot = add_sub(
        "screenshot",
        aliases=["shot"],
        help="Capture a JPEG screenshot (downscaled to --max-width 1280 unless --full-res; click/tap/ui-tree use physical_width x physical_height)",
    )
    shot.add_argument("--out", "--path", dest="out", help="Output JPEG file path")
    shot.add_argument(
        "--max-width",
        type=int,
        default=1280,
        help="Max output width in pixels (default 1280; downscaled unless --full-res)",
    )
    shot.add_argument(
        "--full-res",
        action="store_true",
        help="Save at full physical display resolution (matches click/tap/ui-tree coordinates)",
    )

    tree = add_sub("ui-tree", aliases=["tree"])
    tree.add_argument(
        "--max-elements",
        type=int,
        default=200,
        help="Max compact elements to return (0 for unlimited; default 200)",
    )
    tree.add_argument("--compact", action="store_true")
    tree.add_argument("--bundle")
    tree.add_argument(
        "--window",
        default=None,
        help="Window ID or name (e.g. 516 or maigit0)",
    )
    tree.add_argument("--merge-windows", dest="merge_windows", action="store_true", default=None)
    tree.add_argument("--no-merge-windows", dest="merge_windows", action="store_false")
    tree.add_argument("--raw-out")

    focus = add_sub("focus")
    focus.add_argument("window", nargs="?")
    focus.add_argument(
        "--activate",
        action="store_true",
        help="If occluded, resolve the window's app bundle and launch/raise it to the foreground",
    )

    apps = add_sub("apps")
    apps.add_argument("--keyword")

    launch = add_sub("launch")
    launch.add_argument("bundle")
    launch.add_argument("--ability")

    stop = add_sub("stop")
    stop.add_argument("bundle")

    click = add_sub(
        "click",
        help="Click at physical display coordinates (physical_width x physical_height)",
    )
    click.add_argument("x", type=int)
    click.add_argument("y", type=int)
    click.add_argument("--button", choices=["left", "right", "middle"], default="left")
    click.add_argument("--clicks", type=int, choices=[1, 2, 3], default=1)

    for name in ("hover", "tap"):
        command = add_sub(
            name,
            help=f"{name.capitalize()} at physical display coordinates (physical_width x physical_height)",
        )
        command.add_argument("x", type=int)
        command.add_argument("y", type=int)

    element = add_sub("click-element")
    group = element.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--ref",
        type=int,
        help="Index in the current layout only. Across CLI calls prefer --text --exact.",
    )
    group.add_argument("--text")
    group.add_argument("--locator", help="JSON LocatorSpec")
    element.add_argument("--exact", action="store_true")
    element.add_argument("--timeout", type=float, default=None)
    element.add_argument("--interval", type=float, default=None)
    _add_failure_args(element)

    find_cmd = add_sub("find")
    find_cmd.add_argument("--locator", required=True, help="JSON LocatorSpec")
    find_cmd.add_argument("--limit", type=int, default=20)
    _add_failure_args(find_cmd)

    for wname in ("wait-for", "expect"):
        wcmd = add_sub(wname)
        wcmd.add_argument("--locator", required=True, help="JSON LocatorSpec")
        wcmd.add_argument("--state", default="present")
        wcmd.add_argument("--value", default=None)
        wcmd.add_argument("--timeout", type=float, default=5.0)
        wcmd.add_argument("--interval", type=float, default=0.4)
        _add_failure_args(wcmd)

    fill_cmd = add_sub("fill")
    fill_cmd.add_argument("--locator", required=True, help="JSON LocatorSpec")
    val_group = fill_cmd.add_mutually_exclusive_group(required=True)
    val_group.add_argument("--value")
    val_group.add_argument("--value-stdin", action="store_true")
    fill_cmd.add_argument(
        "--mode",
        choices=["auto", "uitest", "paste", "paste_restore"],
        default="auto",
    )
    fill_cmd.add_argument("--timeout", type=float, default=10.0)
    fill_cmd.add_argument("--interval", type=float, default=0.4)
    _add_failure_args(fill_cmd)

    scroll_into = add_sub("scroll-into-view")
    scroll_into.add_argument("--locator", required=True, help="Target JSON LocatorSpec")
    scroll_into.add_argument("--container", required=True, help="Container JSON LocatorSpec")
    scroll_into.add_argument("--direction", choices=["up", "down"], default="down")
    scroll_into.add_argument("--method", choices=["auto", "wheel", "swipe"], default="auto")
    scroll_into.add_argument("--max-steps", type=int, default=8)
    scroll_into.add_argument("--timeout", type=float, default=45.0)
    scroll_into.add_argument("--wheel-amount", type=int, default=None)
    scroll_into.add_argument("--swipe-ratio", type=float, default=None)
    _add_failure_args(scroll_into)

    obs = add_sub("observe")
    obs.add_argument("--bundle")
    obs.add_argument(
        "--window",
        default=None,
        help="Window ID or name (e.g. 516 or maigit0)",
    )
    obs.add_argument("--merge-windows", dest="merge_windows", action="store_true", default=None)
    obs.add_argument("--no-merge-windows", dest="merge_windows", action="store_false")
    obs.add_argument("--max-elements", type=int, default=150)
    obs.add_argument("--include-screenshot", action="store_true")
    obs.add_argument("--out")
    obs.add_argument("--max-width", type=int, default=1280)
    obs.add_argument("--timeout", type=float, default=15.0)

    drag = add_sub("drag")
    for name in ("x1", "y1", "x2", "y2"):
        drag.add_argument(name, type=int)
    drag.add_argument("--duration-ms", type=int, default=500)

    scroll = add_sub("scroll")
    scroll.add_argument("x", type=int)
    scroll.add_argument("y", type=int)
    scroll.add_argument(
        "--direction", choices=["up", "down", "left", "right"], default="down"
    )
    scroll.add_argument("--amount", type=int, default=3)
    scroll.add_argument(
        "--method",
        choices=["auto", "swipe"],
        default="auto",
        help="Use swipe for small PC wheel steps (100 physical pixels per unit)",
    )

    swipe = add_sub("swipe")
    for name in ("x1", "y1", "x2", "y2"):
        swipe.add_argument(name, type=int)
    swipe.add_argument("--velocity", type=int, default=600)

    key = add_sub("key")
    key.add_argument("keys", nargs="+")
    keys = add_sub("keys")
    keys.add_argument("--list", action="store_true")

    text = add_sub("type")
    text.add_argument("text")
    text.add_argument("--x", type=int)
    text.add_argument("--y", type=int)
    text.add_argument("--at", nargs=2, type=int, metavar=("X", "Y"))
    text.add_argument(
        "--submit",
        action="store_true",
        help="Wait briefly after typing/pasting and dispatch Enter best-effort without verifying navigation (submit_verified: false); use 'fill' + 'expect'/'wait-change' when verification is required.",
    )
    text.add_argument(
        "--mode",
        choices=["auto", "uitest", "paste", "paste_restore"],
        default="auto",
        help="Explicit paste discovers the helper and overwrites the clipboard. "
        "Auto uses paste only with a configured backend. System uitest "
        "input can also change the clipboard. paste_restore uses the foreground "
        "PC helper for one local text record. Manual recovery exits 1. Do not retry automatically.",
    )


    connect_cmd = add_sub("connect")
    connect_cmd.add_argument("addr", help="<host:port>")

    disconnect_cmd = add_sub("disconnect")
    disconnect_cmd.add_argument("addr", help="<host:port>")

    install = add_sub("install")
    install.add_argument("path")
    install.add_argument("--replace", action="store_true", default=True)
    install.add_argument("--no-replace", dest="replace", action="store_false")

    uninstall = add_sub("uninstall")
    uninstall.add_argument("bundle")

    add_sub("top-app")

    app_info = add_sub("app-info")
    app_info.add_argument("bundle")

    push = add_sub("push")
    push.add_argument("local")
    push.add_argument("remote")

    pull = add_sub("pull")
    pull.add_argument("remote")
    pull.add_argument("local")

    add_sub("fport-ls")

    fport = add_sub("fport")
    fport.add_argument("local")
    fport.add_argument("remote")
    fport.add_argument("--reverse", action="store_true")

    fport_rm = add_sub("fport-rm")
    fport_rm.add_argument("local")
    fport_rm.add_argument("remote")

    add_sub("status")

    hilog = add_sub("hilog")
    hilog.add_argument("--lines", type=int, default=200)
    hilog.add_argument("--level")
    hilog.add_argument("--tag")
    hilog.add_argument("--domain")
    hilog.add_argument("--regex")

    annotated = add_sub("annotated-screenshot", aliases=["som"])
    annotated.add_argument("--out", "--path", dest="out", help="Output JPEG file path")
    annotated.add_argument("--max-width", type=int, default=1280)
    annotated.add_argument("--max-elements", type=int, default=80)
    annotated.add_argument("--only-interactive", action="store_true")
    annotated.add_argument("--bundle")
    annotated.add_argument(
        "--window",
        default=None,
        help="Window ID or name (e.g. 516 or maigit0)",
    )

    zoom = add_sub("zoom")
    for name in ("x", "y", "width", "height"):
        zoom.add_argument(name, type=int)
    zoom.add_argument("--out", "--path", dest="out", help="Output JPEG file path")
    zoom.add_argument(
        "--coord-space", choices=["physical", "screenshot"], default="screenshot"
    )
    zoom.add_argument("--max-width", type=int, default=1280)

    window_shot = add_sub("window-shot")
    window_shot.add_argument("window")
    window_shot.add_argument("--out", "--path", dest="out", help="Output JPEG file path")
    window_shot.add_argument("--max-width", type=int, default=1280)

    wait_change = add_sub("wait-change")
    wait_change.add_argument("--timeout", type=float, default=10.0)
    wait_change.add_argument("--interval", type=float, default=0.5)
    wait_change.add_argument("--threshold", type=float, default=0.01)

    add_sub("clipboard-info")
    hold = add_sub("hold-key")
    hold.add_argument("keys", nargs="+")
    hold.add_argument("--duration-ms", type=int, default=500)
    return parser


def _env_flag(name):
    return os.environ.get(name, "").lower() in {"1", "true", "yes", "on"}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "probe" and args.report and (args.json or args.diff):
        parser.error("--report cannot be combined with --json or --diff")
    safety = SafetyConfig(
        dry_run=args.dry_run,
        allow_blocked_keys=args.allow_blocked_keys,
        hitl_guard=args.hitl_guard,
        allow_device_admin=args.allow_device_admin
        or _env_flag("HARMONY_ALLOW_DEVICE_ADMIN"),
    )
    connect_kwargs = {}
    if args.transport is not None:
        connect_kwargs["transport"] = args.transport
    if args.server_port is not None:
        connect_kwargs["server_port"] = args.server_port

    if args.cmd == "mcp":
        from harmony_use.mcp.server import MCPServer
        from harmony_use.transport import list_targets, run_global_host_command

        default_target = (args.target or os.environ.get("HARMONY_TARGET") or "").strip() or None
        profile = args.profile or os.environ.get("HARMONY_MCP_PROFILE", "").strip().lower() or "full"
        MCPServer(
            device_factory=lambda target=None: connect(
                args.target if target is None else target,
                args.hdc,
                safety,
                **connect_kwargs,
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

    try:
        command = args.cmd
        legacy_display = 0 if args.display is None else args.display
        semantic_cmd = command in {
            "find",
            "wait-for",
            "expect",
            "fill",
            "scroll-into-view",
            "observe",
        } or (command == "click-element" and args.locator is not None)

        if command == "click-element" and args.locator is None:
            if (
                args.timeout is not None
                or args.interval is not None
                or args.failure_dir is not None
                or args.save_failure_layout
                or args.save_failure_screenshot
            ):
                raise ValidationError(
                    "--timeout, --interval, and failure capture flags require --locator"
                )
        if command == "click-element" and args.locator is not None and args.exact:
            raise ValidationError("--exact cannot be used with --locator")

        # Pre-connect validation for semantic commands so invalid args never open HDC
        parsed_spec = None
        parsed_container = None
        parsed_failure = None
        parsed_value = None
        if semantic_cmd and command != "observe":
            parsed_failure = _parse_failure_capture(args)
            parsed_spec = _parse_locator_json(args.locator, args.display)
            if command in {"wait-for", "expect"}:
                from harmony_use.semantic.results import (
                    validate_state_and_value,
                    validate_wait_args,
                )

                parsed_value = _parse_condition_value(args.state, args.value)
                validate_state_and_value(args.state, parsed_value)
                validate_wait_args(args.timeout, args.interval)
            elif command == "fill":
                parsed_value = (
                    _read_stdin_fill_value() if args.value_stdin else args.value
                )
                if "\n" in parsed_value or "\r" in parsed_value:
                    raise ValidationError("fill does not support multiline values (CR/LF)")
            elif command == "scroll-into-view":
                parsed_container = _parse_locator_json(args.container, args.display)
                if (
                    parsed_container.display_id != parsed_spec.display_id
                    or parsed_container.bundle_name != parsed_spec.bundle_name
                    or parsed_container.window_id != parsed_spec.window_id
                    or parsed_container.merge_windows != parsed_spec.merge_windows
                ):
                    raise ValidationError("container and target must share the same scope")
        elif command == "observe":
            if bool(args.include_screenshot) != bool(args.out):
                raise ValidationError(
                    "--include-screenshot and --out must be provided together"
                )

        if command == "doctor":
            from harmony_use.doctor import diagnose, format_report

            report = diagnose(
                target=args.target,
                hdc_path=args.hdc,
                transport=args.transport,
                server_port=args.server_port,
                display_id=legacy_display,
            )
            emit(report if args.json else format_report(report), args.json)
            return 0 if report["ok"] else 1
        if command == "bridge":
            from harmony_use.bridge import ensure_bridge, format_bridge_report

            port = args.port if args.port is not None else args.server_port
            report = ensure_bridge(
                port=port,
                hdc_path=args.hdc,
                connect_addrs=args.connect,
                guard=SafetyGuard(safety),
                status_only=args.status,
                dry_run=safety.dry_run,
            )
            emit(report if args.json else format_bridge_report(report), args.json)
            return 0 if report["ok"] else 1
        if command == "init":
            if args.init_client == "workbuddy":
                from harmony_use.init_client import format_init_workbuddy_report, init_workbuddy

                report = init_workbuddy(
                    workbuddy_dir=args.workbuddy_dir,
                    mode=args.mode,
                    transport=args.transport or "server",
                    profile=args.profile,
                    allow_device_admin=safety.allow_device_admin,
                    hitl_guard=safety.hitl_guard,
                    dry_run=safety.dry_run,
                    server_port=args.server_port,
                    hdc_path=args.hdc,
                )
                emit(report if args.json else format_init_workbuddy_report(report), args.json)
                return 0 if report["ok"] else 1
            raise ValidationError(f"unsupported init client: {args.init_client}")
        if command == "devices":
            from harmony_use.transport import list_targets

            emit(
                list_targets(
                    args.hdc,
                    transport=args.transport,
                    server_port=args.server_port,
                ),
                True,
            )
            return 0
        if command == "keys":
            from harmony_use.actions.keycodes import list_keycodes

            emit(list_keycodes(), args.json)
            return 0
        if command in {"connect", "disconnect"}:
            from harmony_use.actions.management import (
                connect_wireless_argv,
                disconnect_wireless_argv,
            )
            from harmony_use.transport import run_global_host_command

            action_name = (
                "connect_wireless" if command == "connect" else "disconnect_wireless"
            )
            SafetyGuard(safety).check_device_admin(action_name)
            cmd_argv = (
                connect_wireless_argv(args.addr)
                if command == "connect"
                else disconnect_wireless_argv(args.addr)
            )
            if safety.dry_run:
                out = ActionResult(
                    True, action_name, {"dry_run": True, "addr": args.addr}
                ).to_dict()
            else:
                res = run_global_host_command(
                    cmd_argv,
                    hdc_path=args.hdc,
                    transport=args.transport,
                    server_port=args.server_port,
                    check=True,
                )
                detail = {"addr": args.addr}
                if res.stdout.strip():
                    detail["output"] = res.stdout.strip()
                out = ActionResult(True, action_name, detail).to_dict()
            emit(out, args.json)
            return 0

        device = connect(args.target, args.hdc, safety, **connect_kwargs)
        if command == "info":
            out = device.info(refresh=True).to_dict()
        elif command in {"screenshot", "shot"}:
            max_width = None if args.full_res else args.max_width
            shot = device.screenshot(
                display_id=legacy_display, max_width=max_width, save_path=args.out
            )
            out = {
                "path": shot.path,
                "width": shot.width,
                "height": shot.height,
                "physical_width": shot.physical_width,
                "physical_height": shot.physical_height,
                "bytes": len(shot.data),
            }
        elif command in {"ui-tree", "tree"}:
            if args.max_elements < 0:
                raise ValidationError(
                    "max_elements must be a non-negative integer (0 for unlimited)"
                )
            limit = None if args.max_elements == 0 else args.max_elements
            resolved_window = _resolve_window_arg(device, args.window)
            merge_windows = True if args.merge_windows is None else args.merge_windows
            tree = device.ui_tree(
                display_id=legacy_display,
                bundle_name=args.bundle,
                window_id=resolved_window,
                merge_windows=merge_windows,
                max_elements=limit,
                save_raw_path=args.raw_out,
            )
            out = tree.to_dict() if args.json else tree.to_compact_text(limit)
        elif command == "windows":
            out = [
                window.to_dict() for window in device.windows(include_hidden=args.all)
            ]
        elif command == "focus":
            if args.window is None:
                focused = device.focused_window()
                out = focused.to_dict() if focused else None
            else:
                out = device.focus_window(args.window, activate=args.activate).to_dict()
        elif command == "cursor":
            cursor = device.cursor()
            out = cursor.__dict__ if cursor else None
        elif command == "apps":
            out = device.list_apps(args.keyword)
        elif command == "launch":
            try:
                out = device.launch_app(args.bundle, args.ability).to_dict()
            except CommandExecutionError as exc:
                if "." not in args.bundle:
                    from harmony_use.perception.windows import resolve_window_bundle

                    try:
                        win = device._find_window(args.bundle, include_hidden=True)
                        resolved_bundle = resolve_window_bundle(device.transport, win.pid)
                    except Exception:
                        resolved_bundle = None
                    if resolved_bundle:
                        raise CommandExecutionError(
                            f"{exc}; hint: 'launch' expects a bundle name, not a window name "
                            f"(window {win.name!r} -> {resolved_bundle!r}; try: harmony-use launch {resolved_bundle})",
                            exc.command,
                            exc.returncode,
                            exc.stdout,
                            exc.stderr,
                        ) from exc
                raise
        elif command == "stop":
            out = device.stop_app(args.bundle).to_dict()
        elif command == "click":
            out = device.click(
                args.x,
                args.y,
                button=args.button,
                clicks=args.clicks,
                display_id=legacy_display,
            ).to_dict()
        elif command == "hover":
            out = device.hover(args.x, args.y, display_id=legacy_display).to_dict()
        elif command == "tap":
            out = device.tap(args.x, args.y, display_id=legacy_display).to_dict()
        elif command == "click-element":
            if args.locator is not None:
                loc = Locator(device, parsed_spec)
                out = loc.click(
                    timeout_s=5.0 if args.timeout is None else args.timeout,
                    interval_s=0.4 if args.interval is None else args.interval,
                    failure=parsed_failure,
                ).to_dict()
            else:
                out = device.click_element(
                    ref=args.ref,
                    text=args.text,
                    exact=args.exact,
                    display_id=args.display,
                ).to_dict()
        elif command == "find":
            out = Locator(device, parsed_spec).find(
                limit=args.limit, failure=parsed_failure
            ).to_dict()
        elif command == "wait-for":
            out = Locator(device, parsed_spec).wait_for(
                state=args.state,
                value=parsed_value,
                timeout_s=args.timeout,
                interval_s=args.interval,
                failure=parsed_failure,
            ).to_dict()
        elif command == "expect":
            out = Locator(device, parsed_spec).expect(
                state=args.state,
                value=parsed_value,
                timeout_s=args.timeout,
                interval_s=args.interval,
                failure=parsed_failure,
            ).to_dict()
        elif command == "fill":
            out = Locator(device, parsed_spec).fill(
                parsed_value,
                mode=args.mode,
                timeout_s=args.timeout,
                interval_s=args.interval,
                failure=parsed_failure,
            ).to_dict()
        elif command == "scroll-into-view":
            out = Locator(device, parsed_spec).scroll_into_view(
                container=Locator(device, parsed_container),
                direction=args.direction,
                method=args.method,
                max_steps=args.max_steps,
                timeout_s=args.timeout,
                wheel_amount=args.wheel_amount,
                swipe_ratio=args.swipe_ratio,
                failure=parsed_failure,
            ).to_dict()
        elif command == "observe":
            resolved_window = _resolve_window_arg(device, args.window)
            obs_res = device.observe(
                display_id=legacy_display,
                bundle_name=args.bundle,
                window_id=resolved_window,
                merge_windows=args.merge_windows,
                max_elements=args.max_elements,
                include_screenshot=args.include_screenshot,
                max_width=args.max_width,
                timeout_s=args.timeout,
            )
            if args.include_screenshot and obs_res.screenshot is not None:
                obs_res.screenshot.save(args.out)
            out = obs_res.to_dict(include_elements=True)
            if args.include_screenshot and obs_res.screenshot is not None:
                out["screenshot_path"] = obs_res.screenshot.path
        elif command == "drag":
            out = device.drag(
                args.x1,
                args.y1,
                args.x2,
                args.y2,
                args.duration_ms,
                legacy_display,
            ).to_dict()
        elif command == "scroll":
            out = device.scroll(
                args.x,
                args.y,
                args.direction,
                args.amount,
                legacy_display,
                method=args.method,
            ).to_dict()
        elif command == "swipe":
            out = device.swipe(
                args.x1,
                args.y1,
                args.x2,
                args.y2,
                args.velocity,
                legacy_display,
            ).to_dict()
        elif command == "key":
            keys = args.keys if len(args.keys) > 1 else args.keys[0]
            out = device.press_key(keys, legacy_display).to_dict()

        elif command in {"annotated-screenshot", "som"}:
            resolved_window = _resolve_window_arg(device, args.window)
            annotated = device.annotated_screenshot(
                display_id=legacy_display,
                max_width=args.max_width,
                max_elements=args.max_elements,
                only_interactive=args.only_interactive,
                bundle_name=args.bundle,
                window_id=resolved_window,
                save_path=args.out,
            )
            out = {
                "path": annotated.screenshot.path,
                "drawn_refs": annotated.drawn_refs,
                **annotated.to_dict(),
                "legend": annotated.legend_text,
            }
        elif command == "zoom":
            shot = device.zoom_screenshot(
                args.x,
                args.y,
                args.width,
                args.height,
                display_id=legacy_display,
                coord_space=args.coord_space,
                max_width=args.max_width,
                save_path=args.out,
            )
            out = {
                "path": shot.path,
                "width": shot.width,
                "height": shot.height,
                "physical_width": shot.physical_width,
                "physical_height": shot.physical_height,
                "mapper": shot.mapper.to_dict(),
                "bytes": len(shot.data),
            }
        elif command == "window-shot":
            shot = device.window_screenshot(
                args.window, max_width=args.max_width, save_path=args.out
            )
            out = {
                "path": shot.path,
                "width": shot.width,
                "height": shot.height,
                "mapper": shot.mapper.to_dict(),
                "bytes": len(shot.data),
            }
        elif command == "wait-change":
            out = device.wait_for_change(
                timeout_s=args.timeout,
                interval_s=args.interval,
                threshold=args.threshold,
                display_id=legacy_display,
            ).to_dict()
        elif command == "clipboard-info":
            out = device.clipboard_info().to_dict()
        elif command == "hold-key":
            keys = args.keys if len(args.keys) > 1 else args.keys[0]
            out = device.hold_key(
                keys, duration_ms=args.duration_ms, display_id=legacy_display
            ).to_dict()
        elif command == "type":
            x = args.x
            y = args.y
            if args.at:
                x, y = args.at
            out = device.type_text(
                args.text, x, y, legacy_display, submit=args.submit, mode=args.mode
            ).to_dict()

        elif command == "install":
            out = device.install_app(args.path, args.replace).to_dict()
        elif command == "uninstall":
            out = device.uninstall_app(args.bundle).to_dict()
        elif command == "top-app":
            out = device.top_app()
        elif command == "app-info":
            out = device.app_info(args.bundle)
        elif command == "push":
            out = device.push_file(args.local, args.remote).to_dict()
        elif command == "pull":
            out = device.pull_file(args.remote, args.local).to_dict()
        elif command == "fport-ls":
            out = device.list_port_forwards()
        elif command == "fport":
            out = device.forward_port(args.local, args.remote, args.reverse).to_dict()
        elif command == "fport-rm":
            out = device.remove_port_forward(args.local, args.remote).to_dict()
        elif command == "status":
            out = device.system_status()
        elif command == "hilog":
            out = device.hilog(args.lines, args.level, args.tag, args.domain, args.regex)

        elif command == "selftest":
            out = device.selftest()
        elif command == "probe":
            from harmony_use.probe import (
                format_community_report,
                format_diff,
                format_table,
                run_probes,
                save_report,
            )
            from harmony_use.probe.models import (
                ProbeReport,
                diff_reports,
                diff_to_dict,
            )

            report = run_probes(
                device,
                max_level=args.level,
                helper=args.helper,
                display_id=legacy_display,
            )
            saved_path = save_report(report) if args.save else None
            diff = diff_reports(ProbeReport.load(args.diff), report) if args.diff else None
            if args.report:
                print(format_community_report(report))
            elif args.json:
                payload = report.to_dict()
                if saved_path:
                    payload["saved_to"] = str(saved_path)
                if diff is not None:
                    payload["diff"] = diff_to_dict(diff)
                emit(payload, True)
            else:
                print(format_table(report))
                if saved_path:
                    print(f"saved: {saved_path}")
                if diff is not None:
                    print(f"\n=== diff vs {args.diff} ===")
                    print(format_diff(diff))
            return 0
        else:
            raise RuntimeError(f"unknown command {command}")

        emit(out, args.json or command in {"selftest", "devices"} or semantic_cmd)
        if command in {"selftest", "type"} or semantic_cmd:
            return 0 if out["ok"] else 1
        return 0
    except SemanticError as exc:
        res = exc.result
        if (
            res.dispatch == "not_sent"
            and getattr(res, "steps", 0) == 0
            and not res.requires_user_action
            and res.reason in {SemanticReason.TRANSPORT_ERROR.value, SemanticReason.INVALID_ARGUMENT.value}
        ):
            payload = {"error": str(exc), "type": type(exc).__name__, "reason": res.reason}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
            else:
                print(f"error: {str(exc)}", file=sys.stderr)
            return 2
        emit(res.to_dict(), True)
        return 1
    except Exception as exc:
        if "semantic_cmd" in locals() and semantic_cmd:
            message = redact_error_summary(exc)
        else:
            message = (
                exc.diagnostic() if isinstance(exc, CommandExecutionError) else str(exc)
            )
        if args.json:
            print(
                json.dumps(
                    {"error": message, "type": type(exc).__name__}, ensure_ascii=False
                ),
                file=sys.stderr,
            )
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
