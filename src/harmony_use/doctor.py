"""Read-only first-run checks. Only summaries leave the device checks."""

from __future__ import annotations

import os
import platform
import shlex
from pathlib import Path

from harmony_use import __version__
from harmony_use.bridge import SANDBOX_UDS_MARKERS
from harmony_use.device import connect
from harmony_use.errors import DeviceNotFoundError, HarmonyUseError
from harmony_use.models import SafetyConfig
from harmony_use.perception.vision import _require_pillow
from harmony_use.probe.probes import HELPER_ENV, helper_spec
from harmony_use.transport import (
    discover_hdc_server,
    list_targets,
    resolve_transport_mode,
    run_global_host_command,
)
from harmony_use.transport.base import resolve_target_from_list, validate_target
from harmony_use.transport.hdc import discover_hdc, run_hdc_global_command

_SETUP = (
    "Install the DevEco SDK toolchains and set HARMONY_HDC_PATH to the hdc executable."
)
_AUTHORIZE = (
    "Unlock the device, enable developer mode and USB or wireless debugging, "
    "and accept the HDC authorization prompt. Check hdc list targets -v."
)
_SERVER = (
    "Check the running HDC server and --server-port (local HDC server TCP port, not "
    "the device --target port), or run: harmony-use bridge (in HiShell / user domain)."
)
_SERVER_NO_TARGETS = (
    "Connect a target with: harmony-use --allow-device-admin --transport server "
    "connect <ip:port> (or hdc tconn <ip:port>)."
)
_SANDBOX_HINT = (
    "Sandboxed shell detected (CLI hdc UDS bind fails with -13). "
    "Run 'harmony-use bridge' in HiShell (user domain) to start the local TCP HDC server, "
    "then retry with --transport server."
)


def _is_sandboxed_env() -> bool:
    if any(
        os.environ.get(var)
        for var in ("CODEBUDDY_SESSION_ID", "WORKBUDDY_SESSION_ID")
    ):
        return True
    try:
        with open("/proc/self/attr/current", "r", encoding="utf-8", errors="ignore") as f:
            context = f.read()
            if "develop_tools_hap" in context and "hishell_hap" not in context:
                return True
    except OSError:
        pass
    return False


def _is_sandbox_uds_error(exc) -> bool:
    text = " ".join(
        str(part or "")
        for part in (
            str(exc),
            getattr(exc, "command", ""),
            getattr(exc, "stdout", ""),
            getattr(exc, "stderr", ""),
        )
    ).lower()
    return any(marker in text for marker in SANDBOX_UDS_MARKERS)


def _probe_tcp_server(server_port=None):
    try:
        _host, port, _banner = discover_hdc_server(
            explicit_port=server_port, timeout=0.2
        )
        return port
    except (HarmonyUseError, OSError):
        return None


def _connection_hint(options, target):
    """Use verbose HDC states only for diagnosis, never for automatic selection."""
    try:
        output = run_global_host_command(
            ["list", "targets", "-v"], timeout=5, **options
        ).stdout
    except (HarmonyUseError, OSError):
        return _AUTHORIZE
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 3 or (target and fields[0] != target):
            continue
        state = fields[2].lower()
        if state in ("unauthorized", "unauthorize", "unauth"):
            return "HDC reports an unauthorized device. " + _AUTHORIZE
        if state == "offline":
            return "HDC reports an offline device. Reconnect USB or check the wireless debugging address and port."
    return _AUTHORIZE


def _check_hdc(mode, hdc_path, add):
    if mode == "server":
        add(
            "hdc",
            "skip",
            "Not required in server mode (connects directly to local HDC server TCP port)",
        )
        return
    try:
        path = discover_hdc(hdc_path)
    except (HarmonyUseError, OSError):
        add(
            "hdc",
            "fail" if mode == "cli" else "warn",
            "HDC executable unavailable",
            _SETUP,
        )
        return

    # The shared discovery routine can fall back to PATH or the SDK.
    configured = (
        hdc_path or os.environ.get("HARMONY_HDC_PATH") or os.environ.get("HDC_PATH")
    )
    resolved = Path(path).absolute()
    if configured and Path(configured).absolute() not in (resolved, resolved.parent):
        add(
            "hdc_path",
            "warn",
            f"Configured HDC path unavailable, using {path}",
            "Check --hdc, HARMONY_HDC_PATH and HDC_PATH.",
        )

    try:
        result = run_hdc_global_command(["-v"], hdc_path=path, timeout=5)
        version = (result.stdout.strip() or result.stderr.strip()).partition("\n")[0]
        if result.returncode or not version:
            raise HarmonyUseError("missing HDC version")
    except (HarmonyUseError, OSError):
        add("hdc", "warn", f"Cannot read version of {path}", "Check hdc -v.")
    else:
        add("hdc", "pass", f"{path} ({version[:80]})")


def _check_vision(add):
    try:
        from PIL import __version__ as version

        _require_pillow()
        if int(version.split(".")[0]) >= 10:
            add("vision", "pass", f"Pillow {version}")
            return
    except (ImportError, HarmonyUseError, OSError, ValueError):
        pass
    add(
        "vision",
        "warn",
        "Optional Pillow 10+ unavailable",
        'For image annotations and crops run python -m pip install "Pillow>=10".',
    )


def _check_device(device, display_id, add):
    try:
        response = device.transport.shell(["echo", "hu-doctor"], timeout=5)
        if response.returncode or response.stdout.strip() != "hu-doctor":
            raise HarmonyUseError("unexpected echo")
    except (HarmonyUseError, OSError):
        add("shell", "fail", "Could not confirm shell access", _AUTHORIZE)
        return
    add("shell", "pass", "HDC shell echo verified")

    try:
        info = device.info()
        if info.model in ("", "unknown") and not info.api_version:
            raise HarmonyUseError("no device properties")
        add(
            "device",
            "pass",
            f"{info.model} ({info.device_type.value}), {info.os_name} API {info.api_version}",
        )
    except (HarmonyUseError, OSError, ValueError):
        add(
            "device",
            "fail",
            "Device properties unavailable",
            "Check access to param get and hidumper.",
        )
    else:
        display = next((d for d in info.displays if d.display_id == display_id), None)
        if display is None or display.width <= 0 or display.height <= 0:
            ids = [d.display_id for d in info.displays]
            hint = (
                f"Choose --display from {ids}."
                if ids
                else "Wake the screen and check access to DisplayManagerService."
            )
            add("display", "fail", f"Display {display_id} unavailable", hint)
        else:
            add("display", "pass", f"{display_id} ({display.width} x {display.height})")
            _check_capture(device, display_id, add)

    _check_helper(device, add)


def _check_helper(device, add):
    bundle = helper_spec({"helper": os.environ.get(HELPER_ENV)}).partition("/")[0]
    try:
        apps = device.list_apps(keyword=bundle)
    except (HarmonyUseError, OSError):
        add(
            "helper",
            "warn",
            "Optional probe helper status unknown",
            "Check access to bm dump -a.",
        )
    else:
        if bundle in apps:
            add("helper", "pass", f"{bundle} installed")
        else:
            add(
                "helper",
                "warn",
                f"Optional probe helper {bundle} not found",
                "For L1 input checks, build and install helpers/helper_app (see its README).",
            )


def _check_capture(device, display_id, add):
    try:
        shot = device.screenshot(
            display_id=display_id, max_width=320, update_mapper=False
        )
        if not shot.data.startswith(b"\xff\xd8") or not shot.data.endswith(b"\xff\xd9"):
            raise HarmonyUseError("invalid screenshot")
        add("screenshot", "pass", f"JPEG {shot.width} x {shot.height}")
    except (HarmonyUseError, OSError, ValueError):
        add(
            "screenshot",
            "fail",
            "Could not capture a JPEG",
            "Unlock the screen and check access to snapshot_display and temporary file transfer.",
        )

    try:
        tree = device.ui_tree(display_id=display_id, max_elements=50, update_refs=False)
    except (HarmonyUseError, OSError, ValueError):
        add(
            "ui_tree",
            "fail",
            "Could not read the accessibility layout",
            "Check uitest dumpLayout support and temporary file transfer.",
        )
    else:
        if tree.elements:
            add("ui_tree", "pass", f"{len(tree.elements)} elements (limit 50)")
        else:
            add(
                "ui_tree",
                "warn",
                "Layout returned no usable elements",
                "Open Settings and try again. Some apps expose only pixels.",
            )


def diagnose(
    target=None, hdc_path=None, transport=None, server_port=None, display_id=0
):
    """Return a JSON-safe report even if no HDC installation or device exists."""
    requested = target or os.environ.get("HARMONY_TARGET")
    report = {
        "ok": True,
        "version": __version__,
        "requested_transport": None,
        "transport": None,
        "targets": [],
        "target": None,
        "checks": [],
        "next_steps": [],
    }

    def add(name, status, detail, hint=None):
        check = {"name": name, "status": status, "detail": detail}
        if hint:
            check["hint"] = hint
        if status == "fail":
            report["ok"] = False
        report["checks"].append(check)

    add("python", "pass", platform.python_version())
    _check_vision(add)
    try:
        mode = resolve_transport_mode(transport)
    except HarmonyUseError:
        add(
            "transport",
            "fail",
            "Invalid HARMONY_TRANSPORT",
            "Choose cli, auto or server.",
        )
        return report
    report["requested_transport"] = mode
    if mode != "cli" and server_port is not None and not 1 <= server_port <= 65535:
        add(
            "transport",
            "fail",
            "Invalid HDC server port",
            "Choose --server-port between 1 and 65535.",
        )
        return report
    options = {"hdc_path": hdc_path, "transport": mode, "server_port": server_port}
    _check_hdc(mode, hdc_path, add)
    if not report["ok"]:
        return report

    try:
        targets = list_targets(**options)
        report["targets"] = [validate_target(t) for t in targets]
    except (HarmonyUseError, OSError) as exc:
        if mode == "server":
            detail = "HDC server unreachable"
            hint = _SERVER
        elif _is_sandbox_uds_error(exc) or (
            _is_sandboxed_env() and _probe_tcp_server(server_port) is None
        ):
            detail = "No connected HDC targets (sandboxed CLI hdc restricted)"
            hint = _SANDBOX_HINT
        else:
            detail = "Cannot list HDC targets"
            hint = "Check hdc list targets -v and the HDC installation."
        add("targets", "fail", detail, hint)
        return report

    def command(name, chosen):
        args = ["harmony-use", name, "--target", chosen]
        if hdc_path:
            args.extend(["--hdc", hdc_path])
        if transport:
            args.extend(["--transport", mode])
        if server_port is not None:
            args.extend(["--server-port", str(server_port)])
        if display_id:
            args.extend(["--display", str(display_id)])
        return shlex.join(args)

    if not targets or (requested and requested not in targets):
        hint = _connection_hint(options, requested)
        if mode == "server" and not targets and not requested:
            detail = "HDC server reachable, but 0 connected targets"
            if hint == _AUTHORIZE:
                hint = f"{_SERVER_NO_TARGETS} {_AUTHORIZE}"
        elif mode == "auto" and not targets and not requested and hint == _AUTHORIZE:
            tcp_port = _probe_tcp_server(server_port)
            if tcp_port is not None:
                detail = "HDC server reachable, but 0 connected targets"
                hint = f"{_SERVER_NO_TARGETS} {_AUTHORIZE}"
            elif _is_sandboxed_env():
                detail = "No connected HDC targets (sandboxed CLI hdc restricted)"
                hint = _SANDBOX_HINT
            else:
                detail = "No connected HDC targets"
        elif mode == "cli" and not targets and not requested and hint == _AUTHORIZE:
            tcp_port = _probe_tcp_server(server_port)
            if tcp_port is not None:
                detail = "No connected HDC targets via CLI"
                hint = (
                    f"A local TCP HDC server is running on port {tcp_port}; "
                    "retry with --transport server (or default auto)."
                )
            elif _is_sandboxed_env():
                detail = "No connected HDC targets (sandboxed CLI hdc restricted)"
                hint = _SANDBOX_HINT
            else:
                detail = "No connected HDC targets"
        else:
            detail = (
                f"Requested target {requested!r} is not connected"
                if requested
                else "No connected HDC targets"
            )
        add("targets", "fail", detail, hint)
        report["next_steps"] = [command("doctor", t) for t in targets]
        return report
    try:
        chosen = requested or resolve_target_from_list(targets)
    except DeviceNotFoundError:
        add(
            "targets",
            "fail",
            "Multiple HDC targets",
            "Choose one with --target or set HARMONY_TARGET.",
        )
        report["next_steps"] = [command("doctor", t) for t in targets]
        return report
    report["target"] = chosen
    reason = (
        "explicit"
        if requested
        else ("only device" if len(targets) == 1 else "only loopback")
    )
    add("targets", "pass", f"{chosen} ({reason})")
    try:
        device = connect(chosen, safety=SafetyConfig(dry_run=True), **options)
    except (HarmonyUseError, OSError):
        add(
            "transport",
            "fail",
            "Cannot open HDC transport",
            _SERVER if mode == "server" else _AUTHORIZE,
        )
        return report
    report["transport"] = device.transport.transport_kind
    if getattr(device.transport, "fallback_reason", None):
        report["fallback_reason"] = device.transport.fallback_reason
    add("transport", "pass", report["transport"])
    _check_device(device, display_id, add)
    if report["ok"]:
        report["next_steps"] = [command("screenshot", chosen) + " --out shot.jpeg"]
    return report


def format_report(report):
    lines = [f"harmony-use {report['version']} doctor"]
    for check in report["checks"]:
        lines.append(f"[{check['status'].upper()}] {check['name']}  {check['detail']}")
        if check.get("hint"):
            lines.append("       " + check["hint"])
    if report.get("fallback_reason"):
        lines.append("Transport fallback: " + report["fallback_reason"])
    lines.append("Ready for read-only capture" if report["ok"] else "Setup incomplete")
    lines.extend("  " + cmd for cmd in report["next_steps"])
    return "\n".join(lines)
