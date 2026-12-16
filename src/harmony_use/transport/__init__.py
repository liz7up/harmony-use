"""Transport backends and selection factory."""

from __future__ import annotations

import os
from typing import Optional

from harmony_use.errors import CommandExecutionError, TransportError, ValidationError

from .base import (
    CommandResult,
    Transport,
    build_batch_script,
    parse_batch_result,
    shell_batch_readonly,
    shell_readonly,
)
from . import hdc as _hdc
from .hdc import HdcCliTransport, list_hdc_targets, run_hdc_global_command
from .hdc_server import (
    HdcServerTransport,
    collect_candidate_ports,
    discover_hdc_server,
    list_server_targets,
    probe_hdc_banner,
    run_server_global_command,
)
from .trace import emit_trace, trace_enabled

VALID_TRANSPORT_MODES = {"cli", "auto", "server"}
DEFAULT_TRANSPORT_MODE = "auto"


def resolve_transport_mode(transport: Optional[str] = None) -> str:
    mode = (
        transport
        if transport is not None
        else os.environ.get("HARMONY_TRANSPORT", "").strip() or DEFAULT_TRANSPORT_MODE
    )
    normalized = str(mode).strip().lower()
    if normalized not in VALID_TRANSPORT_MODES:
        raise ValidationError(
            f"transport must be one of cli, auto, server (got {mode!r})"
        )
    return normalized


def create_transport(
    target: Optional[str] = None,
    hdc_path: Optional[str] = None,
    transport: Optional[str] = None,
    server_host: Optional[str] = None,
    server_port: Optional[int] = None,
):
    """Create a transport instance according to mode (cli | auto | server).

    Fallback from server to cli happens ONLY during connection/handshake in
    'auto' mode — never after a command has been dispatched.
    """
    mode = resolve_transport_mode(transport)
    if mode == "cli":
        inst = HdcCliTransport(target=target, hdc_path=hdc_path)
        inst.requested_transport = "cli"
        return inst
    if mode == "server":
        inst = HdcServerTransport(
            target=target, host=server_host, port=server_port
        )
        inst.requested_transport = "server"
        return inst
    # mode == "auto": try server handshake first, fall back to CLI cleanly
    try:
        inst = HdcServerTransport(
            target=target, host=server_host, port=server_port
        )
        inst.requested_transport = "auto"
        return inst
    except (TransportError, OSError) as exc:
        cli = HdcCliTransport(target=target, hdc_path=hdc_path)
        cli.requested_transport = "auto"
        cli.fallback_reason = str(exc)
        emit_trace(
            "cli",
            "fallback",
            0.0,
            target=cli.target,
            error=str(exc),
        )
        return cli


def list_targets(
    hdc_path: Optional[str] = None,
    transport: Optional[str] = None,
    server_host: Optional[str] = None,
    server_port: Optional[int] = None,
) -> list[str]:
    mode = resolve_transport_mode(transport)
    if mode == "cli":
        return _hdc.list_hdc_targets(hdc_path)
    if mode == "server":
        return list_server_targets(host=server_host, port=server_port)
    try:
        return list_server_targets(host=server_host, port=server_port)
    except CommandExecutionError:
        raise
    except (TransportError, OSError):
        return _hdc.list_hdc_targets(hdc_path)


def run_global_host_command(
    argv,
    hdc_path: Optional[str] = None,
    transport: Optional[str] = None,
    server_host: Optional[str] = None,
    server_port: Optional[int] = None,
    timeout: float = 30.0,
    check: bool = True,
) -> CommandResult:
    """Run a targetless global HDC command without requiring a connected target."""
    mode = resolve_transport_mode(transport)
    if mode == "cli":
        return run_hdc_global_command(
            argv, hdc_path=hdc_path, timeout=timeout, check=check
        )
    if mode == "server":
        return run_server_global_command(
            argv,
            host=server_host,
            port=server_port,
            timeout=timeout,
            check=check,
        )
    try:
        return run_server_global_command(
            argv,
            host=server_host,
            port=server_port,
            timeout=timeout,
            check=check,
        )
    except CommandExecutionError:
        raise
    except (TransportError, OSError):
        return run_hdc_global_command(
            argv, hdc_path=hdc_path, timeout=timeout, check=check
        )


__all__ = [
    "CommandResult",
    "Transport",
    "HdcCliTransport",
    "HdcServerTransport",
    "collect_candidate_ports",
    "create_transport",
    "discover_hdc_server",
    "emit_trace",
    "list_hdc_targets",
    "list_server_targets",
    "list_targets",
    "probe_hdc_banner",
    "run_global_host_command",
    "run_hdc_global_command",
    "run_server_global_command",
    "resolve_transport_mode",
    "shell_readonly",
    "trace_enabled",
]
