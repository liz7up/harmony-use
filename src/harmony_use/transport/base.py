"""Shared transport protocol, result model, and HDC parsing primitives."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Protocol, Sequence

from harmony_use.errors import DeviceNotFoundError, ValidationError

TARGET_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
PRE_DISPATCH_DISCONNECT_PATTERNS = (
    "need connect-key",
    "not match target founded",
    "target not found",
    "device not found",
)
DISCONNECT_PATTERNS = PRE_DISPATCH_DISCONNECT_PATTERNS + (
    "connect failed",
    "offline",
    "connection reset",
)
RC_SENTINEL = "__HARMONY_USE_RC__:"
RC_SENTINEL_RE = re.compile(r"\r?\n__HARMONY_USE_RC__:(\d+)\r?\n?$")
BATCH_SEP = "__HARMONY_BATCH_SEP__:"
BATCH_RC = "__HARMONY_BATCH_RC__:"
BATCH_SEP_RE = re.compile(r"(?:^|\n)__HARMONY_BATCH_SEP__:(\d+)\r?\n")
BATCH_RC_RE = re.compile(r"\r?\n__HARMONY_BATCH_RC__:(\d+)\r?\n?$")

GLOBAL_HOST_COMMANDS = frozenset(
    {
        "list",
        "tconn",
        "tdisconn",
        "start",
        "kill",
        "version",
        "checkserver",
        "discover",
    }
)


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class Transport(Protocol):
    target: str
    transport_kind: str

    def list_targets(self) -> list[str]: ...
    def shell(
        self,
        argv: Sequence[str],
        timeout: float = 30.0,
        check: bool = True,
        retry_on_disconnect: bool = False,
    ) -> CommandResult: ...
    def shell_batch(
        self,
        cmds: Sequence[str],
        timeout: float = 30.0,
        retry_on_disconnect: bool = False,
    ) -> list[CommandResult]: ...
    def shell_raw(
        self,
        cmd: str,
        timeout: float = 30.0,
        check: bool = True,
        retry_on_disconnect: bool = False,
    ) -> CommandResult: ...
    def host_command(
        self,
        argv: Sequence[str],
        timeout: float = 30.0,
        check: bool = True,
        retry_on_disconnect: bool = False,
        use_target: Optional[bool] = None,
    ) -> CommandResult: ...
    def recv_file(
        self,
        remote_path: str,
        local_path: str,
        timeout: float = 30.0,
        retry_on_disconnect: bool = True,
    ) -> None: ...
    def send_file(
        self,
        local_path: str,
        remote_path: str,
        timeout: float = 30.0,
        retry_on_disconnect: bool = False,
    ) -> None: ...


def normalize_text(raw: bytes | str) -> str:
    """Decode UTF-8 (replacing errors) and normalize line endings to '\n'."""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def has_hdc_fail(result: CommandResult) -> bool:
    for text in (result.stdout, result.stderr):
        for line in text.splitlines():
            if line.strip().lower().startswith("[fail]"):
                return True
    return False


def is_disconnect_failure(
    result: CommandResult, *, pre_dispatch_only: bool = False
) -> bool:
    text = (result.stdout + "\n" + result.stderr).lower()
    failed = result.returncode != 0 or has_hdc_fail(result)
    patterns = (
        PRE_DISPATCH_DISCONNECT_PATTERNS if pre_dispatch_only else DISCONNECT_PATTERNS
    )
    return failed and any(pattern in text for pattern in patterns)


def parse_shell_result(result: CommandResult) -> CommandResult:
    match = RC_SENTINEL_RE.search(result.stdout)
    if match:
        remote_rc = int(match.group(1))
        cleaned = result.stdout[: match.start()]
        rc = result.returncode if result.returncode != 0 else remote_rc
        return CommandResult(rc, cleaned, result.stderr)
    if result.returncode == 0 and has_hdc_fail(result):
        return CommandResult(1, result.stdout, result.stderr)
    return result


def wrap_shell_cmd_with_sentinel(remote_cmd: str) -> str:
    stripped = remote_cmd.rstrip().rstrip(";")
    return f"{stripped}; printf '\\n{RC_SENTINEL}%d\\n' $?"


def build_batch_script(cmds: Sequence[str]) -> str:
    lines = []
    for index, remote_cmd in enumerate(cmds):
        stripped = remote_cmd.rstrip().rstrip(";") or ":"
        lines.append(f"printf '\\n{BATCH_SEP}%d\\n' {index}")
        lines.append(f"{stripped}; printf '\\n{BATCH_RC}%d\\n' $?")
    return "\n".join(lines)


def parse_batch_result(
    result: CommandResult, expected_count: int
) -> list[CommandResult]:
    if expected_count <= 0:
        return []
    matches = list(BATCH_SEP_RE.finditer(result.stdout))
    if not matches:
        rc = result.returncode if result.returncode != 0 else 1
        return [
            CommandResult(rc, result.stdout, result.stderr)
            for _ in range(expected_count)
        ]
    parsed: dict[int, CommandResult] = {}
    for idx, match in enumerate(matches):
        cmd_index = int(match.group(1))
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(result.stdout)
        segment = result.stdout[start:end]
        rc_match = BATCH_RC_RE.search(segment)
        if rc_match:
            remote_rc = int(rc_match.group(1))
            cleaned = segment[: rc_match.start()]
            parsed[cmd_index] = CommandResult(remote_rc, cleaned, "")
        else:
            rc = result.returncode if result.returncode != 0 else 1
            parsed[cmd_index] = CommandResult(rc, segment, result.stderr)
    fallback_rc = result.returncode if result.returncode != 0 else 1
    return [
        parsed.get(
            i,
            CommandResult(
                fallback_rc, "", result.stderr or "missing command output in batch"
            ),
        )
        for i in range(expected_count)
    ]


def validate_target(target: str) -> str:
    if not target or not TARGET_RE.match(target):
        raise DeviceNotFoundError(f"invalid hdc target: {target!r}")
    return target


def validate_remote_path(remote_path: str) -> None:
    if str(remote_path).startswith("-"):
        raise ValidationError(
            f"remote path must not start with '-': {remote_path!r}"
        )


def resolve_target_from_list(targets: list[str]) -> str:
    if len(targets) == 1:
        return targets[0]
    if len(targets) > 1:
        loopbacks = [item for item in targets if item.startswith("127.0.0.1:")]
        if len(loopbacks) == 1:
            return loopbacks[0]
        raise DeviceNotFoundError(
            "multiple hdc targets available; pass --target or HARMONY_TARGET. Targets: "
            + ", ".join(targets)
        )
    raise DeviceNotFoundError("no hdc targets found")


def is_global_host_command(argv: Sequence[str]) -> bool:
    parts = [str(p).strip().lower() for p in argv if str(p).strip()]
    if not parts:
        return True
    if parts[0] in GLOBAL_HOST_COMMANDS:
        return True
    if parts[:2] == ["fport", "ls"]:
        return True
    return False


def shell_readonly(
    transport,
    argv: Sequence[str],
    timeout: float = 30.0,
    check: bool = True,
) -> CommandResult:
    """Execute a read-only shell command, opting into disconnect-retry when supported."""
    try:
        return transport.shell(
            argv, timeout=timeout, check=check, retry_on_disconnect=True
        )
    except TypeError as exc:
        if "retry_on_disconnect" not in str(exc):
            raise
        return transport.shell(argv, timeout=timeout, check=check)

def shell_batch_readonly(
    transport,
    cmds: Sequence[str],
    timeout: float = 30.0,
) -> list[CommandResult]:
    """Execute multiple read-only shell commands in a single batch when supported."""
    if not cmds:
        return []
    if hasattr(transport, "shell_batch"):
        try:
            return transport.shell_batch(
                cmds, timeout=timeout, retry_on_disconnect=True
            )
        except TypeError as exc:
            if "retry_on_disconnect" not in str(exc):
                raise
            return transport.shell_batch(cmds, timeout=timeout)
    return [
        shell_readonly(transport, ["sh", "-c", cmd], timeout=timeout, check=False)
        for cmd in cmds
    ]
