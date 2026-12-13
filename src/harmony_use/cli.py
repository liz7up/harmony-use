"""Command-line interface for harmony-use."""

from __future__ import annotations

import argparse
import json
import os
import sys

from harmony_use import __version__
from harmony_use.device import connect
from harmony_use.errors import CommandExecutionError
from harmony_use.models import ActionResult, SafetyConfig
from harmony_use.safety.guard import SafetyGuard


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
    default_display = argparse.SUPPRESS if suppress_defaults else 0
    default_false = argparse.SUPPRESS if suppress_defaults else False
    target_parser.add_argument("--target", default=default_none)
    target_parser.add_argument("--display", type=int, default=default_display)
    target_parser.add_argument("--hdc", default=default_none)
    target_parser.add_argument(
        "--transport", choices=["cli", "auto", "server"], default=default_none
    )
    target_parser.add_argument("--server-port", type=int, default=default_none)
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
    add_sub("mcp")

    probe = add_sub("probe")
    probe.add_argument("--level", choices=["L0", "L1", "L2"], default="L0")
    probe.add_argument("--helper", help="probe helper target, e.g. bundle/ability")
    probe.add_argument("--save", action="store_true", help="archive the report JSON")
    probe.add_argument("--diff", metavar="OLD_JSON", help="diff a fresh run against an archived report")
    probe.add_argument("--report", action="store_true", help="print a paste-ready community report")

    shot = add_sub("screenshot", aliases=["shot"])
    shot.add_argument("--out")
    shot.add_argument("--max-width", type=int, default=1280)
    shot.add_argument("--full-res", action="store_true")

    tree = add_sub("ui-tree", aliases=["tree"])
    tree.add_argument("--max-elements", type=int, default=200)
    tree.add_argument("--compact", action="store_true")
    tree.add_argument("--bundle")
    tree.add_argument("--window", type=int)
    tree.add_argument("--raw-out")

    focus = add_sub("focus")
    focus.add_argument("window", nargs="?")

    apps = add_sub("apps")
    apps.add_argument("--keyword")

    launch = add_sub("launch")
    launch.add_argument("bundle")
    launch.add_argument("--ability")

    stop = add_sub("stop")
    stop.add_argument("bundle")

    click = add_sub("click")
    click.add_argument("x", type=int)
    click.add_argument("y", type=int)
    click.add_argument("--button", choices=["left", "right", "middle"], default="left")
    click.add_argument("--clicks", type=int, choices=[1, 2, 3], default=1)

    for name in ("hover", "tap"):
        command = add_sub(name)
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
    element.add_argument("--exact", action="store_true")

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
    text.add_argument("--submit", action="store_true")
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
    annotated.add_argument("--out")
    annotated.add_argument("--max-width", type=int, default=1280)
    annotated.add_argument("--max-elements", type=int, default=80)
    annotated.add_argument("--only-interactive", action="store_true")
    annotated.add_argument("--bundle")
    annotated.add_argument("--window", type=int)

    zoom = add_sub("zoom")
    for name in ("x", "y", "width", "height"):
        zoom.add_argument(name, type=int)
    zoom.add_argument("--out")
    zoom.add_argument(
        "--coord-space", choices=["physical", "screenshot"], default="screenshot"
    )
    zoom.add_argument("--max-width", type=int, default=1280)

    window_shot = add_sub("window-shot")
    window_shot.add_argument("window")
    window_shot.add_argument("--out")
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
        from harmony_use.transport import run_global_host_command

        MCPServer(
            device_factory=lambda: connect(
                args.target, args.hdc, safety, **connect_kwargs
            ),
            allow_device_admin=safety.allow_device_admin,
            dry_run=safety.dry_run,
            global_command_runner=lambda cmd_argv: run_global_host_command(
                cmd_argv, hdc_path=args.hdc, **connect_kwargs
            ),
        ).serve()
        return 0

    try:
        command = args.cmd
        if command == "doctor":
            from harmony_use.doctor import diagnose, format_report

            report = diagnose(
                target=args.target,
                hdc_path=args.hdc,
                transport=args.transport,
                server_port=args.server_port,
                display_id=args.display,
            )
            emit(report if args.json else format_report(report), args.json)
            return 0 if report["ok"] else 1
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
                display_id=args.display, max_width=max_width, save_path=args.out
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
            tree = device.ui_tree(
                display_id=args.display,
                bundle_name=args.bundle,
                window_id=args.window,
                max_elements=args.max_elements,
                save_raw_path=args.raw_out,
            )
            out = (
                tree.to_dict() if args.json else tree.to_compact_text(args.max_elements)
            )
        elif command == "windows":
            out = [
                window.to_dict() for window in device.windows(include_hidden=args.all)
            ]
        elif command == "focus":
            if args.window is None:
                focused = device.focused_window()
                out = focused.to_dict() if focused else None
            else:
                out = device.focus_window(args.window).to_dict()
        elif command == "cursor":
            cursor = device.cursor()
            out = cursor.__dict__ if cursor else None
        elif command == "apps":
            out = device.list_apps(args.keyword)
        elif command == "launch":
            out = device.launch_app(args.bundle, args.ability).to_dict()
        elif command == "stop":
            out = device.stop_app(args.bundle).to_dict()
        elif command == "click":
            out = device.click(
                args.x,
                args.y,
                button=args.button,
                clicks=args.clicks,
                display_id=args.display,
            ).to_dict()
        elif command == "hover":
            out = device.hover(args.x, args.y, display_id=args.display).to_dict()
        elif command == "tap":
            out = device.tap(args.x, args.y, display_id=args.display).to_dict()
        elif command == "click-element":
            out = device.click_element(
                ref=args.ref,
                text=args.text,
                exact=args.exact,
                display_id=args.display,
            ).to_dict()
        elif command == "drag":
            out = device.drag(
                args.x1,
                args.y1,
                args.x2,
                args.y2,
                args.duration_ms,
                args.display,
            ).to_dict()
        elif command == "scroll":
            out = device.scroll(
                args.x,
                args.y,
                args.direction,
                args.amount,
                args.display,
                method=args.method,
            ).to_dict()
        elif command == "swipe":
            out = device.swipe(
                args.x1,
                args.y1,
                args.x2,
                args.y2,
                args.velocity,
                args.display,
            ).to_dict()
        elif command == "key":
            keys = args.keys if len(args.keys) > 1 else args.keys[0]
            out = device.press_key(keys, args.display).to_dict()

        elif command in {"annotated-screenshot", "som"}:
            annotated = device.annotated_screenshot(
                display_id=args.display,
                max_width=args.max_width,
                max_elements=args.max_elements,
                only_interactive=args.only_interactive,
                bundle_name=args.bundle,
                window_id=args.window,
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
                display_id=args.display,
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
                display_id=args.display,
            ).to_dict()
        elif command == "clipboard-info":
            out = device.clipboard_info().to_dict()
        elif command == "hold-key":
            keys = args.keys if len(args.keys) > 1 else args.keys[0]
            out = device.hold_key(
                keys, duration_ms=args.duration_ms, display_id=args.display
            ).to_dict()
        elif command == "type":
            x = args.x
            y = args.y
            if args.at:
                x, y = args.at
            out = device.type_text(
                args.text, x, y, args.display, submit=args.submit, mode=args.mode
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
                display_id=args.display,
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

        emit(out, args.json or command in {"selftest", "devices"})
        if command in {"selftest", "type"}:
            return 0 if out["ok"] else 1
        return 0
    except Exception as exc:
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
