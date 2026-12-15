from __future__ import annotations

import shlex

from harmony_use.errors import ValidationError
from harmony_use.safety.guard import require_device_admin
from harmony_use.transport.base import shell_readonly

_HILOG_LEVELS = {
    "D": "D",
    "DEBUG": "D",
    "I": "I",
    "INFO": "I",
    "W": "W",
    "WARN": "W",
    "WARNING": "W",
    "E": "E",
    "ERROR": "E",
    "F": "F",
    "FATAL": "F",
}


def _validate_arg(value: str, name: str, *, allow_spaces: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{name} must be a non-empty string")
    if value.startswith("-"):
        raise ValidationError(f"{name} must not start with '-': {value!r}")
    if not allow_spaces and any(ch.isspace() for ch in value):
        raise ValidationError(f"{name} must not contain whitespace: {value!r}")
    return value


def connect_wireless_argv(addr: str) -> list[str]:
    cleaned = _validate_arg(addr.strip() if isinstance(addr, str) else addr, "addr")
    return ["tconn", cleaned]


def disconnect_wireless_argv(addr: str) -> list[str]:
    cleaned = _validate_arg(addr.strip() if isinstance(addr, str) else addr, "addr")
    return ["tconn", cleaned, "-remove"]


def connect_wireless(transport, addr: str, *, guard=None):
    require_device_admin(guard, "connect_wireless")
    return transport.host_command(connect_wireless_argv(addr), check=True)


def disconnect_wireless(transport, addr: str, *, guard=None):
    require_device_admin(guard, "disconnect_wireless")
    return transport.host_command(disconnect_wireless_argv(addr), check=True)


def push_file(transport, local_path: str, remote_path: str, *, guard=None):
    require_device_admin(guard, "push_file")
    _validate_arg(local_path, "local_path", allow_spaces=True)
    _validate_arg(remote_path, "remote_path", allow_spaces=True)
    transport.send_file(local_path, remote_path, timeout=60.0)


def pull_file(transport, remote_path: str, local_path: str, *, guard=None):
    require_device_admin(guard, "pull_file")
    _validate_arg(remote_path, "remote_path", allow_spaces=True)
    _validate_arg(local_path, "local_path", allow_spaces=True)
    transport.recv_file(remote_path, local_path, timeout=60.0)


def list_port_forwards(transport) -> list[str]:
    res = transport.host_command(["fport", "ls"], check=True)
    return [
        line.strip()
        for line in res.stdout.splitlines()
        if line.strip() and line.strip().lower() != "[empty]"
    ]


def forward_port(transport, local: str, remote: str, reverse: bool = False, *, guard=None):
    require_device_admin(guard, "forward_port")
    local = _validate_arg(local, "local")
    remote = _validate_arg(remote, "remote")
    argv = ["rport", remote, local] if reverse else ["fport", local, remote]
    return transport.host_command(argv, check=True)


def remove_port_forward(transport, local: str, remote: str, *, guard=None):
    require_device_admin(guard, "remove_port_forward")
    local = _validate_arg(local, "local")
    remote = _validate_arg(remote, "remote")
    return transport.host_command(["fport", "rm", local, remote], check=True)


def system_status(transport) -> str:
    res = shell_readonly(
        transport,
        [
            "sh",
            "-c",
            "uptime; free -m; "
            "hidumper -s BatteryService -a -i 2>/dev/null || true; "
            "hidumper -s ThermalService -a -a 2>/dev/null || true",
        ],
        check=False,
    )
    return res.stdout


def get_hilog(
    transport,
    lines: int = 200,
    level: str | None = None,
    tag: str | None = None,
    domain: str | None = None,
    regex: str | None = None,
) -> str:
    if isinstance(lines, bool):
        raise ValidationError("lines must be an integer")
    try:
        parsed_lines = int(lines)
    except (TypeError, ValueError) as exc:
        raise ValidationError("lines must be an integer") from exc
    max_lines = max(1, min(200, parsed_lines))

    tag_val = tag.strip() if isinstance(tag, str) else ""
    domain_val = domain.strip() if isinstance(domain, str) else ""
    if tag is not None and not isinstance(tag, str):
        raise ValidationError("tag must be a string")
    if domain is not None and not isinstance(domain, str):
        raise ValidationError("domain must be a string")
    if not tag_val and not domain_val:
        raise ValidationError(
            "get_hilog requires at least one non-empty 'tag' or 'domain' "
            "to protect privacy and prevent full log dumping."
        )

    argv = ["hilog", "-x"]
    if level is not None and str(level).strip():
        if not isinstance(level, str):
            raise ValidationError("level must be a string")
        normalized_level = _HILOG_LEVELS.get(level.strip().upper())
        if not normalized_level:
            raise ValidationError(
                f"invalid hilog level {level!r}; expected one of D, I, W, E, F"
            )
        argv.extend(["-L", normalized_level])
    if tag_val:
        _validate_arg(tag_val, "tag", allow_spaces=True)
        argv.extend(["-T", tag_val])
    if domain_val:
        _validate_arg(domain_val, "domain")
        argv.extend(["-D", domain_val])
    if regex is not None and str(regex).strip():
        if not isinstance(regex, str):
            raise ValidationError("regex must be a string")
        regex_val = regex.strip()
        _validate_arg(regex_val, "regex", allow_spaces=True)
        argv.extend(["-e", regex_val])

    remote_cmd = f"{shlex.join(argv)} | tail -n {max_lines}"
    res = shell_readonly(transport, ["sh", "-c", remote_cmd], check=False)
    out_lines = res.stdout.splitlines()
    return "\n".join(out_lines[-max_lines:])
