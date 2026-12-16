"""User-domain TCP HDC bridge helper for sandboxed agent clients."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from typing import Optional, Sequence

from harmony_use.actions.management import connect_wireless_argv
from harmony_use.errors import TransportError, ValidationError
from harmony_use.safety.guard import require_device_admin
from harmony_use.transport.hdc import discover_hdc
from harmony_use.transport.hdc_server import (
    discover_hdc_server,
    list_server_targets,
    probe_hdc_banner,
    run_server_global_command,
)

SANDBOX_UDS_MARKERS = (
    "e001105",
    "unsupport option [s]",
    "bind uds addr fail",
    "setudslisten failed",
    "ret:-13",
)
_SANDBOX_MARKERS = SANDBOX_UDS_MARKERS


def default_bridge_port() -> int:
    """Return 18710 on HarmonyOS PC hosts (+10000 mapping), else 8710."""
    if os.path.exists("/data/service/hnp") or os.path.exists("/storage/Users/currentUser"):
        return 18710
    return 8710


def _validate_port(port: Optional[int], *, name: str = "port") -> Optional[int]:
    if port is None:
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValidationError(f"{name} must be an integer between 1 and 65535")
    return port


def bridge_status(
    port: Optional[int] = None, connect_timeout: float = 0.5
) -> dict:
    """Probe whether a local TCP HDC server is running and list its targets."""
    _validate_port(port)
    try:
        host, active_port, _banner = discover_hdc_server(
            explicit_port=port, timeout=connect_timeout
        )
    except (TransportError, OSError) as exc:
        return {
            "running": False,
            "host": "127.0.0.1",
            "port": port,
            "targets": [],
            "error": str(exc),
        }
    try:
        targets = list_server_targets(
            host=host, port=active_port, connect_timeout=connect_timeout
        )
    except (TransportError, OSError):
        targets = []
    return {
        "running": True,
        "host": host,
        "port": active_port,
        "targets": targets,
        "error": None,
    }


def _read_log_excerpt(path: str, max_chars: int = 400) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(max_chars).strip()
    except OSError:
        return ""


def ensure_bridge(
    port: Optional[int] = None,
    hdc_path: Optional[str] = None,
    connect_addrs: Sequence[str] = (),
    *,
    guard=None,
    status_only: bool = False,
    dry_run: bool = False,
    timeout_s: float = 5.0,
) -> dict:
    """Ensure a local TCP HDC server is running without disrupting an existing one."""
    chosen_port = _validate_port(port)
    if connect_addrs and not status_only:
        require_device_admin(guard, "bridge_connect")
    addrs = [connect_wireless_argv(addr)[1] for addr in connect_addrs]
    status = bridge_status(port=chosen_port, connect_timeout=0.5)

    if status_only:
        return {
            "ok": status["running"],
            "running": status["running"],
            "started": False,
            "host": status["host"],
            "port": status["port"],
            "targets": status["targets"],
            "connected": [],
            "command": None,
            "error": status["error"],
            "next_steps": (
                []
                if status["running"]
                else ["Run 'harmony-use bridge' in HiShell (user domain) to start the TCP HDC server."]
            ),
        }

    started = False
    active_port = status["port"]
    command = None

    if not status["running"]:
        hdc = discover_hdc(hdc_path)
        target_port = chosen_port or default_bridge_port()
        command = [hdc, "-m", "-s", f"127.0.0.1:{target_port}"]
        if dry_run:
            return {
                "ok": True,
                "running": False,
                "started": False,
                "dry_run": True,
                "host": "127.0.0.1",
                "port": target_port,
                "targets": [],
                "connected": list(addrs),
                "command": command,
                "next_steps": [
                    f"OHOS_HDC_SERVER_PORT={target_port} harmony-use --transport server doctor"
                ],
            }

        fd, log_path = tempfile.mkstemp(prefix="hu_bridge_", suffix=".log")
        os.close(fd)
        env = dict(os.environ)
        env["OHOS_HDC_SERVER_PORT"] = str(target_port)
        with open(log_path, "wb") as log_file:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )

        deadline = time.monotonic() + max(0.2, float(timeout_s))
        ready = False
        while time.monotonic() < deadline:
            if probe_hdc_banner("127.0.0.1", target_port, timeout=0.3) is not None:
                ready = True
                break
            rc = proc.poll()
            if rc is not None:
                output = _read_log_excerpt(log_path)
                low = output.lower()
                if any(marker in low for marker in _SANDBOX_MARKERS):
                    raise TransportError(
                        "cannot start TCP HDC server from a sandboxed shell; "
                        "run 'harmony-use bridge' in HiShell (user domain) instead"
                    )
                raise TransportError(
                    f"hdc TCP server exited early (rc={rc}): {output or 'no output'}"
                )
            time.sleep(0.15)
        if not ready:
            try:
                proc.terminate()
            except OSError:
                pass
            output = _read_log_excerpt(log_path)
            raise TransportError(
                f"timed out waiting for TCP HDC server on 127.0.0.1:{target_port}: "
                f"{output or 'no banner'}"
            )
        started = True
        active_port = target_port

    connected = []
    if addrs:
        if dry_run:
            return {
                "ok": True,
                "running": True,
                "started": started,
                "dry_run": True,
                "host": status["host"],
                "port": active_port,
                "targets": status["targets"],
                "connected": list(addrs),
                "command": command,
                "next_steps": [],
            }
        for addr in addrs:
            run_server_global_command(
                ["tconn", addr],
                host="127.0.0.1",
                port=active_port,
                check=True,
            )
            connected.append(addr)

    targets = list_server_targets(host="127.0.0.1", port=active_port)
    return {
        "ok": True,
        "running": True,
        "started": started,
        "host": "127.0.0.1",
        "port": active_port,
        "targets": targets,
        "connected": connected,
        "command": command,
        "next_steps": (
            [f"harmony-use --allow-device-admin --transport server --server-port {active_port} connect <ip:port>"]
            if not targets
            else [f"harmony-use --transport server --server-port {active_port} doctor"]
        ),
    }


def format_bridge_report(report: dict) -> str:
    state = "running" if report.get("running") else "stopped"
    if report.get("dry_run"):
        state += " (dry-run)"
    host = report.get("host") or "127.0.0.1"
    port = report.get("port")
    endpoint = f"{host}:{port}" if port is not None else host
    lines = [f"HDC TCP bridge: {state} ({endpoint})"]
    if report.get("started"):
        lines.append("Started detached TCP HDC server.")
    targets = report.get("targets") or []
    lines.append(f"Targets ({len(targets)}): {', '.join(targets) if targets else 'none'}")
    if report.get("connected"):
        lines.append("Connected: " + ", ".join(report["connected"]))
    if report.get("error"):
        lines.append("Error: " + str(report["error"]))
    for step in report.get("next_steps") or []:
        lines.append("Next: " + step)
    return "\n".join(lines)
